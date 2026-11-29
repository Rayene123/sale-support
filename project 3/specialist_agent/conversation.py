"""Route each conversation turn through LangGraph and preserve its trace."""

import re
from threading import RLock
from time import perf_counter
from typing import Literal, TypedDict
from uuid import NAMESPACE_URL, uuid4, uuid5

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from pydantic import Field, ValidationError

from .answer_language import detect_locale, say
from .attributes import words
from .cart import CartReadError, parse_cart
from .clarification import PendingQuestion, QuestionOption, new_task
from .chat import _GREETING, catalog_query, parse_turn
from .money import (
    AmbiguousBudget,
    PriceSpan,
    budget_edit,
    extract_budget,
    original_spans,
)
from .contracts import CompatibilityTarget, Contract, Requirements
from .language import (
    Intent,
    LocalLanguage,
    fallback_intent,
    grounded_reply,
    normalize_budget_words,
)
from .relevance import offer_identity, product_type
from .verifier import verified_case_view
from .shopping_answer import (
    case_facts,
    compare_products,
    display_value,
    empty_answer,
    field_label,
    format_budget,
    project_cards,
    shopping_summary,
)
from .shopping_request import (
    cart_product_request,
    comparison_request,
    multi_tasks,
    merge_request,
    product_ordinals,
    requested_field,
)
from .trace import graph_trace
from .tunisianet import listing_id as retailer_listing_id, page_target


class TurnRequest(Contract):
    message: str = Field(min_length=1, max_length=1200)
    case_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    start_url: str | None = Field(default=None, max_length=2048)
    prior_turn_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")


class CartChange(Contract):
    """What the browser did with one cart change the assistant asked for."""

    id: str = Field(pattern=r"^[1-9][0-9]{0,9}$")
    ok: bool
    error: str | None = Field(default=None, max_length=200)


class TurnResult(Contract):
    kind: Literal["case", "cart", "cart_change"]
    html: str | None = Field(default=None, max_length=500_000)
    changes: list[CartChange] | None = Field(default=None, max_length=10)
    duration_ms: int | None = Field(default=None, ge=0, le=60000)
    case_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")


class TurnState(TypedDict, total=False):
    request: dict
    intent: dict
    previous: str | None
    requirements: dict
    start_url: str | None
    child_case_id: str
    view: str
    pending: str | None
    reply: str
    facts: dict
    events: list[dict]
    tasks: list[dict]
    completed_cases: list[str]
    search_cases: list[str]
    budget_limits: dict
    answer: dict
    displayed: list[dict]
    prior_displayed: list[dict]
    comparison: bool
    cart_followup: str | None
    cart_selection: dict
    question: dict
    legacy: bool


def event(state, name, reason, started=None):
    return [
        *state.get("events", []),
        {
            "name": name,
            "reason": reason,
            "duration_ms": round((perf_counter() - started) * 1000)
            if started is not None
            else None,
        },
    ]


def search_description(requirements: Requirements) -> str:
    text = f"Searching {requirements.query or 'the selected listing'}"
    budget = requirements.max_price_millimes
    return (
        f"{text} with a limit of {format_budget(budget)}"
        if budget is not None
        else text
    )


