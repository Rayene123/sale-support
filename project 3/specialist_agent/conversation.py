"""Route each conversation turn through LangGraph and preserve its trace."""

import re
from time import perf_counter
from typing import Literal, TypedDict
from uuid import uuid4

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from pydantic import Field, ValidationError

from .attributes import words
from .cart import CartReadError, parse_cart
from .chat import _GREETING, catalog_query, parse_turn
from .money import AmbiguousBudget, budget_edit, extract_budget, mentions_budget
from .contracts import AttributeConstraint, Contract, Requirements
from .language import Intent, LocalLanguage, fallback_intent, normalize_budget_words
from .relevance import offer_matches, product_type
from .response import render_response
from .shopping_answer import (
    case_facts,
    compare_products,
    display_value,
    field_label,
    format_budget,
    shopping_summary,
)
from .shopping_request import (
    comparison_request,
    multi_tasks,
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


class TurnResult(Contract):
    kind: Literal["case", "cart"]
    html: str | None = Field(default=None, max_length=500_000)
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
        if not case_id:
            return None
        case = self.coordinator.get(case_id)
        if case.requirements.category != "catalog" or not case.match_ids:
            return case
        # Saved runs from earlier versions may contain titles accepted by the former
        # keyword verifier. Don't reuse them in explanations or comparisons.
        offers = {offer.listing_id: offer for offer in case.offers}
        kept = []
        for listing_id in case.match_ids:
            offer = offers[listing_id]
            if offer_matches(
                case.requirements.subject or case.requirements.query,
                offer,
                detail_only=True,
            ):
                kept.append(listing_id)
        if len(kept) == len(case.match_ids):
            return case
        return case.model_copy(
            update={
                "match_ids": tuple(kept),
                "stop_reason": case.stop_reason if kept else "no_matching_offer",
            }
        )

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
            target = self.case(search_cases[0]) if len(search_cases) == 1 else None
            if target:
                previous = target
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
        normalized = normalize_budget_words(request.message)
        try:
            local_action = fallback_intent(request.message, previous is not None)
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
                    .model_copy(update={"action": action})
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
            if inferred and inferred.action in {"search", "refine", "complements"}:
                _, limits = extract_budget(normalized)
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
                        if requested_type and proposed_type != requested_type:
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
                if "max_price_millimes" in limits:
                    updates.update(
                        max_price_millimes=limits["max_price_millimes"],
                        remove_budget=False,
                    )
                elif not mentions_budget(request.message):
                    updates["max_price_millimes"] = None
                if inferred.remove_budget and not re.search(
                    r"\b(?:no|remove|ignore|without|sans|enleve)\b",
                    words(request.message),
                ):
                    updates["remove_budget"] = False
                inferred = inferred.model_copy(update=updates)
                if inferred.action == "search" and not inferred.query:
                    inferred = None
            else:
                limits = {}
        except (AmbiguousBudget, ValidationError):
            return {
                "intent": Intent(action="clarify").model_dump(mode="json"),
                "search_cases": search_cases,
                "reply": "Could you confirm the product and budget in DT for each item?",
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
                "intent": Intent(action="clarify").model_dump(mode="json"),
                "search_cases": search_cases,
                "reply": "Open the product on Tunisianet and use its Add to cart button.",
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
            "intent": inferred.model_dump(mode="json"),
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
                return {
                    "reply": "Which item do you want to change? Give its product name or number."
                }
            previous = self.case(roots[intent.target_item - 1])
        if intent.action in {"search", "refine", "retry"}:
            try:
                if state.get("requirements"):
                    requirements = Requirements.model_validate(state["requirements"])
                else:
                    use_previous = previous and intent.action in {"refine", "retry"}
                    values = (
                        previous.requirements.model_dump()
                        if use_previous
                        else {"require_in_stock": False}
                    )
                    if intent.query:
                        values["query"] = intent.query.strip()
                        values["subject"] = (
                            catalog_query(intent.subject)
                            if intent.subject
                            else values["query"]
                        )
                    if intent.remove_budget:
                        values.update(
                            max_price_millimes=None,
                            min_price_millimes=None,
                            max_price_exclusive=False,
                        )
                    if intent.max_price_millimes is not None:
                        values["max_price_millimes"] = intent.max_price_millimes
                    if intent.require_in_stock is not None:
                        values["require_in_stock"] = intent.require_in_stock
                    changed_keys = {attr.key for attr in intent.attributes}
                    values["attributes"] = (
                        *(
                            attr
                            for attr in values.get("attributes", ())
                            if attr["key"] not in changed_keys
                        ),
                        *intent.attributes,
                    )
                    if intent.soft_attributes:
                        values["preferences"] = intent.soft_attributes
                    if intent.use_case:
                        values["use_case"] = intent.use_case
                    if intent.preferences:
                        values["ranking"] = intent.preferences[0]
                    values.update(state.get("budget_limits", {}))
                    requirements = Requirements.model_validate(values)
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
                return {
                    "reply": "That product number isn't in the previous answer. Which listing should I check?"
                }
            if len(displayed) > 1:
                return {
                    "reply": "Which product should I check? Give its name or number from the last answer."
                }
            if previous:
                matches = {
                    offer.listing_id: offer
                    for offer in previous.offers
                    if offer.listing_id in previous.match_ids
                }
                if intent.reference is None and len(matches) > 1:
                    return {
                        "reply": "Which product should I check? You can say the first one or give me its name."
                    }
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
                    )
                    if intent.action == "compare"
                    else shopping_summary(facts)
                    if facts["products"]
                    else render_response(previous).text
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
                return result | {"reply": "Your Tunisianet cart is empty."}
            if intent.action != "complements":
                rows = [f"{item.quantity} × {item.name}" for item in cart.items]
                total = f" Your total is {cart.total}." if cart.total else ""
                result["facts"] = {
                    "cart": rows,
                    "total": cart.total,
                    "checkout": intent.action == "checkout",
                }
                result["reply"] = "Your cart has " + ", ".join(rows) + "." + total
                if intent.action == "checkout":
                    result["reply"] += (
                        " Review it in Cart, then select Continue to checkout."
                    )
                    result["view"] = "cart"
                return result
            index = (intent.reference or 1) - 1
            if index >= len(cart.items) or (
                intent.reference is None and len(cart.items) > 1
            ):
                return result | {
                    "reply": "Which cart item should I use? Give its item number.",
                    "cart_followup": "item",
                }
            selected = cart.items[index]
            if not intent.query:
                return result | {
                    "reply": f"What kind of accessory would you like for {selected.name}?",
                    "cart_followup": "accessory",
                }
            name, query = selected.name, intent.query
            context = {
                "cart_item": name,
                "cart_listing": selected.url,
                "cart_variant": selected.variant,
                "compatibility": "Exact fit has not been verified.",
            }
            requested_fit = re.search(
                r"\b(compatible|fits?|compatibilite)\b",
                words(state["request"]["message"]),
            )
            # Look for a model reference with letters and digits rather than inferring fit from a category.
            references = re.findall(
                r"\b(?=[A-Za-z0-9-]{5,24}\b)(?=[A-Za-z0-9-]*[A-Za-z])(?=[A-Za-z0-9-]*\d)[A-Za-z][A-Za-z0-9-]+\b",
                " ".join(filter(None, (name, selected.variant if selected else None))),
            )
            references = list(
                dict.fromkeys(
                    ref
                    for ref in references
                    if not re.fullmatch(
                        r"\d+(?:GB|Go|TB|To)|(?:DDR|USB|HDMI|NVMe)\d+", ref, re.I
                    )
                )
            )
            if requested_fit and len(references) != 1:
                return result | {
                    "reply": "What is the exact model number? I need it to check what fits."
                }
            attributes = ()
            if requested_fit:
                attributes = (
                    AttributeConstraint(
                        key="compatibility", operator="contains", value=references[0]
                    ),
                )
                context["compatibility"] = (
                    "Require an explicit match to model " + references[0]
                )
            try:
                requirements = Requirements.model_validate(
                    {
                        "query": query,
                        "subject": query,
                        "require_in_stock": bool(intent.require_in_stock),
                        "max_price_millimes": intent.max_price_millimes,
                        "attributes": (*intent.attributes, *attributes),
                        "preferences": intent.soft_attributes,
                        "use_case": intent.use_case,
                        "ranking": intent.preferences[0]
                        if intent.preferences
                        else "value",
                    }
                    | state.get("budget_limits", {})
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
        response = render_response(case)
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
                    summary = shopping_summary(group)
                elif group["expired_matches"]:
                    summary = "The price or availability check has expired. I need a fresh read."
                else:
                    summary = render_response(item).text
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
            confirmed_fit = any(
                attr.key == "compatibility" for attr in case.requirements.attributes
            )
            if confirmed_fit:
                facts["compatibility"] = (
                    "The retailer lists the cart item's model as compatible."
                )
                text = f"I found an accessory whose listing confirms compatibility with {facts['cart_item']}."
            else:
                text = f"Here’s an accessory to consider for {facts['cart_item']}. I couldn't confirm the exact fit."
        elif facts["products"] and field:
            product = facts["products"][0]
            value = display_value(product, field)
            label = field_label(field)
            text = (
                f"I couldn't verify the current {label} for {product['name']}."
                if value is None
                else f"{product['name']} — {label}: {value}."
            )
        elif facts["products"]:
            text = shopping_summary(facts)
        elif facts["expired_matches"]:
            text = "The price or availability check has expired. I need a fresh read before I can recommend a product."
        else:
            text = response.text
            if case.stop_reason == "no_matching_offer":
                related_only = bool(case.offers) and not any(
                    offer_matches(case.requirements.query, offer)
                    for offer in case.offers
                )
                if related_only:
                    text = "The search returned related items, but none sold the product you asked for."
                elif case.requirements.max_price_millimes is not None:
                    text = f"I found no matching listings within {format_budget(case.requirements.max_price_millimes)} on the pages I checked."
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
            if styled.split() not in (fallback.split(), conversational.split()):
                styled, source = fallback, "fallback"
        else:
            styled, source = fallback, "plain"
        return {
            "reply": styled,
            "answer": {
                "cards": [
                    {
                        "title": product["name"],
                        "url": product["url"],
                        "facts": product["facts"][:20],
                    }
                    for product in products
                ]
            },
            "displayed": [
                {"id": product["id"], "name": product["name"], "url": product["url"]}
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

    def start(self, request):
        turn_id = uuid4().hex
        state = self.graph.invoke(
            {"request": request.model_dump(mode="json")}, self.config(turn_id)
        )
        return self.view(turn_id, state)

    def resume(self, turn_id, provided):
        config = self.config(turn_id)
        snapshot = self.graph.get_state(config)
        if not snapshot.values:
            raise KeyError("Unknown turn")
        if not snapshot.values.get("pending"):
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
