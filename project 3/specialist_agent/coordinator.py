"""LangGraph case orchestration. Research and verification are injected."""

from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from threading import RLock
from time import perf_counter
from typing import Any, Iterator, TypedDict
from uuid import uuid4

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from pydantic import TypeAdapter

from .relevance import compact_variant, offer_identity, ranked_categories
from .attributes import attribute_verdict, words
from .contracts import (
    Attempt,
    CaseStatus,
    CaseView,
    CatalogURL,
    Clarification,
    Event,
    Finding,
    Offer,
    PageObservation,
    PageRequest,
    Requirements,
    ResearchContext,
    Researcher,
    Verifier,
)

Document = dict[str, Any]
_catalog_url = TypeAdapter(CatalogURL)
_temporary_errors = {"timeout", "disconnected"}


class CaseState(TypedDict):
    case_id: str
    revision: int
    requirements: Document
    start_url: str | None
    status: CaseStatus
    pending: Document | None
    reply: Document | None
    offers: list[Document]
    findings: list[Document]
    match_ids: list[str]
    attempts: list[Document]
    next_pages: list[str]
    category_pages: list[str]
    category_links: dict[str, str]
    price_filter: Document | None
    receipts: dict[str, str]
    prefetch_urls: list[str]
    collect_matches: bool
    page_limit: int
    needs_check: bool
    stop_reason: str | None
    events: list[Document]


def _event(
    state: CaseState,
    name: str,
    reason: str,
    action_id: str | None = None,
    duration_ms: int | None = None,
) -> list[Document]:
    event = Event(
        sequence=len(state["events"]) + 1,
        revision=state["revision"],
        name=name,
        reason=reason,
        action_id=action_id,
        duration_ms=duration_ms,
        time=datetime.now(timezone.utc),
    )
    return [*state["events"], event.model_dump(mode="json")]


def _requirements(state: CaseState) -> Requirements:
    return Requirements.model_validate(state["requirements"])


def _missing_field(state: CaseState) -> str | None:
    if state["requirements"].get("category") == "catalog":
        return None
    return next(
        (
            field
            for field in ("capacity_gb", "max_price_millimes")
            if state["requirements"][field] is None
        ),
        None,
    )


def _digest(observation: PageObservation) -> str:
    return sha256(observation.model_dump_json().encode("utf-8")).hexdigest()


def _rank_matches(offers, by_offer, matches, requirements):
    confirmed = {}
    for offer in offers:
        if offer.listing_id not in matches:
            continue
        evidence = {item.id: item.value for item in offer.evidence}
        confirmed[offer.listing_id] = {
            field: evidence[finding.evidence_ids[0]]
            for field, finding in by_offer[offer.listing_id].items()
            if finding.verdict == "pass"
        }

    titles = {offer.listing_id: offer.title for offer in offers}

    def preference_rank(listing_id):
        facts = confirmed[listing_id]
        preference_hits = sum(
            attribute_verdict(str(facts[pref.field]), pref.operator, pref.value) is True
            for pref in requirements.preferences
            if pref.field in facts
        )
        return (facts.get("in_stock") is not True, -preference_hits)

    def lower_price(listing_id):
        price = confirmed[listing_id].get("price_millimes")
        return (price is None, price or 0)

    def rank(listing_id):
        unknown_price, price = lower_price(listing_id)
        if requirements.ranking == "cheapest":
            stock, preferences = preference_rank(listing_id)
            return (price, preferences, stock, listing_id)
        prefer_near_budget = (
            requirements.max_price_millimes is not None
            and requirements.category == "catalog"
        )
        return (
            *preference_rank(listing_id),
            # A visibly compact variant ranks behind the standard product
            # unless the shopper asked for a compact one.
            compact_variant(requirements.subject or requirements.query, titles[listing_id]),
            unknown_price,
            -price if prefer_near_budget else price,
            listing_id,
        )

    if requirements.category != "catalog":
        return sorted(matches, key=rank)

    # When two listings have the same normalized title, represent that
    # product with the equivalent verified offer at the lower price.
    distinct = {}
    for offer in offers:
        listing_id = offer.listing_id
        if listing_id not in confirmed:
            continue
        title = words(offer.title)
        previous = distinct.get(title)
        if previous is None or (
            *preference_rank(listing_id),
            *lower_price(listing_id),
            listing_id,
        ) < (*preference_rank(previous), *lower_price(previous), previous):
            distinct[title] = listing_id

    ranked = sorted(distinct.values(), key=rank)
    if (
        requirements.ranking == "value"
        and requirements.max_price_millimes is not None
        and len(ranked) > 2
    ):
        primary = ranked[0]
        cheaper = min(
            ranked[1:],
            key=lambda listing_id: (
                *preference_rank(listing_id),
                *lower_price(listing_id),
            ),
        )
        if lower_price(cheaper) < lower_price(primary):
            ranked.remove(cheaper)
            ranked.insert(1, cheaper)
    return ranked


