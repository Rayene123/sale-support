"""The Planner: one model call that turns the shopper's message into objectives.

It runs before any research, with the same system prompt and tool list as
the research steps (so Ollama's cached prompt prefix serves both), and
answers through the `plan` tool: one objective per product to find or
question to answer, each with its category words, budget, must-haves,
nice-to-haves and the product it goes with. Code then picks the path: one
objective takes the fast path (today's loop on the whole message), several
take the full path (one research run per objective).
"""

import re
from time import perf_counter

from .agent_model import ModelUnavailable
from .assistant import PLAN_TOOL, TOOLS, _event, amounts_in, clean_plan, language_of, plan_summary
from .conversation import TurnRequest
from .language import normalize_budget_words

PLANNER_NOTE = (
    "(Planner step. Call plan. First count products_to_buy, the separate products the shopper wants to buy. Then split the shopper's latest message into objectives, one per product to find or "
    "question to answer. Each item the shopper wants to buy that the store sells on its own is its own objective, also when it goes with another or comes with it (\"with its\", \"avec son\", \"avec sa\", \"avec ses\" name a second item): a camera with its memory card is two objectives, the second with goes_with. Earlier chat is context only: a follow-up that refers to it (\"add it to my cart\", \"how much "
    "is the second one\") is one objective, and so is a question about the cart. For each objective give need, in two "
    "to five words; kind (find, cart or other); category, the French catalog words for its product type{categories}; budget_tnd, the amount the "
    "shopper gave for it (under, at most, around or just a number), in dinars, also when written in words; must, every requirement the shopper stated for "
    'it, also those already in need, one spec per item, written as the store writes specs ("16 Go", "Core i7", "No Frost"); nice, what the '
    'shopper called optional ("ideally", "if possible"); goes_with, the product it must suit; from_cart, true when it depends on a product in the cart. Leave out empty fields. '
    "When one budget covers several objectives, set total_budget_tnd and give each objective its share in budget_tnd. "
    "Never add requirements the shopper did not state. When the message names nothing to find or do (a greeting, a call for help, words you cannot tie to a product), write question instead of guessing an objective; otherwise write question only when no objective can be searched without "
    "it. The search for each find objective starts from its category and budget right after the plan.)"
)


def shopper_amounts(state) -> set[float]:
    """Amounts in dinars the shopper wrote in this chat, digits or words."""
    texts = [m.get("content", "") for m in state.get("memory", []) if m.get("role") == "user"]
    texts.append(TurnRequest.model_validate(state["request"]).message)
    amounts = set()
    for text in texts:
        words = normalize_budget_words(str(text))
        amounts |= {value / 1000 for value in amounts_in(words)}
        amounts |= {float(n) for n in re.findall(r"\b\d{2,7}\b", words)}
    return amounts


def ground_budgets(plan: dict, amounts: set[float]) -> dict:
    """Keep only budgets the shopper gave.

    A budget is the shopper's when it is an amount they wrote (a model that
    writes 699 for "under 700" is read as 700). Shares of a total the
    shopper gave are kept when every objective has one and they add up to
    it. Any other budget is the
    model's invention and is dropped: the optimizer must never work to it.
    """

    def stated(value):
        near = [a for a in amounts if abs(a - value) <= 0.02 * a]
        return min(near, key=lambda a: abs(a - value)) if near else None

    total = plan.get("total_budget_tnd")
    if total is not None:
        total = stated(total)
        if total is None:
            plan.pop("total_budget_tnd")
        else:
            plan["total_budget_tnd"] = total
    shares = [p.get("max_price_tnd") or 0 for p in plan["parts"]]
    if total is None and len(plan["parts"]) > 1 and all(shares):
        # Shares that add up to an amount the shopper wrote split that total.
        total = stated(sum(shares))
        if total is not None:
            plan["total_budget_tnd"] = total
    # Shares split a total only when they add up to it: shares that leave part of
    # it unused ("1300 + 900" of 2600) are the model's own guess at the split.
    given = [share for share in shares if share]
    shares_fit = total is not None and len(given) == len(shares) and abs(sum(shares) - total) <= total * 0.02
    for part in plan["parts"]:
        budget = part.get("max_price_tnd")
        if budget is None:
            continue
        own = stated(budget)
        if own is not None:
            part["max_price_tnd"] = own
        elif not shares_fit:
            part.pop("max_price_tnd")
    return plan

def lift_specs(plan: dict) -> dict:
    """Measured specs the planner wrote only in an objective's need ("144 Hz
    monitor", "2 TB storage") are must-haves the shopper stated: they join must,
    so the search checks them."""
    from .assistant import checkable_specs, term_met

    for part in plan["parts"]:
        quantities = [s for s in checkable_specs([part["need"]]) if re.fullmatch(r"\d+ [a-z]+", s)]
        # "to" is a terabyte only when written as one ("2 To", "1TB"), not the word in "i5 to cart".
        if not re.search(r"\d\s*(?:To|TB|tb)\b", part["need"]):
            quantities = [s for s in quantities if not s.endswith(" to")]
        missing = [s for s in quantities if not any(term_met(s, m) or term_met(m, s) for m in part["must"])]
        if missing:
            part["must"] = [*part["must"], *missing][:6]
    return plan