class Conversation:
    def __init__(self, coordinator, saver, language: LocalLanguage | None):
        self.coordinator = coordinator
        self.turn_lock = RLock()
        self.language = language
        workflow = StateGraph(TurnState)
        workflow.add_node("interpret", self.interpret)
        workflow.add_node("route", self.route)
        workflow.add_node("collect", self.collect)
        workflow.add_node("reply", self.reply)
        workflow.add_edge(START, "interpret")
        workflow.add_edge("interpret", "route")
        workflow.add_conditional_edges(
            "route",
            lambda state: "collect" if state.get("pending") else "reply",
            ["collect", "reply"],
        )
        workflow.add_conditional_edges(
            "collect",
            lambda state: "collect" if state.get("pending") else "reply",
            ["collect", "reply"],
        )
        workflow.add_edge("reply", END)
        self.graph = workflow.compile(checkpointer=saver)

    @staticmethod
    def config(turn_id):
        return {"configurable": {"thread_id": "turn-" + turn_id}}

    def case(self, case_id):
        return verified_case_view(self.coordinator.get(case_id)) if case_id else None

    def interpret(self, state):
        started = perf_counter()
        request = TurnRequest.model_validate(state["request"])
        previous = self.case(request.case_id)
        inferred = None
        language_source = "local rules"
        prior = (
            self.graph.get_state(self.config(request.prior_turn_id)).values
            if request.prior_turn_id
            else {}
        )
        search_cases = prior.get("search_cases") or (
            [request.case_id] if request.case_id else []
        )
        if search_cases:
            target = (
                self.case(search_cases[0])
                if len(search_cases) == 1
                else previous or self.case(search_cases[-1])
            )
            if target:
                previous = target
        if (
            prior.get("question")
            and not request.start_url
            and not new_task(request.message)
        ):
            question = PendingQuestion.model_validate(prior["question"])
            # A reply that is not an answer to the question is a new request.
            # It goes to the model like any other turn instead of looping.
            if question.resolve(request.message) is not None or question.answer_like(
                request.message
            ):
                return self.resolve_question(
                    state, request, prior, question, search_cases, started
                )
        context = {
            "previous_request": previous.requirements.model_dump(mode="json")
            if previous
            else None,
            "previous_products": [
                product["name"] for product in case_facts(previous)["products"]
            ]
            if previous
            else [],
            "search_items": [
                item.requirements.subject or item.requirements.query
                for case_id in search_cases
                if (item := self.case(case_id))
            ],
            "displayed_products_in_order": [
                item["name"] for item in prior.get("displayed", [])
            ],
            "previous_intent": prior.get("intent"),
            "cart_followup": prior.get("cart_followup"),
            "previous_reply": prior.get("reply"),
        }
        if (
            self.language
            and not _GREETING.fullmatch(request.message.strip())
            and not request.start_url
            and not request.message.startswith("https://")
        ):
            if isinstance(self.language, LocalLanguage):
                inferred, decision = self.language.interpret_with_status(
                    request.message, context
                )
                language_source = decision if inferred else "local rules; " + decision
            else:
                inferred = self.language.interpret(request.message, context)
                language_source = "model" if inferred else "local rules"
        locale = detect_locale(
            request.message,
            inferred.language if inferred else None,
            prior.get("intent", {}).get("language"),
        )
        normalized = normalize_budget_words(request.message)
        try:
            local_action = fallback_intent(request.message, previous is not None)
            field = requested_field(request.message)
            if (
                previous
                and field
                and re.match(
                    r"^(?:which|what|is|does|how much|quel|est ce|combien|هل)\b",
                    words(request.message),
                )
                and not request.start_url
                and "https://" not in request.message
            ):
                if not inferred:
                    local_action = "inspect"
                    inferred = Intent(action="inspect", requested_field=field)
                elif inferred.action in {"inspect", "compare"}:
                    local_action = inferred.action
            if inferred and local_action in {"cart", "complements", "checkout"}:
                # The model decides the action. Keywords are an offline fallback.
                local_action = (
                    inferred.action
                    if inferred.action in {"cart", "complements", "checkout"}
                    else None
                )
            tasks = (
                multi_tasks(inferred, request.message)
                if local_action not in {"cart", "complements", "checkout", "clarify"}
                else []
            )
            if tasks:
                action = (
                    "compare"
                    if comparison_request(normalized)
                    or (inferred and inferred.action == "compare")
                    else "search"
                )
                return {
                    "intent": (inferred or Intent(action=action))
                    .model_copy(update={"action": action, "language": locale})
                    .model_dump(mode="json"),
                    "tasks": tasks,
                    "search_cases": search_cases,
                    "comparison": action == "compare",
                    "events": event(
                        state,
                        "interpreted",
                        f"Understood {len(tasks)} product requests ({language_source})",
                        started,
                    ),
                }
            price_spans: list[PriceSpan] = []
            _, limits = extract_budget(normalized, evidence=price_spans)
            if price_spans:
                recorded = " / ".join(
                    f"{span.text!r} [{span.start}:{span.end}] = {span.amount} millimes"
                    for span in original_spans(request.message, normalized, price_spans)
                )
                language_source += f"; price wording {recorded}"
                proposed = inferred.max_price_millimes if inferred else None
                if proposed is not None and proposed != limits.get(
                    "max_price_millimes"
                ):
                    language_source += (
                        "; model price disagreed with the shopper's amount"
                    )
            if inferred and inferred.action in {"search", "refine", "complements"}:
                if previous and inferred.action == "refine":
                    edited = budget_edit(
                        normalized, previous.requirements.max_price_millimes
                    )
                    if edited is not None:
                        limits = {
                            "max_price_millimes": edited,
                            "max_price_exclusive": False,
                        }
                updates = {}
                if inferred.query:
                    product, _ = extract_budget(normalize_budget_words(inferred.query))
                    updates["query"] = catalog_query(product) or None
                if inferred.action == "search":
                    parsed = parse_turn(normalized, None, request.start_url)
                    if req := parsed.get("requirements"):
                        requested_type = product_type(req.subject or req.query or "")
                        translated_type = product_type(updates.get("query") or "")
                        proposed_type = product_type(inferred.subject or "")
                        if (
                            requested_type
                            and translated_type
                            and requested_type != translated_type
                        ):
                            updates["query"] = req.query
                        if not inferred.subject or (
                            requested_type
                            and proposed_type
                            and proposed_type != requested_type
                        ):
                            updates["subject"] = req.subject
                        if req.attributes:
                            explicit = {value.key for value in req.attributes}
                            updates["attributes"] = (
                                *req.attributes,
                                *(
                                    value
                                    for value in inferred.attributes
                                    if value.key not in explicit
                                ),
                            )[:12]
                        if req.require_in_stock:
                            updates["require_in_stock"] = True
                        if req.ranking != "value":
                            updates["preferences"] = (req.ranking,)
                inferred = inferred.model_copy(update=updates)
                if inferred.action == "search" and not inferred.query:
                    inferred = None
        except (AmbiguousBudget, ValidationError):
            return {
                "intent": Intent(action="clarify", language=locale).model_dump(
                    mode="json"
                ),
                "search_cases": search_cases,
                "reply": say(locale, "amount_question"),
                "events": event(
                    state,
                    "clarification_needed",
                    "An item or budget was ambiguous",
                    started,
                ),
            }
        action = local_action
        fallback = {}
        if action == "clarify":
            return {
                "intent": Intent(action="clarify", language=locale).model_dump(
                    mode="json"
                ),
                "search_cases": search_cases,
                "reply": say(locale, "add_to_cart"),
                "events": event(
                    state, "interpreted", "Cart changes happen on Tunisianet", started
                ),
            }
        references = product_ordinals(request.message)
        if inferred is None and references and prior.get("cart_followup") == "item":
            continuation = Intent.model_validate(prior["intent"])
            inferred = continuation.model_copy(update={"reference": references[0]})
        if prior.get("cart_followup") == "accessory" and (
            inferred is None or inferred.action == "search"
        ):
            parsed = parse_turn(normalized, None)
            cue = parsed.get("requirements")
            if cue:
                previous_cart = Intent.model_validate(prior["intent"])
                inferred = (
                    inferred
                    or Intent(
                        action="complements",
                        query=cue.query,
                        attributes=cue.attributes,
                        require_in_stock=cue.require_in_stock,
                        preferences=(cue.ranking,),
                    )
                ).model_copy(
                    update={
                        "action": "complements",
                        "reference": previous_cart.reference,
                    }
                )
                _, limits = extract_budget(normalized)
        if inferred is None:
            fallback = (
                parse_turn(normalized, previous, request.start_url)
                if action is None
                else {}
            )
            if "requirements" in fallback:
                refinement = previous is not None and (
                    fallback["requirements"].query == previous.requirements.query
                    and not re.match(
                        r"^(?:find|show|search|i want|i need)\b", request.message, re.I
                    )
                )
                if refinement and len(search_cases) > 1:
                    inferred = Intent(action="refine")
                else:
                    inferred = Intent(action="refine" if refinement else "search")
            elif action == "complements" and (
                accessory := cart_product_request(normalized)
            ):
                inferred = Intent(
                    action="complements",
                    query=accessory.query,
                    subject=accessory.subject,
                    attributes=accessory.attributes,
                )
            elif action == "inspect":
                inferred = Intent(
                    action="inspect", reference=references[0] if references else None
                )
            elif "view" in fallback:
                inferred = Intent(action="cart")
            else:
                inferred = Intent(
                    action=action or ("explain" if "explain" in fallback else "greet")
                )
        return {
            "intent": inferred.model_copy(update={"language": locale}).model_dump(
                mode="json"
            ),
            "previous": previous.case_id if previous else request.case_id,
            "search_cases": search_cases,
            "prior_displayed": prior.get("displayed", []),
            "budget_limits": limits,
            "requirements": fallback["requirements"].model_dump(mode="json")
            if "requirements" in fallback
            else None,
            "start_url": fallback.get("start_url") or request.start_url,
            "reply": fallback.get("reply", ""),
            "events": event(
                state,
                "interpreted",
                f"Understood as {inferred.action} ({language_source})",
                started,
            ),
        }

    def ask(self, state, action, prompt, *, options=(), field=None, source=None):
        request = state["request"]
        locale = state.get("intent", {}).get("language", "en")
        if locale != "en":
            prompt = say(
                locale,
                {
                    "inspect": "which_item",
                    "refine": "which_refine",
                    "cart_item": "which_cart",
                    "cart_model": "model_question",
                }[action],
            )
        question = PendingQuestion(
            action=action,
            prompt=prompt,
            options=options,
            field=field,
            source_case=source.case_id if source else None,
            source_revision=source.revision if source else None,
            original=state.get("cart_selection", {}).get("wording")
            or request["message"],
            intent=state.get("intent"),
            limits=state.get("budget_limits", {}),
            language=state.get("intent", {}).get("language", "en"),
        )
        return {"reply": prompt, "question": question.model_dump(mode="json")}

    def resolve_question(self, state, request, prior, question, roots, started):
        selected = question.resolve(request.message)
        common = {
            "search_cases": roots,
            "previous": prior.get("previous"),
            "prior_displayed": prior.get("displayed", []),
            "events": event(
                state,
                "interpreted",
                f"Answered pending {question.action} question",
                started,
            ),
        }
        if selected is None:
            return common | {
                "intent": Intent(
                    action="clarify", language=question.language
                ).model_dump(mode="json"),
                "question": question.model_dump(mode="json"),
                "reply": question.prompt,
            }
        if question.action == "inspect":
            return common | {
                "intent": Intent(
                    action="search",
                    requested_field=question.field,
                    language=question.language,
                ).model_dump(mode="json"),
                "start_url": selected.url,
            }
        if question.action == "refine":
            original = Intent.model_validate(question.intent or {"action": "refine"})
            target = self.case(selected.id)
            if not target or selected.id not in roots:
                return common | {
                    "intent": Intent(action="clarify").model_dump(mode="json"),
                    "reply": question.prompt,
                }
            message = normalize_budget_words(question.original)
            parsed = parse_turn(message, target)
            return common | {
                "intent": original.model_copy(
                    update={"target_item": roots.index(selected.id) + 1}
                ).model_dump(mode="json"),
                "previous": target.case_id,
                "requirements": parsed["requirements"].model_dump(mode="json")
                if parsed.get("requirements")
                else None,
                "budget_limits": question.limits,
            }
        option = question.options[0] if question.action == "cart_model" else selected
        cart_intent = Intent.model_validate(
            question.intent or {"action": "complements"}
        )
        return common | {
            "intent": cart_intent.model_dump(mode="json"),
            "budget_limits": question.limits,
            "cart_selection": {
                "url": option.url,
                "variant": option.variant,
                "reference": selected if question.action == "cart_model" else None,
                "requires_fit": question.field == "spec_compatibility",
                "wording": question.original,
            },
        }

    def start_search(self, state, requirements, start_url=None):
        started = perf_counter()
        case = self.coordinator.start(
            requirements,
            start_url=start_url,
            page_limit=8,
            collect_matches=not (start_url and retailer_listing_id(start_url)),
        )
        return {
            "pending": "case",
            "child_case_id": case.case_id,
            "requirements": requirements.model_dump(mode="json"),
            "events": event(
                state,
                "search_requested",
                search_description(requirements),
                started,
            ),
        }

    def route(self, state):
        intent = Intent.model_validate(state["intent"])
        locale = intent.language
        if state.get("legacy"):
            if len(state.get("tasks", [])) > 1 or intent.action == "complements":
                return {
                    "reply": "Use The Specialist chat panel to continue a multi-step request."
                }
            if intent.action in {"cart", "checkout"}:
                return {"view": "cart", "reply": "I'll check your Tunisianet cart."}
        if state.get("tasks"):
            return self.next_task(state)
        if intent.action == "clarify":
            return {
                "reply": state.get("reply") or "Which product or task did you mean?"
            }
        if intent.action in {"cart", "complements", "checkout"}:
            return {
                "pending": "cart",
                "events": event(
                    state, "cart_requested", "Read the current Tunisianet cart"
                ),
            }
        roots = state.get("search_cases", [])
        previous = self.case(state.get("previous"))
        if intent.action == "refine" and len(roots) > 1:
            if intent.target_item is None or intent.target_item > len(roots):
                options = tuple(
                    QuestionOption(
                        id=item.case_id,
                        name=item.requirements.subject
                        or item.requirements.query
                        or "Product",
                    )
                    for root in roots
                    if (item := self.case(root))
                )
                return self.ask(
                    state,
                    "refine",
                    "Which item do you want to change? Give its product name or number.",
                    options=options,
                    source=previous,
                )
            previous = self.case(roots[intent.target_item - 1])
        if intent.action in {"search", "refine", "retry"}:
            try:
                if state.get("requirements"):
                    requirements = Requirements.model_validate(state["requirements"])
                else:
                    use_previous = previous and intent.action in {"refine", "retry"}
                    requirements = merge_request(
                        intent,
                        state["request"]["message"],
                        local=parse_turn(
                            normalize_budget_words(state["request"]["message"]), None
                        ).get("requirements"),
                        limits=state.get("budget_limits", {}),
                        previous=previous.requirements if use_previous else None,
                    )
            except ValidationError:
                return {
                    "reply": "I couldn't read the requested filters. Tell me the product and your budget in one sentence."
                }
            start = page_target(state["start_url"]) if state.get("start_url") else None
            if not start and previous and intent.action in {"retry", "refine"}:
                prior_start = previous.start_url
                if (
                    not prior_start
                    or not retailer_listing_id(prior_start)
                    or intent.action == "retry"
                ):
                    start = prior_start
            if not requirements.query and not start:
                return {"reply": "What product should I look for?"}
            if start and retailer_listing_id(start):
                field = intent.requested_field or requested_field(
                    state["request"]["message"]
                )
                if field:
                    values = requirements.model_dump()
                    values.update(requested_field=field, require_in_stock=False)
                    requirements = Requirements.model_validate(values)
            if any(
                re.search(r"\b(?:must|doit|obligatoire|required)\b", phrase, re.I)
                for phrase in requirements.unresolved
            ):
                return {
                    "reply": "What measurable requirement should I check for that must-have?"
                }
            result = self.start_search(state, requirements, start)
            if not (start and retailer_listing_id(start)):
                if intent.action == "refine" and len(roots) > 1:
                    index = intent.target_item - 1
                    result["search_cases"] = [
                        *roots[:index],
                        result["child_case_id"],
                        *roots[index + 1 :],
                    ]
                else:
                    result["search_cases"] = [result["child_case_id"]]
            return result
        if intent.action == "inspect":
            displayed = state.get("prior_displayed", [])
            field = intent.requested_field or requested_field(
                state["request"]["message"]
            )
            if intent.reference is None:
                ordinals = product_ordinals(state["request"]["message"])
                if len(ordinals) == 1:
                    intent = intent.model_copy(update={"reference": ordinals[0]})
            if displayed and (intent.reference is not None or len(displayed) == 1):
                index = (intent.reference or 1) - 1
                if index < len(displayed):
                    return self.start_search(
                        state,
                        Requirements(
                            require_in_stock=False,
                            requested_field=intent.requested_field
                            or requested_field(state["request"]["message"]),
                        ),
                        displayed[index]["url"],
                    )
                return self.ask(
                    state,
                    "inspect",
                    "That product number isn't in the previous answer. Which listing should I check?",
                    options=displayed,
                    field=field,
                    source=previous,
                )
            if len(displayed) > 1:
                return self.ask(
                    state,
                    "inspect",
                    "Which product should I check? Give its name or number from the last answer.",
                    options=displayed,
                    field=field,
                    source=previous,
                )
            if previous:
                matches = {
                    offer.listing_id: offer
                    for offer in previous.offers
                    if offer.listing_id in previous.match_ids
                }
                if intent.reference is None and len(matches) > 1:
                    options = tuple(
                        QuestionOption(
                            id=item.listing_id, name=item.title, url=item.url
                        )
                        for key in previous.match_ids
                        if (item := matches.get(key))
                    )
                    return self.ask(
                        state,
                        "inspect",
                        "Which product should I check? You can say the first one or give me its name.",
                        options=options,
                        field=field,
                        source=previous,
                    )
                index = (intent.reference or 1) - 1
                if index < len(matches):
                    target = matches[previous.match_ids[index]]
                    return self.start_search(
                        state,
                        Requirements(
                            require_in_stock=False,
                            requested_field=intent.requested_field
                            or requested_field(state["request"]["message"]),
                        ),
                        target.url,
                    )
            return {
                "reply": "Which product should I check? Paste its Tunisianet link or tell me its name."
            }
        if intent.action in {"compare", "explain"} and previous:
            facts = case_facts(previous)
            if intent.action == "compare":
                displayed = state.get("prior_displayed", [])
                catalog = {
                    product["url"]: product
                    for case_id in [*roots, previous.case_id]
                    for product in case_facts(self.case(case_id))["products"]
                }
                references = intent.comparison_references or product_ordinals(
                    state["request"]["message"]
                )
                if len(references) >= 2 and displayed:
                    if max(references) > len(displayed):
                        return {
                            "reply": "Which two of the displayed products should I compare?"
                        }
                    selected = [displayed[index - 1]["url"] for index in references[:2]]
                    facts["products"] = [
                        catalog[url] for url in selected if url in catalog
                    ]
                elif len(roots) > 1:
                    candidates = [
                        case_facts(self.case(case_id))["products"][:1]
                        for case_id in roots
                    ]
                    facts["products"] = [item for group in candidates for item in group]
            if intent.action == "compare" and len(facts["products"]) < 2:
                return {
                    "reply": "I need two verified listings to compare. Tell me which products you want to compare."
                }
            return {
                "facts": facts,
                "reply": (
                    compare_products(
                        facts["products"],
                        intent.requested_field
                        or requested_field(state["request"]["message"]),
                        locale,
                    )
                    if intent.action == "compare"
                    else shopping_summary(facts, locale)
                    if facts["products"]
                    else empty_answer(previous, locale)
                ),
                "events": event(
                    state,
                    "prior_evidence_used",
                    "Used verified facts from the earlier search",
                ),
            }
        if intent.action == "cancel":
            if previous and previous.pending:
                self.coordinator.cancel(previous.case_id)
                return {"reply": "I stopped the current search."}
            return {"reply": "There’s no active search to stop."}
        if intent.action == "greet" and _GREETING.fullmatch(
            state["request"]["message"].strip()
        ):
            return {"reply": say(locale, "greet")}
        return {
            "reply": state.get("reply")
            or (
                "Tell me what you're shopping for. You can include a budget or ask about your cart."
                if intent.action == "greet"
                else "What product or cart item would you like me to check?"
            )
        }

    def next_task(self, state):
        tasks = state["tasks"]
        job, *remaining = tasks
        result = self.start_search(
            state, Requirements.model_validate(job["requirements"]), job["url"]
        )
        return result | {"tasks": remaining}

    def collect(self, state):
        pending = state["pending"]
        provided = TurnResult.model_validate(interrupt({"kind": pending}))
        if provided.kind != pending:
            raise ValueError("The reply does not match the pending shopping action.")
        started = perf_counter()
        result = {"pending": None}
        intent = Intent.model_validate(state["intent"])
        locale = intent.language
        if pending == "cart":
            try:
                cart = parse_cart(provided.html or "")
            except CartReadError:
                return result | {
                    "reply": "I couldn't read your Tunisianet cart. Open it on Tunisianet and try again.",
                    "events": event(
                        state,
                        "cart_failed",
                        "The browser could not read the cart",
                        started,
                    ),
                }
            names = [item.name for item in cart.items]
            result["events"] = event(
                state, "cart_read", f"Read {len(names)} cart lines", started
            )
            if provided.duration_ms is not None:
                result["events"][-1]["duration_ms"] = provided.duration_ms
            if not names:
                return result | {"reply": say(locale, "empty_cart")}
            if intent.action != "complements":
                rows = [f"{item.quantity} × {item.name}" for item in cart.items]
                total = (
                    " " + say(locale, "cart_total", total=cart.total)
                    if cart.total
                    else ""
                )
                result["facts"] = {
                    "cart": rows,
                    "total": cart.total,
                    "checkout": intent.action == "checkout",
                }
                result["reply"] = (
                    say(locale, "cart_contents", rows=", ".join(rows)) + total
                )
                if intent.action == "checkout":
                    result["reply"] += " " + say(locale, "checkout")
                    result["view"] = "cart"
                return result
            remembered = state.get("cart_selection", {})
            captured = tuple(
                QuestionOption(
                    id=retailer_listing_id(item.url),
                    name=item.name,
                    url=item.url,
                    reference=item.reference,
                    variant=item.variant,
                )
                for item in cart.items
            )
            if remembered.get("url"):
                picked = [
                    index
                    for index, item in enumerate(captured)
                    if (item.url, item.variant)
                    == (remembered["url"], remembered.get("variant"))
                ]
                if len(picked) != 1:
                    return result | self.ask(
                        state,
                        "cart_item",
                        "The cart changed. Which item should I use now?",
                        options=captured,
                        field="spec_compatibility"
                        if remembered.get("requires_fit")
                        else None,
                    )
                index = picked[0]
            else:
                index = (intent.reference or 1) - 1
            if index >= len(cart.items) or (
                not remembered.get("url")
                and intent.reference is None
                and len(cart.items) > 1
            ):
                fit = re.search(
                    r"\b(?:compatible|fits?|works? with|right for|convient|compatibilite)\b",
                    words(state["request"]["message"]),
                )
                return result | self.ask(
                    state,
                    "cart_item",
                    "Which cart item should I use? Give its item number.",
                    options=captured,
                    field="spec_compatibility" if fit else None,
                )
            selected = cart.items[index]
            if not intent.query:
                return result | {
                    "reply": f"What kind of accessory would you like for {selected.name}?",
                    "cart_followup": "accessory",
                }
            name = selected.name
            context = {
                "cart_item": name,
                "cart_listing": selected.url,
                "cart_variant": selected.variant,
                "compatibility": "Exact fit has not been verified.",
            }
            requested_fit = re.search(
                r"\b(compatible|fits?|will work with|works? with|right for|convient|compatibilite)\b",
                words(state["request"]["message"]),
            )
            requested_fit = bool(
                requested_fit or state.get("cart_selection", {}).get("requires_fit")
            )
            reference = (
                state.get("cart_selection", {}).get("reference") or selected.reference
            )
            # A cart variant is not necessarily its base product's model.
            if selected.variant and not state.get("cart_selection", {}).get(
                "reference"
            ):
                reference = None
            if requested_fit and not reference:
                return result | self.ask(
                    state,
                    "cart_model",
                    "What is the exact model number? I need it to check what fits.",
                    options=(captured[index],),
                    field="spec_compatibility",
                )
            relation = None
            if requested_fit:
                relation = CompatibilityTarget(
                    listing_id=retailer_listing_id(selected.url),
                    listing_url=selected.url,
                    variant=selected.variant,
                    reference=reference,
                    source="shopper_reference"
                    if state.get("cart_selection", {}).get("reference")
                    else "cart_reference",
                    relationship="variant" if selected.variant else "model",
                )
            try:
                requirements = merge_request(
                    intent,
                    remembered.get("wording", state["request"]["message"]),
                    local=cart_product_request(
                        normalize_budget_words(
                            remembered.get("wording", state["request"]["message"])
                        )
                    ),
                    limits=state.get("budget_limits", {}),
                    extra={"compatibility_target": relation},
                )
            except ValidationError:
                return result | {
                    "reply": "Could you confirm the accessory and its filters?"
                }
            updated = state | result | {"facts": context}
            return (
                result | self.start_search(updated, requirements) | {"facts": context}
            )

        case = self.case(state["child_case_id"])
        completed = [*state.get("completed_cases", []), case.case_id]
        if case.status == "cancelled":
            return result | {
                "tasks": [],
                "completed_cases": completed,
                "reply": "I stopped the search.",
                "events": event(state, "catalog_finished", "Search stopped", started),
            }
        if state.get("tasks"):
            progressed = state | {
                "completed_cases": completed,
                "events": event(
                    state,
                    "catalog_finished",
                    f"Verified {len(case.match_ids)} listings",
                    started,
                ),
            }
            return self.next_task(progressed) | {"completed_cases": completed}
        facts = state.get("facts", {}) | case_facts(case, current_decision=True)
        if "tasks" in state and not state.get("comparison"):
            result["search_cases"] = completed
        if len(completed) > 1:
            cases = [self.case(case_id) for case_id in completed]
            groups = [case_facts(item, current_decision=True) for item in cases]
            results = []
            for item, group in zip(cases, groups, strict=True):
                label = (
                    item.requirements.subject or item.requirements.query or "Product"
                )
                if group["products"]:
                    summary = shopping_summary(group, locale)
                elif group["expired_matches"]:
                    summary = say(locale, "stale")
                else:
                    summary = empty_answer(item, locale)
                results.append(f"{label} · {summary}")
            products = [
                product for group in groups for product in group["products"][:2]
            ]
            if state.get("comparison"):
                selected = [
                    group["products"][0] for group in groups if group["products"]
                ]
                if len(selected) >= 2:
                    results.insert(
                        0,
                        compare_products(
                            selected,
                            intent.requested_field
                            or requested_field(state["request"]["message"]),
                            locale,
                        ),
                    )
            return result | {
                "completed_cases": completed,
                "search_cases": completed,
                "facts": {"products": products, "groups": groups},
                "reply": "\n".join(results),
                "events": event(
                    state,
                    "catalog_finished",
                    f"Completed {len(completed)} item searches",
                    started,
                ),
            }
        field = case.requirements.requested_field
        if facts.get("cart_item") and facts["products"]:
            target = case.requirements.compatibility_target
            selected_id = facts["products"][0]["id"]
            confirmed_fit = target is not None and any(
                finding.verdict == "pass"
                and finding.listing_id == selected_id
                and finding.compatibility_target == target
                and facts["products"][0]["fresh"]
                and any(
                    fact["id"] in finding.evidence_ids
                    for fact in facts["products"][0]["facts"]
                )
                for finding in case.findings
            )
            if confirmed_fit:
                facts["compatibility"] = (
                    "The retailer lists the cart item's model as compatible."
                )
                text = say(
                    locale,
                    "fit",
                    name=facts["products"][0]["name"],
                    reference=target.reference,
                    target=facts["cart_item"],
                )
            else:
                text = say(locale, "general_accessory", target=facts["cart_item"])
        elif facts["products"] and field:
            product = facts["products"][0]
            value = display_value(product, field, locale)
            label = field_label(field, locale)
            text = say(
                locale,
                "field_unknown" if value is None else "inspect",
                label=label,
                name=product["name"],
                value=value,
            )
        elif facts["products"]:
            text = shopping_summary(facts, locale)
        elif facts["expired_matches"]:
            text = say(locale, "stale")
        else:
            text = empty_answer(case, locale)
            if case.stop_reason == "no_matching_offer":
                contradictions = {
                    check.listing_id
                    for check in case.findings
                    if check.field == "product_title" and check.verdict == "fail"
                }
                related_only = bool(case.offers) and all(
                    offer.listing_id in contradictions
                    or offer_identity(
                        case.requirements.subject or case.requirements.query, offer
                    )
                    is False
                    for offer in case.offers
                )
                if related_only:
                    text = say(locale, "related_only")
        return result | {
            "facts": facts,
            "completed_cases": completed,
            "reply": text,
            "events": event(
                state,
                "catalog_finished",
                f"Verified {len(case.match_ids)} listings",
                started,
            ),
        }

    def reply(self, state):
        started = perf_counter()
        intent = Intent.model_validate(state["intent"])
        fallback = state["reply"]
        products = state.get("facts", {}).get("products", [])
        conversational = (
            fallback.replace("I'd pick ", "My recommendation is ", 1)
            if fallback.startswith("I'd pick ")
            else fallback
        )
        if self.language and (products or "\n" in fallback):
            styled, source = self.language.write(
                intent.language,
                state.get("facts", {})
                | {
                    "answer": fallback,
                    "conversational": conversational,
                },
                fallback,
            )
            if styled.split() not in (
                fallback.split(),
                conversational.split(),
            ) and not grounded_reply(styled, fallback, state.get("facts", {})):
                styled, source = fallback, "fallback"
        else:
            styled, source = fallback, "plain"
        return {
            "reply": styled,
            "answer": {
                "language": intent.language,
                "decision": state.get("facts", {}).get("decision"),
                "cards": project_cards(products),
            },
            "displayed": [
                {
                    "id": product["id"],
                    "name": product["name"],
                    "url": product["url"],
                    "reference": product["verified"].get("spec_reference"),
                }
                for product in products
            ]
            or state.get("prior_displayed", []),
            "events": event(state, "replied", f"Reply source: {source}", started),
        }

    def view(self, turn_id, state):
        result = {"turn_id": turn_id, "pending": state.get("pending")}
        if state.get("pending") == "case":
            result["case"] = self.case(state["child_case_id"]).model_dump(mode="json")
        elif not state.get("pending"):
            result |= {
                "reply": state["reply"],
                "view": state.get("view"),
                "answer": state.get("answer"),
            }
        return result

    def start(self, request, *, legacy=False):
        with self.turn_lock:
            turn_id = uuid4().hex
            if (
                request.prior_turn_id
                and not request.start_url
                and not new_task(request.message)
            ):
                prior = self.graph.get_state(self.config(request.prior_turn_id)).values
                if prior.get("question"):
                    question = PendingQuestion.model_validate(prior["question"])
                    if question.resolve(request.message) is not None:
                        turn_id = uuid5(
                            NAMESPACE_URL, "specialist-question:" + question.id
                        ).hex
                        saved = self.graph.get_state(self.config(turn_id)).values
                        if saved:
                            return self.view(turn_id, saved)
            state = self.graph.invoke(
                {"request": request.model_dump(mode="json"), "legacy": legacy},
                self.config(turn_id),
            )
            return self.view(turn_id, state)

    def resume(self, turn_id, provided):
        with self.turn_lock:
            return self._resume(turn_id, provided)

    def _resume(self, turn_id, provided):
        config = self.config(turn_id)
        snapshot = self.graph.get_state(config)
        if not snapshot.values:
            raise KeyError("Unknown turn")
        if not snapshot.values.get("pending"):
            if provided.case_id and provided.case_id not in snapshot.values.get(
                "completed_cases", []
            ):
                raise ValueError("This result refers to a different search item.")
            return self.view(turn_id, snapshot.values)
        if snapshot.values["pending"] != provided.kind:
            raise ValueError("This turn is awaiting a different action.")
        if provided.kind == "case":
            child = snapshot.values["child_case_id"]
            if provided.case_id and provided.case_id != child:
                if provided.case_id in snapshot.values.get("completed_cases", []):
                    return self.view(turn_id, snapshot.values)
                raise ValueError("This result refers to a different search item.")
            if not provided.case_id and (
                snapshot.values.get("tasks") or snapshot.values.get("completed_cases")
            ):
                raise ValueError("Supply the active case ID for a multi-item search.")
            if self.case(child).pending:
                raise ValueError("This search is still running.")
        state = self.graph.invoke(
            Command(resume=provided.model_dump(mode="json")), config
        )
        return self.view(turn_id, state)

    def trace(self, turn_id):
        config = self.config(turn_id)
        trace = graph_trace(self.graph, config)
        state = self.graph.get_state(config).values
        trace["timeline"] = state.get("events", [])
        child = state.get("child_case_id")
        if child:
            trace["catalog"] = self.coordinator.trace(child)
        if len(state.get("completed_cases", [])) > 1:
            trace["catalog_runs"] = state["completed_cases"]
        return trace