class _Stages:
    def __init__(self, researcher: Researcher, verifier: Verifier):
        self.researcher = researcher
        self.verifier = verifier

    @staticmethod
    def route(state: CaseState) -> str:
        if state["status"] in {"complete", "inconclusive", "cancelled"}:
            return END
        if _missing_field(state):
            return "clarify"
        if state["needs_check"]:
            return "verify"
        return "research"

    @staticmethod
    def clarify(state: CaseState) -> Document:
        field = _missing_field(state)
        question = Clarification(
            revision=state["revision"],
            action_id=uuid4().hex,
            field=field,
            question=(
                "What capacity do you need, in GB?"
                if field == "capacity_gb"
                else "What is your maximum budget, in TND?"
            ),
        )
        return {
            "pending": question.model_dump(mode="json"),
            "status": "waiting_for_user",
            "events": _event(
                state, "clarification_requested", question.question, question.action_id
            ),
        }

    def research(self, state: CaseState) -> Document:
        requirements = _requirements(state)
        decision_fields = requirements.decision_fields()
        available = {
            finding["listing_id"]
            for finding in state["findings"]
            if finding["field"] in decision_fields and finding["verdict"] == "pass"
        }
        has_unpriced = bool(decision_fields) and any(
            finding["field"] == "product_title"
            and finding["verdict"] == "pass"
            and finding["listing_id"] not in available
            for finding in state["findings"]
        )
        if len(state["attempts"]) >= state["page_limit"]:
            return (
                self.finish(state, "complete", "partial_verified")
                if state["match_ids"]
                else self.finish(
                    state,
                    "inconclusive",
                    "objective_unresolved" if has_unpriced else "page_budget_exhausted",
                )
            )
        context = ResearchContext(
            requirements=_requirements(state),
            start_url=state["start_url"],
            offers=state["offers"],
            findings=state["findings"],
            attempts=state["attempts"],
            next_pages=state["next_pages"],
            category_pages=state.get("category_pages", []),
            remaining_reads=state["page_limit"] - len(state["attempts"]),
        )
        intent = self.researcher.choose(context)
        if intent is None:
            if state["match_ids"]:
                incomplete_reads = any(
                    attempt.outcome
                    in {"blocked", "timeout", "disconnected", "unavailable"}
                    for attempt in context.attempts
                )
                return self.finish(
                    state,
                    "complete",
                    "partial_verified"
                    if incomplete_reads or has_unpriced
                    else "verified_match",
                )
            if not context.attempts:
                return self.finish(state, "inconclusive", "no_supported_catalog_route")
            if has_unpriced:
                return self.finish(state, "inconclusive", "objective_unresolved")
            required = context.requirements.required_fields() | decision_fields
            unknown = {
                f.listing_id
                for f in context.findings
                if f.verdict == "unknown" and f.field in required
            }
            failed = {
                f.listing_id
                for f in context.findings
                if f.verdict == "fail" and f.field in required
            }
            outcomes = {
                (attempt.request.operation, attempt.request.url): attempt.outcome
                for attempt in context.attempts
                if attempt.outcome != "superseded"
            }
            if state.get("collect_matches"):
                if "blocked" in outcomes.values():
                    return self.finish(state, "inconclusive", "retailer_blocked")
                if any(
                    value in {"timeout", "disconnected", "unavailable"}
                    for value in outcomes.values()
                ):
                    return self.finish(state, "inconclusive", "retailer_unavailable")
                if not context.offers and "unsupported_page" in outcomes.values():
                    return self.finish(state, "inconclusive", "catalog_page_unreadable")
            if state.get("collect_matches"):
                unknown.intersection_update(
                    offer.listing_id
                    for offer in context.offers
                    if offer_identity(
                        context.requirements.subject or context.requirements.query,
                        offer,
                    )
                    is not False
                )
            incomplete = bool(unknown - failed) or any(
                outcome not in {"parsed", "empty"} for outcome in outcomes.values()
            )
            return self.finish(
                state,
                "inconclusive" if incomplete else "complete",
                "evidence_unresolved" if incomplete else "no_matching_offer",
            )
        prior = [
            attempt
            for attempt in context.attempts
            if attempt.request.url == intent.url
            and attempt.request.operation == intent.operation
            and attempt.outcome != "superseded"
        ]
        if prior and not (len(prior) == 1 and prior[0].outcome in _temporary_errors):
            return self.finish(state, "inconclusive", "repeated_page_action")
        request = PageRequest(
            **intent.model_dump(),
            case_id=state["case_id"],
            revision=state["revision"],
            action_id=uuid4().hex,
        )
        prefetch_urls = []
        if context.requirements.directed:
            prefetch_urls = [url for url in context.requirements.prefetch if url != intent.url]
        elif (
            state.get("collect_matches")
            and intent.operation == "inspect"
            and not context.start_url
            and hasattr(self.researcher, "shortlist")
        ):
            inspected = {attempt.request.url for attempt in context.attempts}
            prefetch_urls = [
                offer.url
                for offer in self.researcher.shortlist(context)
                if offer.url != intent.url and offer.url not in inspected
            ][: min(2, state["page_limit"] - len(state["attempts"]) - 1)]
        return {
            "prefetch_urls": prefetch_urls,
            "attempts": [
                *state["attempts"],
                Attempt(request=request).model_dump(mode="json"),
            ],
            "pending": request.model_dump(mode="json"),
            "status": "waiting_for_page",
            "events": _event(
                state, "page_requested", request.reason, request.action_id
            ),
        }

    @staticmethod
    def finish(state: CaseState, status: CaseStatus, reason: str) -> Document:
        return {
            "status": status,
            "stop_reason": reason,
            "events": _event(state, status, reason),
        }

    @staticmethod
    def wait(state: CaseState) -> Document:
        return {"reply": interrupt(state["pending"])}

    def consume(self, state: CaseState) -> Document:
        reply = state["reply"]
        kind = reply["kind"]
        changes = {"reply": None, "pending": None, "status": "running"}
        if kind == "cancel":
            return changes | self.finish(state, "cancelled", "cancelled_by_user")
        if kind == "revise":
            return changes | self.revise(state, reply["requirements"])
        if kind == "clarify":
            return changes | {
                "requirements": reply["requirements"],
                "events": _event(
                    state, "clarification_answered", state["pending"]["field"]
                ),
            }
        request = PageRequest.model_validate(state["pending"])
        observation = PageObservation.model_validate(reply["observation"])
        result = self.researcher.read(request, observation)
        requirements = _requirements(state)
        subject = requirements.subject or requirements.query
        category_pages = (
            ranked_categories(subject, result.category_links) if subject else ()
        )
        offers = {
            offer["listing_id"]: Offer.model_validate(offer)
            for offer in state["offers"]
        }
        for offer in result.offers:
            previous = offers.get(offer.listing_id)
            evidence = {item.id: item for item in previous.evidence} if previous else {}
            evidence.update({item.id: item for item in offer.evidence})
            # A completed detail read supersedes the prior one even if its clock differs.
            detail = offer if offer.detail_observed_at is not None else previous
            offers[offer.listing_id] = offer.model_copy(
                update={
                    "evidence": tuple(evidence.values()),
                    "detail_observed_at": detail.detail_observed_at if detail else None,
                    "detail_observation_id": detail.detail_observation_id
                    if detail
                    else None,
                    "image_url": offer.image_url or (previous.image_url if previous else None),
                }
            )
        return changes | {
            "offers": [offer.model_dump(mode="json") for offer in offers.values()],
            "attempts": [
                *state["attempts"][:-1],
                Attempt(request=request, outcome=result.outcome).model_dump(
                    mode="json"
                ),
            ],
            "next_pages": list(
                dict.fromkeys([*state["next_pages"], *result.next_pages])
            ),
            "category_pages": list(
                dict.fromkeys([*category_pages, *state.get("category_pages", [])])
            )[:8],
            # The assistant reads the site's own navigation and price filter.
            "category_links": dict(
                list((state.get("category_links") or {}).items())[:80]
                + list(result.category_links.items())[:80]
            ),
            "price_filter": result.price_filter or state.get("price_filter"),
            "receipts": state["receipts"] | {request.action_id: _digest(observation)},
            "needs_check": bool(offers),
            "events": _event(
                state,
                "page_observed",
                result.outcome,
                request.action_id,
                observation.duration_ms,
            ),
        }

    @staticmethod
    def revise(state: CaseState, requirements: Document) -> Document:
        revision = state["revision"] + 1
        attempts = state["attempts"]
        if state["pending"] and state["pending"]["kind"] == "page":
            attempts = [*attempts[:-1], attempts[-1] | {"outcome": "superseded"}]
        return {
            "revision": revision,
            "requirements": requirements,
            "status": "running",
            "stop_reason": None,
            "findings": [],
            "match_ids": [],
            "attempts": attempts,
            "needs_check": bool(state["offers"]),
            "events": _event(
                state | {"revision": revision}, "requirements_revised", "user_edit"
            ),
        }

    def verify(self, state: CaseState) -> Document:
        started = perf_counter()
        requirements = _requirements(state)
        offers = tuple(Offer.model_validate(raw) for raw in state["offers"])
        findings = self.verifier(requirements, offers)
        required = requirements.required_fields() | requirements.decision_fields()
        by_offer: dict[str, dict[str, Finding]] = {
            offer.listing_id: {} for offer in offers
        }
        evidence = {
            offer.listing_id: {item.id: item.field for item in offer.evidence}
            for offer in offers
        }
        for finding in findings:
            fields = by_offer.get(finding.listing_id)
            if fields is None or finding.field in fields:
                raise ValueError(
                    "Verifier findings must use known listings and unique fields"
                )
            if any(
                evidence[finding.listing_id].get(key) != finding.field
                for key in finding.evidence_ids
            ):
                raise ValueError(
                    "Verifier findings must reference evidence for the same listing and field"
                )
            if finding.verdict == "pass" and not finding.evidence_ids:
                raise ValueError("A verifier pass requires source evidence")
            fields[finding.field] = finding
        matches = [
            listing_id
            for listing_id, fields in by_offer.items()
            if required
            <= {field for field, finding in fields.items() if finding.verdict == "pass"}
        ]
        # Missing required verdicts must still be visible as unresolved.
        missing = [
            Finding(
                listing_id=listing_id,
                field=field,
                verdict="unknown",
                reason="missing_verdict",
            )
            for listing_id, fields in by_offer.items()
            for field in sorted(required - fields.keys())
        ]
        if state.get("collect_matches"):
            matches = _rank_matches(offers, by_offer, matches, requirements)
        changes = {
            "findings": [
                finding.model_dump(mode="json") for finding in (*findings, *missing)
            ],
            "match_ids": matches,
            "needs_check": False,
            "events": _event(
                state,
                "offers_checked",
                f"{len(matches)} verified",
                duration_ms=round((perf_counter() - started) * 1000),
            ),
        }
        if matches and not state.get("collect_matches"):
            return changes | self.finish(state | changes, "complete", "verified_match")
        return changes