def opening_calls(plan: dict, state) -> list[dict]:
    """The first research step, built from the plan in code.

    Each find objective with a category starts with a search for its
    category words (or the store category it names), its budget as the
    price limit with the closest prices first, and its part number, so the
    search checks the part's must specs. That is the step the research
    model would take first; taking it here saves that model call.
    """
    calls = []
    if any(part.get("from_cart") for part in plan.get("parts") or []):
        # An objective that depends on the cart needs the cart read first.
        calls.append({"name": "read_cart", "arguments": {}})
    for number, part in enumerate(plan.get("parts") or [], 1):
        words = re.split(r"[|,;/]", part.get("category") or "")[0].strip()
        if part.get("kind") != "find" or not words:
            continue
        args = {"part": number}
        known = (state.get("categories") or {}).get(words.lower())
        if re.fullmatch(r"c\d+", words.lower()) and known:
            name, args["category"] = "open_category", words.lower()
        else:
            name, args["query"] = "search_products", " ".join(words.split())[:60]
        if part.get("max_price_tnd"):
            args |= {"max_price_tnd": part["max_price_tnd"], "sort": "price_high_to_low"}
        calls.append({"name": name, "arguments": args})
    return calls


# What the shopper wants along with an item, in their own words: "with its ink",
# "avec son encre", "avec ses cartouches", "m3ah chargeur". A possessive after
# "with" names a second thing that belongs with the first, not a feature of it.
_ALONG = re.compile(
    r"\b(?:with (?:its|their|his|her)|avec (?:son|sa|ses|leurs?)|m3a(?:h|ha|hom))\s+([^\d,;.!?]{2,40}?)"
    r"(?=\s*(?:[\d,;.!?]|\b(?:and|et|w|budget|for|pour|under|sous|max|moins|in total|en tout)\b|$))",
    re.I,
)


def _fold(text) -> set[str]:
    import unicodedata

    plain = unicodedata.normalize("NFD", str(text or "")).encode("ascii", "ignore").decode().lower()
    return {w for w in re.findall(r"[a-z]+", plain) if len(w) > 2}


def folded_items(message: str, parts: list[dict]) -> list[str]:
    """Things the shopper wants along with an item that the plan has no objective of their own for.

    One is folded when no objective names it, or when the only objective that
    names it is about the item it goes with (its need joins the two).
    """
    folded = []
    for match in _ALONG.finditer(message or ""):
        item = match.group(1).strip()
        words = _fold(item)
        if not words:
            continue
        own = [p for p in parts if p.get("kind") == "find" and words & _fold(" ".join([p.get("need") or "", p.get("category") or ""]))]
        alone = [p for p in own if not re.search(r"\s(?:with|avec|and|et|w|m3a|plus|\+)\s", " " + (p.get("need") or "") + " ", re.I)]
        if not alone:
            folded.append(item)
    return folded


def _products(value) -> list[str]:
    """The products the planner listed to buy (a bare count is read as that many)."""
    if isinstance(value, list):
        return list(dict.fromkeys(str(v).strip() for v in value if str(v).strip()))
    try:
        return [""] * max(0, int(value))
    except (TypeError, ValueError):
        return []


def _empty(call) -> bool:
    plan = clean_plan(call.get("arguments") or {})
    return not plan["parts"] and not plan.get("question")


def _tagged(events):
    events[-1] = events[-1] | {"agent": "planner"}
    return events


def planner_note(state) -> str:
    """The planner's instruction, with the store categories this chat has seen."""
    categories = list((state.get("categories") or {}).items())[:20]
    listed = (
        ", or one of these store categories: " + "; ".join(f"{key} ({value['name']})" for key, value in categories)
        if categories
        else ""
    )
    return PLANNER_NOTE.format(categories=listed)


def plan_request(assistant, state) -> dict:
    """The plan for this message, as a state update.

    One model call. A model that answers the planner with research calls
    instead (often read_cart for a cart question) is asked once more for
    the plan, with its calls kept: they run as the first research step, so
    that choice costs no model step of its own. Without a plan after that,
    the researcher works from the message alone. Raises ModelUnavailable
    when the model cannot answer.
    """
    started = perf_counter()
    messages = [*assistant._messages(state), {"role": "user", "content": planner_note(state)}]
    model = assistant.model
    result = model.chat(messages, TOOLS)
    calls = [c for c in result.get("tool_calls") or () if c["name"] not in {"plan", "answer"}]
    call = next((c for c in result.get("tool_calls") or () if c["name"] == "plan"), None)
    # Research calls sent with the plan are the first research step.
    first, again = (calls if call is not None else []), False
    if call is None:
        again = True
        # Asked once more. Research calls the model chose instead are kept
        # and run right after the plan; they are not shown as done, or the
        # model would answer as if it had their results.
        first = calls
        names = ", ".join(dict.fromkeys(c["name"] for c in calls))
        later = f" Your {names} call will run right after it." if calls else ""
        messages.append({"role": "user", "content": f"(Planner step, again: call plan now, with an objective for each thing the shopper asked for in the latest message, or with question when it asks for nothing you can find or do. Reading the cart is not an objective of its own, it runs anyway: seeing the cart is one objective, a product to find is another.{later})"})
        result = model.chat(messages, TOOLS)
        call = next((c for c in result.get("tool_calls") or () if c["name"] == "plan"), None)
    if call is not None and not again and _empty(call):
        # A plan with nothing to search and no question: the shopper must be
        # asked what they want. Asked once, for the question or the objectives.
        again = True
        messages += [
            {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "plan", "arguments": call.get("arguments") or {}}}]},
            {"role": "tool", "tool_name": "plan", "content": "This plan has no objective and no question. If the message asks for nothing to find or do, write question: one short question about what the shopper wants. Otherwise list the objectives. Call plan again."},
        ]
        result = model.chat(messages, TOOLS)
        call = next((c for c in result.get("tool_calls") or () if c["name"] == "plan"), call)
    if call is not None and not again:
        # Two products folded into one objective: fewer find objectives than the
        # products the planner counted, or something the shopper wants along
        # with an item ("with its …", "avec son …") with no objective of its
        # own. Asked once, with only the plan tool; a failed answer keeps the plan.
        parts = clean_plan(call.get("arguments") or {})["parts"]
        counted = len(_products((call.get("arguments") or {}).get("products_to_buy")))
        found = sum(1 for p in parts if p.get("kind") == "find")
        along = folded_items(TurnRequest.model_validate(state["request"]).message, parts) if found else []
        note = None
        if along:
            note = (f"the shopper also wants {' and '.join(along)} along with the other product, sold on its own: give "
                    f"{'each' if len(along) > 1 else 'it'} its own find objective with goes_with, next to the other objectives")
        elif found and counted > found:
            note = f"you counted {counted} products to buy but gave {found} objectives to find: give each product to buy its own find objective"
        if note:
            again = True
            try:
                result = model.chat([*messages, {"role": "user", "content": f"(Planner step, again: {note}. Call plan with every objective; no search yet.)"}], [PLAN_TOOL])
            except ModelUnavailable:
                result = {}
            better = next((c for c in result.get("tool_calls") or () if c["name"] == "plan"), None)
            if better is not None and clean_plan(better.get("arguments") or {})["parts"]:
                call = better
    if call is None:
        return {
            "plan": None,
            "planned": True,
            "objectives": [],
            "path": "fast",
            "first_calls": first,
            "events": _tagged(_event(state, "plan_skipped", "the planner did not call plan", started)),
        }
    plan = lift_specs(ground_budgets(clean_plan(call.get("arguments") or {}), shopper_amounts(state)))
    # The message's own words decide the language when they are clear.
    message = TurnRequest.model_validate(state["request"]).message
    if not re.search(r"[؀-ۿ]", message):
        # An objective written in a script the shopper did not use (Arabic letters for a
        # message in Latin letters) is not something the message asked for.
        plan["parts"] = [p for p in plan["parts"] if not re.search(r"[؀-ۿ]", p["need"])]
    plan["language"] = language_of(message) or plan["language"]
    if plan["language"] == "ar" and not re.search(r"[\u0600-\u06ff]", message):
        # Darija in Latin letters reads a French or English reply, not Arabic script.
        plan["language"] = None
    language = plan["language"] or state.get("locale") or "en"
    origin = "planner" if first else "plan"
    # The model's own first calls (often a cart read) come first; each find
    # objective's opening search follows, so a product that depends on the
    # cart is searched once the cart is read.
    model_calls = list(first)
    chosen = {(c["name"], c["arguments"].get("query")) for c in first}
    first = [*first, *(c for c in opening_calls(plan, state) if (c["name"], c["arguments"].get("query")) not in chosen)]
    usage = assistant._usage()
    seconds = perf_counter() - started
    reason = f"{plan_summary(plan)} ({seconds:.1f} s, asked twice)"
    if not again:
        reason = f"{plan_summary(plan)} ({assistant._timing()})"
    event = _tagged(_event(state, "model_planned", reason, started, usage | {"plan": plan}))
    return {
        "plan": plan,
        "planned": True,
        "locale": language,
        "objectives": plan["parts"],
        "path": "full" if len(plan["parts"]) > 1 else "fast",
        "first_calls": first,
        "chosen_calls": model_calls,
        "queue_origin": origin,
        "events": event,
    }