class Coordinator:
    """Synchronous local API. One instance serializes reads and writes to its graph."""

    def __init__(
        self,
        researcher: Researcher,
        verifier: Verifier,
        checkpointer: BaseCheckpointSaver,
    ):
        self._lock = RLock()
        stages = _Stages(researcher, verifier)
        graph = StateGraph(CaseState)
        graph.add_node("step", lambda state: {})
        graph.add_node("clarify", stages.clarify)
        graph.add_node("research", stages.research)
        graph.add_node("wait", stages.wait)
        graph.add_node("consume", stages.consume)
        graph.add_node("verify", stages.verify)
        graph.add_edge(START, "step")
        graph.add_conditional_edges(
            "step", stages.route, ["clarify", "verify", "research", END]
        )
        graph.add_edge("clarify", "wait")
        graph.add_conditional_edges(
            "research", lambda state: "wait" if state["pending"] else END, ["wait", END]
        )
        graph.add_edge("wait", "consume")
        graph.add_edge("consume", "step")
        graph.add_edge("verify", "step")
        self._graph = graph.compile(checkpointer=checkpointer)

    @staticmethod
    def _config(case_id: str) -> Document:
        return {"configurable": {"thread_id": case_id}, "recursion_limit": 600}

    @staticmethod
    def _view(state: CaseState) -> CaseView:
        return CaseView(
            **{
                field: state.get(field, ())
                if field == "prefetch_urls"
                else state.get(field)
                if field == "start_url"
                else state[field]
                for field in CaseView.model_fields
                if field != "pages_scheduled"
            },
            pages_scheduled=len(state["attempts"]),
        )

    def _load(self, case_id: str) -> CaseState:
        snapshot = self._graph.get_state(self._config(case_id))
        if not snapshot.values:
            raise KeyError(f"Unknown case {case_id}")
        if snapshot.next and not snapshot.interrupts:
            # An exception after a committed step leaves remaining work in the checkpoint.
            return self._graph.invoke(None, config=self._config(case_id))
        return snapshot.values

    def _resume(self, state: CaseState, reply: Document) -> CaseView:
        result = self._graph.invoke(
            Command(resume=reply), config=self._config(state["case_id"])
        )
        return self._view(result)

    def start(
        self,
        requirements: Requirements,
        *,
        start_url: str | None = None,
        page_limit: int = 8,
        collect_matches: bool = False,
    ) -> CaseView:
        if type(page_limit) is not int or not 1 <= page_limit <= 50:
            raise ValueError("Page limit must be an integer from 1 to 50")
        case_id = uuid4().hex
        state: CaseState = {
            "case_id": case_id,
            "revision": 1,
            "requirements": requirements.model_dump(mode="json"),
            "start_url": _catalog_url.validate_python(start_url)
            if start_url is not None
            else None,
            "status": "running",
            "pending": None,
            "reply": None,
            "offers": [],
            "findings": [],
            "match_ids": [],
            "attempts": [],
            "next_pages": [],
            "category_pages": [],
            "receipts": {},
            "page_limit": page_limit,
            "collect_matches": collect_matches,
            "needs_check": False,
            "stop_reason": None,
            "events": [],
        }
        state["events"] = _event(state, "case_started", "new_request")
        with self._lock:
            return self._view(self._graph.invoke(state, config=self._config(case_id)))

    def get(self, case_id: str) -> CaseView:
        with self._lock:
            return self._view(self._load(case_id))

    def page_links(self, case_id: str) -> dict:
        """What a case's reads saw besides products: navigation, filters, outcomes."""
        with self._lock:
            state = self._load(case_id)
            outcomes = [
                attempt.get("outcome")
                for attempt in state["attempts"]
                if attempt.get("outcome") != "superseded"
            ]
            return {
                "category_links": dict(state.get("category_links") or {}),
                "price_filter": state.get("price_filter"),
                "next_pages": list(state.get("next_pages") or []),
                "outcome": outcomes[-1] if outcomes else None,
            }

    def trace(self, case_id: str) -> dict:
        from .trace import graph_trace

        with self._lock:
            return graph_trace(self._graph, self._config(case_id))

    def observe(self, observation: PageObservation) -> CaseView:
        with self._lock:
            state = self._load(observation.case_id)
            if observation.revision != state["revision"]:
                raise ValueError("Observation uses a stale case revision")
            previous = state["receipts"].get(observation.action_id)
            if previous is not None:
                if previous != _digest(observation):
                    raise ValueError("Action already has a different observation")
                return self._view(state)
            pending = state["pending"]
            if (
                not pending
                or pending["kind"] != "page"
                or pending["action_id"] != observation.action_id
            ):
                raise ValueError("Observation does not match the pending action")
            if observation.url != pending["url"]:
                raise ValueError("Observation URL does not match the requested page")
            return self._resume(
                state,
                {"kind": "observe", "observation": observation.model_dump(mode="json")},
            )

    def answer(self, case_id: str, action_id: str, value: int) -> CaseView:
        with self._lock:
            state = self._load(case_id)
            pending = state["pending"]
            if (
                not pending
                or pending["kind"] != "clarification"
                or pending["action_id"] != action_id
            ):
                raise ValueError("Answer does not match the pending clarification")
            requirements = Requirements.model_validate(
                state["requirements"] | {pending["field"]: value}
            )
            return self._resume(
                state,
                {
                    "kind": "clarify",
                    "requirements": requirements.model_dump(mode="json"),
                },
            )

    def revise(
        self, case_id: str, requirements: Requirements, *, expected_revision: int
    ) -> CaseView:
        with self._lock:
            state = self._load(case_id)
            if state["revision"] != expected_revision:
                raise ValueError("Edit uses a stale case revision")
            if state["status"] == "cancelled":
                raise ValueError("Start a new case after cancellation")
            updated = requirements.model_dump(mode="json")
            if updated == state["requirements"]:
                return self._view(state)
            if state["pending"]:
                return self._resume(state, {"kind": "revise", "requirements": updated})
            return self._view(
                self._graph.invoke(
                    _Stages.revise(state, updated), config=self._config(case_id)
                )
            )

    def cancel(self, case_id: str) -> CaseView:
        with self._lock:
            state = self._load(case_id)
            if state["pending"]:
                return self._resume(state, {"kind": "cancel"})
            return self._view(state)


@contextmanager
def open_coordinator(
    database: Path | str, researcher: Researcher, verifier: Verifier
) -> Iterator[Coordinator]:
    """Use the same database path to look up or resume a case after restart."""
    with SqliteSaver.from_conn_string(str(database)) as saver:
        yield Coordinator(researcher, verifier, saver)
