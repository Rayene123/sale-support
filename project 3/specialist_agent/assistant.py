"""The shopping assistant: a local model drives every step through tools.

Each turn is a LangGraph loop with four roles:

- plan: the team's planner (planner.py) first splits the shopper's message
  into parts (what to find, what must match, the budget, what it goes with)
  with one model call; the loop receives that plan.
- search: the model calls tools (search the catalog, open a category, open a
  product page, read the cart). Search mechanics live in the tools: an empty
  search is retried with simpler words, and a `require` filter reads every
  result page and keeps only matching products, or the closest ones.
- check: each candidate comes back labelled as a match or with what it misses.
- write: the model answers every part; an answer gate sends the reply back
  once when a part is missing, a price was not read, product ids show or the
  language is wrong.

Rules here are guards only: the model can open only pages the site itself
linked to, and the final reply may state only prices that appeared on pages
read. The rule pipeline in conversation.py answers instead only when no local
model runs.
"""

import hashlib
import inspect
import json
import re
import unicodedata
from pathlib import Path
from time import perf_counter, time
from typing import TypedDict
from urllib.parse import parse_qsl, urlencode, urlsplit
from uuid import uuid4

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from .agent_model import ModelUnavailable
from .answer_language import detect_locale
from .cart import CartReadError, parse_cart
from .contracts import PageIntent, Requirements, ResearchContext
from .conversation import TurnRequest, TurnResult
from .language import normalize_budget_words
from .researcher import RETRYABLE
from .trace import graph_trace
from .tunisianet import BASE_URL, SEARCH, listing_id, page_target
from .verifier import verified_case_view

# A runaway guard, not a budget: a normal turn takes 4 to 10 model steps.
MAX_STEPS = 40
# Result pages one `require` search may read before it reports back.
CRAWL_PAGES = 25
# A `require` search stops paging once it has this many matches.
WANT_MATCHES = 8
MAX_RESULTS = 20
MEMORY_TURNS = 4
PER_PART = 3
# Plain text this long, after pages were read, is a reply rather than a plan.
FINAL_TEXT_CHARS = 300


def _build_stamp() -> str:
    """A short hash of this package's code, so every trace names its build."""
    digest = hashlib.sha256()
    for path in sorted(Path(__file__).resolve().parent.glob("*.py")):
        digest.update(path.name.encode())
        digest.update(path.read_bytes().replace(b"\r\n", b"\n"))
    return digest.hexdigest()[:10]


BUILD = _build_stamp()

SYSTEM = """You are The Specialist, the shopping assistant for Tunisianet (tunisianet.com.tn), a Tunisian store for electronics, computers, phones and home appliances. Prices are in Tunisian dinars (DT).

You work by calling tools. Each tool reads a real Tunisianet page in the shopper's browser and returns what is on it.
- plan is the planner's tool and verdict the critic's: call them only when a note asks for them, as the note says. Otherwise never call plan: the plan for this message is already given. When it has several parts, research them together where you can (several calls may go in one step).
- search_products searches the catalog. Product names on Tunisianet are in French, so search with short French catalog words for the product type ("pc portable gamer", "écran gamer", "réfrigérateur", "chargeur"), and correct spelling mistakes. Never put prices, budgets or filler words in the query.
- require (on search_products and open_category) lists specs that must match, such as ["RTX 3050", "32 Go"]. The tool then reads every result page, keeps only products whose title or summary contains every term, and returns the closest products with what they miss when none match. A number is a minimum: "144 Hz" also matches 165 Hz and 180 Hz, and "32 Go" matches 64 Go; those are full matches, not alternatives. Write "exactly 144 Hz" only when the shopper said exactly. Use | between other acceptable alternatives: "USB-C|Type-C". Put specs in require, never in the query. Give part (the plan part number) on every search: without require, that part's must specs are required for you.
- open_category opens a category that an earlier result listed.
- open_product opens one product page and returns its current price, stock and full specifications. Open the two or three best candidates before you recommend; you may call it several times in one step.
- read_cart reads the shopper's Tunisianet cart, including delivery and the total.
- add_to_cart adds products to the shopper's Tunisianet cart, and remove_from_cart takes products out of it. Use them only when the shopper asks you to change the cart, never on your own and never as an offer. Use the ids of products from results, from your last answer or from the cart; "the ones you suggested" means the products of your last answer. The result shows the cart afterwards: say what was added or removed, by name, and the new total. If a product could not be added (for example it is out of stock), say so plainly. You cannot check out or pay: the shopper does that from the Cart tab.
- answer sends your final reply, with your picks for each part.

How to shop well:
- A budget ("under 3000 DT", "à moins de trois mille dinars") is what the shopper is ready to spend. Look for the best value close to it: set max_price_tnd to the budget and sort price_high_to_low. Without a budget, do not sort by price.
- When nothing matches every requirement, say so plainly and first, in a sentence that states the absence ("None of the ... has ..." or "No ... has ..."), before you suggest anything. Never present the closest product as if it were what was asked. The tool lists the closest products best first (fewest missed requirements, then nearest the requested price): recommend from that list, in that order unless a spec you read makes another better, and state each trade-off, for example "RTX 3050 but 16 GB instead of 32 GB" (add that the RAM can be upgraded only if its page says so). Never say a product does not exist after one empty search; the tools already retry simpler words and report what they tried.
- Compare candidates on what matters for that product type, using the titles, summaries and specs you read: for a laptop the processor and its generation, RAM, storage, graphics and screen; for a monitor size, resolution and refresh rate; for a fridge the capacity in litres, No Frost and energy class; for a phone RAM, storage, camera and battery. Explain the trade-off briefly.
- Keep only results that are the product asked for. Accessories, spare parts and bundles are not the product unless the shopper asked for them.
- For something that goes with another product (a charger for a phone, a monitor for a laptop), first find or read that product, then judge the match from the pages. A monitor for a gaming laptop follows its graphics card: Full HD at 144 Hz or more for an RTX 2050 to 4060, QHD (1440p) at 144 Hz or more for an RTX 4070 or above. Do not call two products compatible unless the pages show it (for example the laptop's HDMI or DisplayPort output).
- When a page does not state a spec you need (for example the charging port), say that the Tunisianet page does not list it and what you checked. Never guess the missing spec. Recommend an option that works either way, or tell the shopper exactly what to check.
- Ask the shopper a question (through answer) only when you cannot proceed, for example when they did not say what they want.

Rules:
- Answer every part of your plan. A part with no good product still gets an honest sentence and the closest options.
- Every price, stock status and specification you state must come from a tool result. Prices from search results are listed prices; prices from open_product are current. Never invent products, prices, specs or links.
- Answer in the shopper's language, even though Tunisianet pages are in French.
- Never list a product that does not fit (an iPhone charger for an Android phone). Be brief: at most 90 words, in plain sentences, with no headings, tables or emoji. For each part give your pick, its price and the one or two specs that decide it, then up to two alternatives with their prices. The cards show the full specs. Do not show product ids in the message; pass them in picks."""

_SORTS = {
    "price_high_to_low": "product.price.desc",
    "price_low_to_high": "product.price.asc",
    "desc": "product.price.desc",
    "asc": "product.price.asc",
    "newest": "product.date_add.desc",
    "best_sellers": "product.sales.desc",
}
_REQUIRE = {
    "type": "array",
    "items": {"type": "string"},
    "description": "Specs that must appear in each product's title or summary, e.g. [\"RTX 3050\", \"32 Go\"]; use | between alternatives",
}
_PRICE_RANGE = {
    "max_price_tnd": {"type": "number", "description": "Highest price in DT"},
    "min_price_tnd": {"type": "number", "description": "Lowest price in DT"},
    "sort": {
        "type": "string",
        "enum": ["relevance", "price_high_to_low", "price_low_to_high", "newest", "best_sellers"],
    },
    "page": {"type": "integer", "description": "Result page, from 1"},
    "require": _REQUIRE,
    "part": {"type": "integer", "description": "Which part of your plan this is for (1, 2…); without require, that part's must specs are required"},
}


def _tool(name, description, properties, required=()):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": list(required),
            },
        },
    }


# The planner's tool. It is in the same tool list as the research tools, so
# the planner's model call and the research steps share Ollama's cached
# prompt prefix.
PLAN_TOOL = _tool(
    "plan",
    "Planner only, when a note asks for it: split the shopper's latest message into objectives.",
    {
        "language": {"type": "string", "enum": ["en", "fr", "ar"], "description": "Language of the shopper's latest message"},
        "products_to_buy": {"type": "integer", "description": "First, how many separate products the shopper wants to buy in this message: an item and what comes with it or goes with it, when the store sells it apart, are two"},
        "objectives": {
            "type": "array",
            "description": "One per product or question to answer",
            "items": {
                "type": "object",
                "properties": {
                    "need": {"type": "string", "description": "What to find or do, in a few words"},
                    "kind": {"type": "string", "enum": ["find", "cart", "other"], "description": "find: products to search for; cart: read or change the cart; other: anything else"},
                    "category": {"type": "string", "description": "French catalog words for the product type, or a category id seen earlier"},
                    "budget_tnd": {"type": "number", "description": "Most the shopper will spend on this objective"},
                    "must": {"type": "array", "items": {"type": "string"}, "description": "Hard requirements, one spec each"},
                    "nice": {"type": "array", "items": {"type": "string"}, "description": "Preferences that are not required"},
                    "goes_with": {"type": "string", "description": "The product it must suit, if any"},
                    "from_cart": {"type": "boolean", "description": "True when it depends on a product in the shopper's cart"},
                },
                "required": ["need", "kind"],
            },
        },
        "total_budget_tnd": {"type": "number", "description": "One budget covering several objectives together"},
        "question": {"type": "string", "description": "Only when nothing can be searched without it: one short question"},
    },
    ["objectives"],
)

TOOLS = [
    _tool(
        "search_products",
        "Search the Tunisianet catalog. Returns product ids, titles, listed prices, stock and short specs.",
        {"query": {"type": "string", "description": "Short French catalog words for the product type"}}
        | _PRICE_RANGE,
        ["query"],
    ),
    _tool(
        "open_category",
        "Open a category listed in an earlier result.",
        {"category": {"type": "string", "description": "Category id such as c3"}}
        | _PRICE_RANGE,
        ["category"],
    ),
    _tool(
        "open_product",
        "Open a product page for its current price, stock and full specifications.",
        {"product": {"type": "string", "description": "Product id from a result"}},
        ["product"],
    ),
    _tool("read_cart", "Read the shopper's Tunisianet cart.", {}),
    _tool(
        "add_to_cart",
        "Add products to the shopper's Tunisianet cart. Only when the shopper asks for it.",
        {
            "products": {"type": "array", "items": {"type": "string"}, "description": "Product ids from results, your last answer or the cart"},
            "quantity": {"type": "integer", "description": "How many of each, default 1"},
        },
        ["products"],
    ),
    _tool(
        "remove_from_cart",
        "Remove products from the shopper's Tunisianet cart. Only when the shopper asks for it.",
        {"products": {"type": "array", "items": {"type": "string"}, "description": "Product ids of cart lines"}},
        ["products"],
    ),
    _tool(
        "answer",
        "Send the final reply to the shopper.",
        {
            "message": {
                "type": "string",
                "description": "The reply, at most 90 words in plain sentences: no headings, bullet lists of specs or follow-up offers",
            },
            "picks": {
                "type": "array",
                "description": "For each part of your plan, the products you recommend, best first",
                "items": {
                    "type": "object",
                    "properties": {
                        "part": {"type": "integer", "description": "Part number from your plan, from 1"},
                        "product_ids": {"type": "array", "items": {"type": "string"}},
                        "status": {"type": "string", "enum": ["matches", "closest", "none"]},
                    },
                    "required": ["part"],
                },
            },
            "open_cart": {
                "type": "boolean",
                "description": "True when the shopper wants to see the cart or go to checkout",
            },
        },
        ["message"],
    ),
    PLAN_TOOL,
    _tool(
        "verdict",
        "Critic only, when a note asks for it: whether the draft reply is supported by the evidence.",
        {
            "ok": {"type": "boolean", "description": "True when nothing is wrong"},
            "problems": {
                "type": "array",
                "items": {"type": "object", "properties": {
                    "product": {"type": "string"},
                    "claim": {"type": "string", "description": "The draft's own words"},
                    "kind": {"type": "string", "enum": ["unsupported", "unsuitable"]},
                    "problem": {"type": "string"},
                }},
                "description": "Each claim the evidence does not show, or pick that does not suit the request",
            },
        },
        ["ok"],
    ),
]
ANSWER_TOOL = next(tool for tool in TOOLS if tool["function"]["name"] == "answer")


_REQUIRED = {tool["function"]["name"]: tool["function"]["parameters"]["required"] for tool in TOOLS}


class AgentState(TypedDict, total=False):
    request: dict
    locale: str
    plan: dict | None
    planned: bool
    plan_note: str | None
    context: str
    messages: list[dict]
    memory: list[dict]
    products: dict
    categories: dict
    price_filter: dict | None
    cart: dict | None
    queue: list[dict]
    pending: str | None
    child_case_id: str | None
    job: dict | None
    done_calls: list[str]
    recommended: list[str]
    turn_seen: list[str]
    reads: int
    steps: int
    corrections: int
    repeats: int
    queue_origin: str | None
    prefetch: list[str]
    code_only: bool
    reply_limit: int | None
    nudged: bool
    cut_retry: bool
    amounts: list[int]
    started_at: float
    final: dict | None
    reply: str
    view: str | None
    answer: dict
    events: list[dict]
    tools: list[dict]
    handoff: str | None


# What a turn hands to the next turn of the same chat.
CARRIED = ("memory", "products", "categories", "price_filter", "cart", "amounts", "recommended")


def carried_from(prior: dict) -> dict:
    return {key: prior.get(key) for key in CARRIED if prior.get(key) is not None}


def _event(state, name, reason, started=None, detail=None):
    """One trace entry. `at` is when it ended, in ms since the turn began;
    `detail` carries data for the technical view (tool arguments, tokens)."""
    event = {
        "name": name,
        "reason": reason[:300],
        "duration_ms": round((perf_counter() - started) * 1000)
        if started is not None
        else None,
    }
    if state.get("started_at"):
        event["at"] = round((time() - state["started_at"]) * 1000)
    if detail:
        event["detail"] = detail
    return [*state.get("events", []), event]


def _shown_args(arguments) -> dict:
    """A tool call's arguments as the trace keeps them: short, plan apart."""
    text = json.dumps({k: v for k, v in (arguments or {}).items() if k != "plan"}, ensure_ascii=False, default=str)
    return json.loads(text) if len(text) <= 600 else {"arguments": text[:600] + "…"}


def _dt(millimes: int | None) -> str | None:
    if millimes is None:
        return None
    dinars, rest = divmod(millimes, 1000)
    return f"{dinars:,}".replace(",", " ") + (f",{rest:03d}" if rest else "") + " DT"


def _number(value) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value) if value >= 0 else None
    text = re.sub(r"[^\d.,]", "", str(value)).replace(",", ".")
    try:
        return float(text) if text else None
    except ValueError:
        return None


def _json(payload) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


# Amounts written with a currency, in any of the shopper's formats.
_MONEY = re.compile(
    r"(\d{1,3}(?:[   .,]\d{3})+(?:[.,]\d{1,3})?|\d+(?:[.,]\d{1,3})?)\s*(k\b)?\s*(?:tnd|dt|dinars?|د\.?ت)",
    re.I,
)


def amounts_in(text: str) -> set[int]:
    """Every millime value a written amount could mean."""
    found = set()
    for match in _MONEY.finditer(text):
        raw, kilo = match.group(1), match.group(2)
        raw = re.sub(r"[   ]", "", raw)
        options = set()
        for thousands, decimal in ((",", "."), (".", ","), ("", None)):
            candidate = raw.replace(thousands, "") if thousands else raw
            if decimal:
                candidate = candidate.replace(decimal, ".")
            if candidate.count(".") > 1:
                continue
            try:
                options.add(round(float(candidate) * 1000))
            except ValueError:
                continue
        found |= {value * 1000 if kilo else value for value in options}
    return found


def claims_supported(text: str, allowed: set[int]) -> list[str]:
    """Return the written amounts that no page or shopper message supports."""
    if not allowed:
        allowed = set()
    extended = set(allowed) | {
        abs(a - b) for a in allowed for b in allowed if a != b
    }
    unsupported = []
    for match in _MONEY.finditer(text):
        values = amounts_in(match.group(0))
        if not any(
            abs(value - known) <= max(1000, known * 0.01)
            for value in values
            for known in extended
        ):
            unsupported.append(match.group(0).strip())
    return unsupported


def bundle_totals(state) -> set[int]:
    """Every sum of two or three prices of the products read in this message, in millimes."""
    from itertools import combinations

    products = state.get("products") or {}
    prices = []
    for key in dict.fromkeys(state.get("turn_seen") or []):
        item = products.get(key) or {}
        from .tunisianet import _price as store_price

        price = store_price(str(item.get("price") or item.get("listed_price") or ""))
        if price:
            prices.append(price)
    prices = prices[:40]
    return {sum(group) for size in (2, 3) for group in combinations(prices, size)}

# ---- search mechanics ------------------------------------------------------

_UNITS = {"go": "go", "gb": "go", "to": "to", "tb": "to", "hz": "hz", "ghz": "ghz", "mhz": "mhz",
          "w": "w", "mah": "mah", "l": "l", "mp": "mp", "mpx": "mp", "po": "pouces", "pouces": "pouces",
          "litre": "l", "litres": "l", "liter": "l", "liters": "l", "inch": "pouces", "inches": "pouces",
          "kg": "kg", "cm": "cm", "mm": "mm", "btu": "btu"}


def spec_text(text: str) -> str:
    """Lower-case words without accents, with letters and digits split apart.

    "RTX3050" and "RTX 3050" both become "rtx 3050"; "16Go" and "16 GB" both
    become "16 go", so a spec matches however the store wrote it.
    """
    text = unicodedata.normalize("NFKD", str(text).casefold())
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r"(?<=\d)[.,](?=\d)", "", text)
    text = re.sub(r"(?<=[a-z])(?=\d)|(?<=\d)(?=[a-z])", " ", text)
    tokens = re.findall(r"[a-z0-9]+", text)
    return " ".join(_UNITS.get(t, t) for t in tokens)


def _terms(require) -> list[str]:
    terms = []
    for item in require or ():
        text = " ".join(str(item).split())[:60]
        if text and text not in terms:
            terms.append(text)
    return terms[:6]


_BOUND = re.compile(r"^(?:min(?:imum)?|at least|au moins|plus de|>=|≥)\s*", re.I)
_EXACT = re.compile(r"^(?:exactly|exactement|exact|=)\s*", re.I)
# A number more than this many times the one asked for is another spec in the
# same unit: 512 Go of storage does not meet "32 Go" of RAM.
_SAME_SPEC_RATIO = 4


def _option_met(option: str, haystack: str) -> bool:
    option = option.strip()
    exact = bool(_EXACT.match(option))
    needle = spec_text(_EXACT.sub("", _BOUND.sub("", option)))
    if not needle:
        return False
    quantity = re.fullmatch(r"(\d+) ([a-z]+)", needle)
    if quantity and not exact:
        wanted, unit = int(quantity[1]), quantity[2]
        return any(
            wanted <= int(n) <= wanted * _SAME_SPEC_RATIO
            for n in re.findall(rf"(\d+) {unit}\b", haystack)
        )
    return f" {needle} " in haystack


def _shortfall(term: str, haystack: str) -> float:
    """How far a product falls short of a missed term, from 0 to 1.

    For a number ("32 Go") it is the gap to the nearest smaller value in the
    same unit (16 Go gives 0.5, 8 Go 0.75); any other miss counts as 1.
    """
    best = 1.0
    for option in term.split("|"):
        needle = spec_text(_EXACT.sub("", _BOUND.sub("", option.strip())))
        quantity = re.fullmatch(r"(\d+) ([a-z]+)", needle)
        if not quantity or not int(quantity[1]):
            continue
        wanted, unit = int(quantity[1]), quantity[2]
        below = [int(n) for n in re.findall(rf"(\d+) {unit}\b", haystack) if int(n) < wanted]
        if below:
            best = min(best, 1 - max(below) / wanted)
    return best


def term_met(term: str, text: str) -> bool:
    """True when the product text meets the term or one of its alternatives.

    Words must appear as written ("rtx 3050"). A number with its unit is a
    minimum ("144 Hz" is met by 165 Hz, "32 Go" by 64 Go) unless the term
    says "exactly"; a number many times larger is another spec in the same
    unit (512 Go of storage does not meet "32 Go").
    """
    haystack = f" {spec_text(text)} "
    return any(_option_met(option, haystack) for option in term.split("|"))


def split_specs(query: str) -> tuple[str, list[str]]:
    """Split a search into its product words and the specs written in it.

    The store's search needs every word to match, so a spec in the query
    ("pc portable gamer rtx3050") often empties the results. A spec is a
    number with its unit ("32 go") or a model number with its short prefix
    ("rtx 3050").
    """
    tokens = spec_text(query).split()
    rest, specs, index = [], [], 0
    while index < len(tokens):
        token = tokens[index]
        if not token.isdigit():
            rest.append(token)
            index += 1
            continue
        phrase = [token]
        index += 1
        unit = index < len(tokens) and tokens[index] in _UNITS.values()
        while index < len(tokens) and (tokens[index] in _UNITS.values() or tokens[index].isdigit()):
            phrase.append(tokens[index])
            index += 1
        if not unit and rest and len(rest[-1]) <= 4:
            phrase.insert(0, rest.pop())
        specs.append(" ".join(phrase))
    return " ".join(rest), specs


# A spec a listing can be checked against: a number with its unit ("32 go",
# "144 hz") or a model number with its short prefix ("rtx 3050", "i 7").
_CHECKABLE = re.compile(r"\d+ [a-z]+|[a-z]{1,4}(?: \d+)+")
# Words before a number that make it a price or a bound, not a model number.
_NOT_A_PREFIX = {"max", "min", "to", "up", "sous", "plus", "than", "moins", "env"}
_PRICE_WORDS = re.compile(r"(?i)\b(?:dt|tnd|dinars?|prix|price|budget)\b")


def checkable_specs(must) -> list[str]:
    """The hard requirements of a plan part that a listing can be checked against.

    "RTX 3050" and "32 GB RAM" give "rtx 3050" and "32 go"; words with no
    number ("compatible", "No Frost") and prices give nothing, so a part's
    search is filtered only on specs the titles and summaries can show.
    """
    specs = []
    for item in must or ():
        if _PRICE_WORDS.search(str(item)):
            continue
        for spec in split_specs(str(item))[1]:
            if _CHECKABLE.fullmatch(spec) and spec.split()[0] not in _NOT_A_PREFIX:
                specs.append(spec)
            else:
                # Specs written side by side ("55 inch 4K") come as one phrase:
                # each measured spec in it still counts.
                specs += [s for s in re.findall(r"\b\d+ [a-z]+\b", spec) if s.split()[1] in _UNITS.values()]
    return _terms(specs)


def _decoded(value):
    """A list or object the model sent as JSON text, decoded; anything else as is."""
    if isinstance(value, str) and value.strip()[:1] in {"[", "{"}:
        try:
            # The leading value: text the model wrote after it (a stray
            # closing bracket) does not lose the whole list.
            return json.JSONDecoder().raw_decode(value.strip())[0]
        except ValueError:
            return value
    return value


def _phrases(value, limit=6) -> list[str]:
    """A list of short phrases from a list or a comma-separated string."""
    value = _decoded(value)
    items = value if isinstance(value, list) else str(value or "").split(",")
    return [" ".join(str(item).split())[:60] for item in items if str(item).strip()][:limit]


def clean_plan(arguments) -> dict:
    """A plan as the team keeps it, from what the model wrote.

    Accepts the planner's objectives (need, category, budget_tnd, must,
    nice, goes_with) and the older parts (need, must, max_price_tnd).
    Each part gets an id (o1, o2, …) and its budget as max_price_tnd.
    """
    arguments = arguments if isinstance(arguments, dict) else {}
    language = str(arguments.get("language") or "").lower()[:2]
    if language not in {"en", "fr", "ar"}:
        language = None
    raw = _decoded(arguments.get("objectives"))
    if not isinstance(raw, (list, dict)):
        raw = _decoded(arguments.get("parts"))
    if isinstance(raw, dict):
        raw = [raw]
    parts = []
    for part in raw if isinstance(raw, list) else []:
        if isinstance(part, str):
            part = {"need": part}
        if not isinstance(part, dict) or not str(part.get("need") or "").strip():
            continue
        clean = {
            "id": f"o{len(parts) + 1}",
            "need": " ".join(str(part["need"]).split())[:120],
            "must": _phrases(part.get("must")),
        }
        kind = str(part.get("kind") or "").strip().lower()
        if kind in {"find", "cart", "other"}:
            clean["kind"] = kind
        nice = _phrases(part.get("nice"))
        if nice:
            clean["nice"] = nice
        if str(part.get("category") or "").strip():
            clean["category"] = " ".join(str(part["category"]).split())[:60]
        budget = _number(part.get("budget_tnd", part.get("max_price_tnd")))
        if budget:
            clean["max_price_tnd"] = budget
        if str(part.get("goes_with") or "").strip():
            clean["goes_with"] = " ".join(str(part["goes_with"]).split())[:120]
        if part.get("from_cart") in (True, "true", "True"):
            clean["from_cart"] = True
        parts.append(clean)
    plan = {"language": language, "parts": parts[:5]}
    total = _number(arguments.get("total_budget_tnd"))
    if total:
        plan["total_budget_tnd"] = total
    question = " ".join(str(arguments.get("question") or "").split())[:300]
    if question and not parts:
        # A question stands only when there is nothing to search.
        plan["question"] = question
    return plan


# The plan's own structure, which the shopper never sees: "Part 1:", "pour la partie 2,",
# "(part 2)", and the agents' names. Product words are never matched.
_LEADING_LABEL = re.compile(
    r"(?im)(^|(?<=[.!?])[ \t]+)(?:for[ \t]+|in[ \t]+|pour[ \t]+(?:la[ \t]+|le[ \t]+)?|dans[ \t]+la[ \t]+)?(?:part|partie)[ \t]*\d+[ \t]*(?:\([^)\n]*\))?[ \t]*[:,.\u2013\u2014-][ \t]*"
)
_BRACKET_LABEL = re.compile(r"(?i)[ \t]*\((?:part|partie)[ \t]*\d+\)")
_INTERNAL_LABEL = re.compile(
    r"(?i)\b(?:part|partie|objective|objectif)[ \t]*#?\d+\b|\b(?:the[ \t]+)?(?:researcher|optimi[sz]er|planner|optimiseur|planificateur)s?\b"
)


def without_labels(message: str) -> str:
    """The reply without the plan's part labels leading a sentence ("For Part 1: The …" → "The …")."""
    def lead(match):
        return match.group(1)

    text = _BRACKET_LABEL.sub("", message)
    text = _LEADING_LABEL.sub(lead, text)
    # A sentence that lost its label starts with a capital again.
    return re.sub(r"(^|[.!?][ \t]+|\n)([a-zà-ÿ])", lambda m: m.group(1) + m.group(2).upper(), text)


# How many titles may share a model name for the reply's other words to pick one.
VARIANTS = 6


def _longest_run(words: list[str], reply: list[str]) -> list[str]:
    """The longest run of a title's words that the reply says in the same order."""
    best = []
    for i in range(len(words)):
        for j in range(len(reply)):
            k = 0
            while i + k < len(words) and j + k < len(reply) and words[i + k] == reply[j + k]:
                k += 1
            if k > len(best):
                best = words[i:i + k]
    return best


def part_line(number: int, part: dict) -> str:
    line = f"Part {number}: {part['need']}"
    if part.get("must"):
        line += " (must: " + ", ".join(part["must"]) + ")"
    if part.get("nice"):
        line += " (nice: " + ", ".join(part["nice"]) + ")"
    if part.get("max_price_tnd"):
        line += f" (budget {part['max_price_tnd']:g} DT)"
    if part.get("goes_with"):
        line += f" (goes with {part['goes_with']})"
    return line


def plan_summary(plan: dict) -> str:
    lines = [part_line(number, part) for number, part in enumerate(plan.get("parts") or [], 1)]
    if plan.get("total_budget_tnd"):
        lines.append(f"total budget {plan['total_budget_tnd']:g} DT")
    return "; ".join(lines) or "no product to find"


def plan_note(plan: dict, language: str) -> str:
    """What the research steps are told about the plan."""
    name = _LANGUAGE_NAMES.get(language, "English")
    return (
        f"Plan saved. {plan_summary(plan)}. Research every part with the tools (several calls may go in one step), "
        f"then answer every part in one reply of at most 90 words in {name}."
    )


def _query_key(query: str) -> str:
    return " ".join(str(query).casefold().split())


def search_variants(query: str) -> list[str]:
    """Simpler searches to try, in order, after a search found nothing."""
    words = " ".join(query.split())
    variants = []
    spaced = re.sub(r"(?<=[A-Za-z]{2})(?=\d{3})", " ", words)
    if spaced != words:
        variants.append(spaced)
    rest, _ = split_specs(words)
    rest_words = rest.split()
    while rest_words:
        variants.append(" ".join(rest_words))
        rest_words = rest_words[:-1]
    seen, ordered = {_query_key(words)}, []
    for variant in variants:
        key = _query_key(variant)
        if key and key not in seen:
            seen.add(key)
            ordered.append(variant)
    return ordered


_EN = {
    "the", "and", "with", "for", "is", "it", "you", "your", "of", "to", "this", "that", "are", "which",
    "has", "but", "i", "me", "my", "want", "need", "find", "show", "what", "under", "now", "please",
    "looking", "can", "goes",
}
_FR = {
    "le", "la", "les", "et", "avec", "pour", "est", "vous", "votre", "des", "une", "du", "qui", "sont",
    "mais", "ce", "cette", "je", "un", "moi", "mon", "ma", "mes", "veux", "cherche", "voudrais", "moins",
    "trouve", "quel", "quelle",
}


_LANGUAGE_NAMES = {"en": "English", "fr": "French", "ar": "Arabic"}


def language_of(text: str) -> str | None:
    """English or French when the text clearly is one; None when unsure."""
    if re.search(r"[؀-ۿ]", text):
        return "ar"
    words = re.findall(r"[a-zà-ÿ']+", text.casefold())
    english = sum(w in _EN for w in words)
    french = sum(w in _FR for w in words)
    if english >= 2 and english > 2 * french:
        return "en"
    if french >= 2 and french > 2 * english:
        return "fr"
    return None


# Wording that presents a guess as a fact: "based on similar models",
# "typically", "likely uses", "can usually be upgraded".
_GUESS = re.compile(
    r"(?i)\b(?:based on\b[^.\n]{0,80}?\b(?:similar|typical|common|usual|other)\b[^.\n]{0,40}|"
    r"(?:likely|probably|typically|usually|generally|presumably) (?:uses?|has|have|is|comes?|supports?|"
    r"be upgraded|upgradable|(?:doesn't|does not|don't|do not|isn't|is not) (?:use|have|support|come))\b|"
    r"appears to (?:use|have|be)\b|can (?:typically|usually|generally) be upgraded|"
    r"probablement (?:équipée?|dotée?)|généralement (?:équipée?|dotée?))"
)
# A reply reporting a cart change ("I've removed the headphones from your cart").
_CLAIMED_CHANGE = re.compile(
    r"(?i)\b(?:i(?:'ve| have)? (?:added|removed)|(?:has|have) been (?:added|removed)|j'ai (?:ajouté|retiré|supprimé|enlevé)|"
    r"(?:a|ont) été (?:ajoutée?s?|retirée?s?|supprimée?s?))\b[^.!?\n]{0,80}"
)
# A sentence saying nothing fits ("No laptop has...", "aucun écran").
_ABSENT = re.compile(r"(?i)\b(?:no|none|nothing|not|aucune?|rien|pas)\b|n't\b")
# A reply that announces research it has not done ("I'll search that
# separately now", "let me check", "je vais chercher").
_PROMISE = re.compile(
    r"(?i)\b(?:i(?:'ll| will| am going to|'m going to| would need to|'d need to| (?:still )?(?:need|have) to)|let me|je vais|je dois)"
    r"\s+(?:now\s+|also\s+|then\s+|still\s+)?"
    r"(?:search|look|check|find|open|read|add|remove|put|chercher|rechercher|vérifier|regarder|ouvrir|ajouter|retirer|enlever)\b[^.!?\n]{0,60}"
)
# A sentence offering to add to, change, or check out the cart.
_CART_OFFER = re.compile(
    r"(?i)\b(?:add\b[^.!?]{0,60}\bto (?:your |the )?cart|proceed (?:to|with) (?:the )?checkout|"
    r"ajouter\b[^.!?]{0,60}\b(?:au|à votre|dans votre) panier|passer (?:la )?commande)\b"
)
# A sentence that asks or offers rather than reports ("Would you like me to...").
_OFFERING = re.compile(
    r"(?i)\?\s*$|\b(?:would you like|do you want|want me to|shall i|should i|i can also|let me know if|"
    r"souhaitez|voulez|je peux|dites-moi si)\b"
)


def _without_cart_offers(message: str) -> str:
    """Drop sentences that offer a cart action the shopper did not ask for.

    The assistant changes the cart only on request, so an offer to add or to
    check out is removed; a sentence that reports what was or was not added
    stays.
    """
    parts = re.split(r"(?<=[.!?])(\s+)", message)
    kept = "".join(part for part in parts if not (_CART_OFFER.search(part) and _OFFERING.search(part))).strip()
    return kept or message


# A reply line that rules a product out ("for iPhones only, not compatible").
_UNFIT = re.compile(
    r"(?i)\b(?:not compatible|incompatible|won't fit|will not fit|does not fit|doesn't fit|"
    r"won't work|will not work|does not work|doesn't work|ne fonctionne(?:ra)? pas|"
    r"pas compatible|non compatible|ne convient pas|only for iphones?|iphones? only|pour iphone uniquement)\b"
)

# Requests for something that goes with a product the shopper already has.
_ACCESSORY = re.compile(
    r"(?i)\b(?:compatible|charger|chargeur|cable|câble|case|coque|cover|housse|"
    r"accessor(?:y|ies)|accessoires?|ecouteurs?|écouteurs?|protection|protège|for (?:my|the) phone|pour mon)\b"
)


class DirectedResearcher:
    """Read exactly the page the assistant chose; delegate other cases."""

    def __init__(self, policy):
        self.policy = policy

    def __getattr__(self, name):
        return getattr(self.policy, name)

    def read(self, request, observation):
        return self.policy.read(request, observation)

    def choose(self, context: ResearchContext) -> PageIntent | None:
        if not context.requirements.directed:
            return self.policy.choose(context)
        attempts = [a for a in context.attempts if a.outcome != "superseded"]
        url = context.start_url
        if not url:
            return None
        product = listing_id(url)
        if not attempts:
            return PageIntent(
                operation="inspect" if product else "browse",
                url=url,
                listing_id=product,
                reason="assistant_open_product" if product else "assistant_read_listing",
            )
        last = attempts[-1]
        if last.outcome in RETRYABLE and len(attempts) == 1:
            return PageIntent(
                operation=last.request.operation,
                url=url,
                listing_id=product,
                reason=f"retry_{last.outcome}",
            )
        return None


def _listing_values(offer, source):
    values = {}
    for item in offer.evidence:
        if item.source != source:
            continue
        if source == "detail" and item.observation_id != offer.detail_observation_id:
            continue
        values.setdefault(item.field, []).append(item)
    return values


class Assistant:
    """Run each shopper message as a model-driven LangGraph tool loop."""

    def __init__(self, coordinator, saver, model, fallback=None):
        self.coordinator = coordinator
        self.model = model
        self.fallback = fallback
        self.language = getattr(fallback, "language", None)
        graph = StateGraph(AgentState)
        graph.add_node("think", self.think)
        graph.add_node("act", self.act)
        graph.add_node("collect", self.collect)
        graph.add_node("finish", self.finish)
        graph.add_edge(START, "think")
        graph.add_conditional_edges(
            "think",
            lambda s: "finish"
            if s.get("final") or s.get("handoff")
            else ("act" if s.get("queue") else "think"),
            ["act", "finish", "think"],
        )
        graph.add_conditional_edges("act", self._after_tool, ["collect", "act", "think"])
        graph.add_conditional_edges("collect", self._after_tool, ["collect", "act", "think"])
        graph.add_edge("finish", END)
        # The uncompiled loop, so the team graph can run it as its researcher.
        self.builder = graph
        self.graph = graph.compile(checkpointer=saver)

    @staticmethod
    def _after_tool(state):
        if state.get("pending"):
            return "collect"
        return "act" if state.get("queue") else "think"

    @staticmethod
    def config(turn_id):
        return {"configurable": {"thread_id": "agent-" + turn_id}, "recursion_limit": 2000}

    def owns(self, turn_id) -> bool:
        return bool(self.graph.get_state(self.config(turn_id)).values)

    # ---- context ---------------------------------------------------------

    def _carry(self, request: TurnRequest) -> dict:
        """Load what earlier turns of this chat learned."""
        if not request.prior_turn_id or not self.owns(request.prior_turn_id):
            return {}
        return carried_from(self.graph.get_state(self.config(request.prior_turn_id)).values)

    def _context_note(self, state) -> str:
        lines = []
        memory = state.get("memory", [])[-2 * MEMORY_TURNS:]
        if memory:
            lines.append(
                "Earlier in this chat (context only: plan and answer the shopper's latest message, "
                "and drop earlier requirements it replaces):"
            )
            for message in memory:
                who = "Shopper" if message.get("role") == "user" else "You"
                text = " ".join(str(message.get("content", "")).split())
                limit = 300 if who == "Shopper" else 400
                lines.append(f"- {who}: {text[:limit]}" + ("…" if len(text) > limit else ""))
        products = state.get("products", {})
        if products:
            lines.append("Products seen earlier in this chat (id: title, price):")
            for key, item in list(products.items())[-12:]:
                price = item.get("price") or item.get("listed_price") or "price not read"
                lines.append(f"- {key}: {item['title']} ({price})")
        recommended = [key for key in state.get("recommended", []) if key in products]
        if recommended:
            lines.append(
                "Your last answer recommended (id: title): "
                + "; ".join(f"{key}: {products[key]['title']}" for key in recommended)
            )
        cart = state.get("cart")
        if cart:
            rows = "; ".join(
                f"{line['quantity']} x {line['name']} (id {line['id']})" for line in cart["items"]
            )
            lines.append(f"Cart when last read: {rows}. Total {cart.get('total') or 'not shown'}.")
        request = TurnRequest.model_validate(state["request"])
        if request.start_url:
            product = listing_id(request.start_url)
            lines.append(
                f"The shopper is looking at product id {product} in the current tab."
                if product
                else "The shopper is looking at the category c0 in the current tab."
            )
        return "\n".join(lines)

    def _context(self, state) -> str:
        """What this message needs to know besides the rules: earlier chat,
        products seen, the cart, and the language to answer in."""
        notes = [self._context_note(state)]
        language = language_of(TurnRequest.model_validate(state["request"]).message)
        if language:
            name = _LANGUAGE_NAMES[language]
            notes.append(f"The shopper's latest message is in {name}: write your answer in {name}.")
        return "\n".join(n for n in notes if n)

    def _messages(self, state) -> list[dict]:
        # The system prompt and the tool list are the same on every call, so
        # Ollama reuses their cached prefix across messages, from the first
        # step. What changes per message travels in the context message right
        # after it, fixed when the turn starts so later steps of the turn
        # reuse that part of the cache too.
        context = state.get("context")
        if context is None:
            context = self._context(state)
        messages = [{"role": "system", "content": SYSTEM}]
        if context:
            messages.append({"role": "user", "content": "(Context for this message)\n" + context})
        return self._fit([*messages, *state["messages"]])

    def _fit(self, messages):
        """Shorten the oldest tool results when the context window would overflow.

        Ollama silently drops the start of a prompt that is too long, which
        would remove the instructions, so old results shrink first.
        """
        window = getattr(self.model, "context", 8192)
        budget = int(window * 3.2 * 0.75)  # about 3.2 characters per token
        size = sum(len(str(m.get("content", ""))) for m in messages)
        if size <= budget:
            return messages
        fitted = list(messages)
        tools = [i for i, m in enumerate(fitted) if m.get("role") == "tool"][:-2]
        for index in tools:
            content = str(fitted[index].get("content", ""))
            if len(content) > 700:
                fitted[index] = fitted[index] | {"content": content[:700] + "…(older result shortened)"}
                size -= len(content) - 700
            if size <= budget:
                break
        return fitted

    # ---- nodes -----------------------------------------------------------

    def think(self, state):
        started = perf_counter()
        queued = state.get("queue") or []
        if queued:
            # Calls the model already chose before this loop ran (at the
            # planner step) run first, without another model call.
            names = ", ".join(call["name"] for call in queued)
            return {"events": _event(
                state, "model_chose", f"{names} ({'searched from the plan' if state.get('queue_origin') == 'plan' else 'chosen at the planner step'})", started,
                {"calls": [{"name": c["name"], "arguments": _shown_args(c["arguments"])} for c in queued]},
            )}
        if state.get("code_only"):
            # A search run from the plan: the calls ran; there is no model step.
            return {
                "final": {"message": "", "picks": [], "product_ids": [], "source": "code"},
                "events": _event(state, "research_done", f"{len(state.get('turn_seen') or [])} products found", started),
            }
        steps = state.get("steps", 0) + 1
        # A model that asks again for a result it already has is looping:
        # after the second repeat it may only answer.
        looping = state.get("repeats", 0) >= 2
        runaway = steps >= MAX_STEPS or looping
        messages = self._messages(state)
        if runaway:
            messages.append(
                {
                    "role": "user",
                    "content": "(Assistant note: you repeated a call whose result you already have. Answer the shopper now with what you read, covering every part.)"
                    if looping
                    else "(Assistant note: this message has taken many steps. Answer the shopper now with what you read.)",
                }
            )
        try:
            # The same tool list every step keeps Ollama's cached prompt prefix valid.
            tools = [ANSWER_TOOL] if runaway else TOOLS
            limit = state.get("reply_limit")
            if limit and "limit" in inspect.signature(self.model.chat).parameters:
                result = self.model.chat(messages, tools, limit=limit)
            else:
                result = self.model.chat(messages, tools)
        except ModelUnavailable as error:
            if not state.get("tools"):
                return {"handoff": str(error), "events": _event(state, "model_unavailable", str(error), started)}
            return {
                "final": {"message": self._summary(state, str(error)), "product_ids": self._read_ids(state), "source": "summary"},
                "events": _event(state, "model_unavailable", str(error), started),
            }
        update = {"steps": steps}
        if result.get("stopped") == "length":
            # The reply ran out of room: it is never sent half written.
            if not state.get("cut_retry"):
                return update | {
                    "messages": [
                        *state["messages"],
                        {"role": "user", "content": "(Assistant note: your last reply was cut off before it finished. Write it again, shorter, and cover every part.)"},
                    ],
                    "cut_retry": True,
                    "queue": [],
                    "events": _event(state, "model_cut_off", "asked for a shorter reply", started),
                }
            return update | {
                "final": {"message": self._summary(state, None), "product_ids": self._read_ids(state), "source": "summary after a cut-off reply"},
                "events": _event(state, "model_cut_off", "sent a summary instead", started),
            }
        plan_args, calls, shown = self._split_plan(result["tool_calls"])
        replan = plan_args is not None and bool(state.get("plan"))
        if replan:
            # The message's first plan stands: a later one, often written again
            # with fewer parts, would hide a part from the answer check.
            plan_args, replan = None, plan_args
        if plan_args is not None:
            update |= self._plan_update(state, plan_args, started)
            state = state | update
        if (plan_args is not None or replan) and not calls:
            # A plan with no research call beside it (a plan tool, or a search
            # sent with only its plan): answer it and ask for the calls.
            note = state["plan_note"] if plan_args is not None else "Your plan is already saved."
            note += " Now call the research tools with their own arguments, such as a query for search_products, for every part."
            return update | {
                "queue": [],
                "plan_note": None,
                "messages": [
                    *state["messages"],
                    {"role": "assistant", "content": result["content"], "tool_calls": [{"function": {"name": "plan", "arguments": plan_args or replan}}]},
                    {"role": "tool", "tool_name": "plan", "content": note},
                ],
                "events": _event(state, "plan_only_step", f"no research call came with the plan ({self._timing()})", started),
            }
        answer = next((call for call in calls if call["name"] == "answer"), None)
        if answer is None and not calls:
            # Plain text instead of a tool call is often a plan ("I'll now
            # search..."). Ask once whether it is the answer or a next step.
            if not runaway and not state.get("nudged") and result["content"] and not self._looks_final(state, result["content"]):
                return update | {
                    "messages": [
                        *state["messages"],
                        {"role": "assistant", "content": result["content"]},
                        {
                            "role": "user",
                            "content": "(Assistant note: you wrote text without calling a tool. If more pages are needed, call the tool now. If this is your final reply to the shopper, send it with answer.)",
                        },
                    ],
                    "nudged": True,
                    "queue": [],
                    "events": _event(state, "model_nudged", result["content"][:120], started),
                }
            text = result["content"] or self._summary(state, "the model returned an empty reply")
            answer = {"name": "answer", "arguments": {"message": text}}
        if answer is not None:
            return update | self._gate(state, answer, result, steps, started)
        names = ", ".join(call["name"] for call in calls)
        messages = [
            *state["messages"],
            {
                "role": "assistant",
                "content": result["content"],
                "tool_calls": [{"function": {"name": c["name"], "arguments": c["arguments"]}} for c in shown],
            },
        ]
        return update | {
            "queue": calls,
            "messages": messages,
            "events": _event(
                state, "model_chose", f"{names} ({self._timing()})", started,
                self._usage() | {"calls": [{"name": c["name"], "arguments": _shown_args(c["arguments"])} for c in calls]},
            ),
        }

    @staticmethod
    def _split_plan(tool_calls):
        """Take the plan off the calls that carry it.

        Returns the plan arguments (or None), the calls to run without it, and
        the calls as the conversation keeps them: the plan stays on the first
        research call, so the model sees where it wrote it.
        """
        plan, calls = None, []
        for call in tool_calls:
            args = dict(call.get("arguments") or {})
            if call["name"] == "plan":
                plan = plan if plan is not None else args
                continue
            folded = args.pop("plan", None)
            if isinstance(folded, str):
                try:
                    folded = json.loads(folded)
                except ValueError:
                    folded = None
            if isinstance(folded, list):
                folded = {"parts": folded}
            if isinstance(folded, dict) and plan is None:
                plan = folded
            if folded is not None and any(not args.get(key) for key in _REQUIRED.get(call["name"], ())):
                # Sent only to carry the plan: there is nothing to run.
                continue
            calls.append({"name": call["name"], "arguments": args})
        shown = [dict(c) for c in calls if c["name"] != "answer"]
        if plan is not None and shown:
            shown[0]["arguments"] = {**shown[0]["arguments"], "plan": plan}
        return plan, calls, shown

    @staticmethod
    def _looks_final(state, text) -> bool:
        """Plain text that is already the reply, not a plan ("I'll now search...").

        After the tools have read pages, a text that names a price or runs
        past a few lines is the answer itself; it goes through the same gate.
        """
        if not state.get("tools"):
            return False
        return bool(_MONEY.search(text)) or len(text) > FINAL_TEXT_CHARS

    def _usage(self) -> dict:
        """Tokens and seconds of the last model step, when Ollama reported them."""
        usage = getattr(self.model, "last_usage", None) or {}
        if not usage.get("reply_tokens") and not usage.get("prompt_tokens"):
            return {"seconds": round(self.model.last_seconds or 0, 2)} if getattr(self.model, "last_seconds", None) else {}
        return {"tokens": {k: usage[k] for k in ("prompt_tokens", "reply_tokens", "prompt_s", "reply_s") if k in usage}} | (
            {"model": usage["model"]} if usage.get("model") else {}
        )

    def _timing(self) -> str:
        """Seconds for the last model step, split into prompt reading and writing."""
        text = f"{self.model.last_seconds or 0:.1f} s"
        usage = getattr(self.model, "last_usage", None) or {}
        if usage.get("model"):
            text += f" on {usage['model']}"
        if usage.get("reply_tokens"):
            text += (
                f": prompt {usage['prompt_tokens']} tok in {usage['prompt_s']:.1f} s, "
                f"reply {usage['reply_tokens']} tok in {usage['reply_s']:.1f} s"
            )
        return text

    def _plan_update(self, state, arguments, started):
        """Store a plan the model wrote; its summary goes back with the next tool result."""
        plan = clean_plan(arguments)
        summary = plan_summary(plan)
        language = plan["language"] or state.get("locale") or "en"
        return {
            "plan": plan,
            "planned": True,
            "locale": language,
            "plan_note": plan_note(plan, language),
            "events": _event(state, "model_planned", f"{summary} ({self._timing()})", started, self._usage() | {"plan": plan}),
        }

    @staticmethod
    def _clean_plan(arguments) -> dict:
        return clean_plan(arguments)

    # ---- the answer gate -------------------------------------------------

    def _gate(self, state, answer, result, steps, started):
        """Check a reply once before it is sent: parts, prices, ids, language."""
        args = answer["arguments"]
        message = str(args.get("message") or result["content"] or "").strip()
        picks = self._picks(args)
        problems = []
        unsupported = self._unsupported(message, state)
        if unsupported:
            problems.append(
                "these amounts do not appear on any page you read or in the shopper's messages: "
                + ", ".join(unsupported[:5])
                + ". Use only prices from the tool results"
            )
        missing = self._missing_parts(state, message, picks)
        if missing:
            problems.append(
                "your plan had parts your reply does not answer: "
                + "; ".join(missing)
                + ". Answer each one, even if only to say nothing matched and give the closest options"
            )
        # Product ids in the text are removed below, in code: a rewrite would
        # cost a whole model step for something a regex does. So are part
        # labels leading a sentence; one left inside a sentence is sent back.
        message = without_labels(message)
        shown = self._shown_ids(state, message)
        label = _INTERNAL_LABEL.search(message)
        if label:
            problems.append(
                f'your reply says "{label.group(0)}": the shopper never saw the plan or the agents. Name each product '
                "or what it is for in plain words, with no part numbers"
            )
        guess = _GUESS.search(message)
        if guess:
            problems.append(
                f'"{guess.group(0)}" states something from outside the pages you read. State only what '
                "the pages say; when a page does not list a spec, say that it does not list it"
            )
        claimed = _CLAIMED_CHANGE.search(message)
        if claimed and not any(t.get("name") in {"add_to_cart", "remove_from_cart"} for t in [*state.get("tools", []), *state.get("tools_all", [])]):
            # Only a cart tool changes the cart: a reply must not report a change that never ran.
            problems.append(
                f'your reply says "{claimed.group(0)}" but no add_to_cart or remove_from_cart ran in this message. '
                "If the shopper asked for that change, call the tool now; otherwise do not say it happened"
            )
        promise = _PROMISE.search(message)
        if promise:
            # A reply that still means to search is a step, not an answer.
            problems.append(
                f'your reply says "{promise.group(0)}" but the answer ends your turn. Call the tools for '
                "what is left now, then answer every part in one reply"
            )
        expected = (state.get("plan") or {}).get("language") or language_of(
            TurnRequest.model_validate(state["request"]).message
        )
        written = language_of(message)
        if expected in {"en", "fr"} and written and expected != written:
            name = {"en": "English", "fr": "French", "ar": "Arabic"}.get(expected, expected)
            problems.append(f"the shopper wrote in {name}; write the whole reply in {name}")
        if problems and state.get("corrections", 0) < 1:
            note = "(Assistant check before sending: " + "; ".join(problems) + ". Send the corrected reply with answer.)"
            return {
                "messages": [
                    *state["messages"],
                    {"role": "assistant", "content": message},
                    {"role": "user", "content": note},
                ],
                "corrections": state.get("corrections", 0) + 1,
                "queue": [],
                "events": _event(state, "answer_check_failed", "; ".join(problems), started),
                "steps": steps - 1,
            }
        source = "model"
        if unsupported:
            message = self._summary(state, None)
            source = "summary after failed price check"
        elif shown:
            message = self._strip_ids(message, shown)
        # The assistant cannot change the cart, so an offer to is removed.
        message = _without_cart_offers(message)
        return {
            "final": {
                "message": message,
                "picks": picks,
                "product_ids": [i for pick in picks for i in pick["product_ids"]],
                "open_cart": bool(args.get("open_cart")),
                "source": source,
            },
            "events": _event(
                state, "model_answered", f"{sum(len(p['product_ids']) for p in picks)} products, {self._timing()}", started,
                self._usage() | {"picks": picks},
            ),
        }

    @staticmethod
    def _picks(args) -> list[dict]:
        picks = []
        raw = args.get("picks")
        for pick in raw if isinstance(raw, list) else []:
            if not isinstance(pick, dict):
                continue
            ids = [re.sub(r"\D", "", str(i)) for i in (pick.get("product_ids") or [])]
            part = pick.get("part")
            picks.append({
                "part": int(part) if isinstance(part, (int, float)) else len(picks) + 1,
                "product_ids": [i for i in ids if i],
                "status": str(pick.get("status") or ""),
            })
        loose = [re.sub(r"\D", "", str(i)) for i in (args.get("product_ids") or [])]
        loose = [i for i in loose if i]
        if loose:
            picks.append({"part": 0, "product_ids": loose, "status": ""})
        return picks

    @staticmethod
    def _missing_parts(state, message, picks) -> list[str]:
        parts = (state.get("plan") or {}).get("parts") or []
        if len(parts) < 2:
            return []
        # Picks cover a part only when the reply names one of them: the shopper
        # reads the reply, and a product it does not name gets no card.
        named = set(Assistant._mentioned_ids(state, message, limit=12))
        covered = {pick["part"] for pick in picks if named & set(pick["product_ids"])}
        # A part is answered in a sentence that names a product or says none
        # fits; "for a monitor, I need to search" only mentions it.
        sentences = []
        for chunk in re.split(r"(?<=[.!?])\s+|\n", message):
            if not chunk.strip():
                continue
            # A lead-in ("For the monitor:") belongs with the line after it.
            if sentences and sentences[-1].rstrip().endswith(":"):
                sentences[-1] += " " + chunk
            else:
                sentences.append(chunk)
        text = " ".join(
            f" {spec_text(s)} "
            for s in sentences
            if _ABSENT.search(s) or Assistant._mentioned_ids(state, s)
        )
        needs = [set(spec_text(part["need"]).split()) for part in parts]
        missing = []
        for number, part in enumerate(parts, 1):
            if number in covered:
                continue
            # Words several parts share ("gaming laptop" in "monitor for a
            # gaming laptop") cannot show which part the reply answered.
            others = set().union(*(n for i, n in enumerate(needs, 1) if i != number))
            words = [w for w in needs[number - 1] - others if len(w) > 3]
            words = words or [w for w in needs[number - 1] if len(w) > 3]
            if words and any(f" {w} " in text or f" {w}s " in text for w in words):
                continue
            missing.append(f"part {number} ({part['need']})")
        return missing

    @staticmethod
    def _shown_ids(state, message) -> list[str]:
        ids = set(state.get("products", {}))
        shown = re.findall(r"(?i)\b(?:id|réf|ref|référence|reference|product|produit)\s*[:#°]?\s*(\d{3,})", message)
        shown += [token for token in re.findall(r"\b\d{3,7}\b", message) if token in ids]
        # "(2602, 169 DT)": an id opening a bracket before its price reads like
        # a price with a decimal comma, but a known id there is an id.
        leading = [token for token in re.findall(r"[(\[]\s*(\d{3,7})\s*,\s", message) if token in ids]
        prices = {m.group(0) for m in _MONEY.finditer(message)}
        return [*dict.fromkeys(leading), *(i for i in dict.fromkeys(shown) if i not in leading and not any(i in p for p in prices))]

    @staticmethod
    def _strip_ids(message, ids) -> str:
        for ident in ids:
            message = re.sub(rf"([(\[])\s*{ident}\s*,\s*", r"\1", message)
            message = re.sub(rf"\s*[(\[]\s*(?:(?:product|produit)\s+)?(?:id|réf|ref|référence|reference)?\s*[:#°]?\s*{ident}\s*[)\]]", "", message, flags=re.I)
            message = re.sub(rf"(?i)\b(?:id|réf|ref|référence|reference)\s*[:#°]?\s*{ident}\b[,;]?\s*", "", message)
            # "product 1701 (Samsung 970 EVO Plus)" reads "Samsung 970 EVO Plus".
            message = re.sub(rf"(?i)\b(?:the\s+|le\s+)?(?:product|produit|item|article)\s+{ident}\s*\(([^()]+)\)", r"\1", message)
            message = re.sub(rf"(?i)\b(?:product|produit|item|article)\s+{ident}\b\s*", "", message)
        return message

    def _unsupported(self, message, state) -> list[str]:
        """Amounts in a reply that no page or message shows.

        A total is supported only when it is the sum (within 1 DT of rounding)
        of two or three prices of products read in this message: a bundle's
        price is arithmetic on read prices, not a new price. Any other amount
        must appear on a page read or in the shopper's messages.
        """
        unsupported = claims_supported(message, self._allowed_amounts(state))
        if not unsupported:
            return []
        sums = bundle_totals(state)
        return [text for text in unsupported if not any(abs(a - s) <= 1000 for a in amounts_in(text) for s in sums)]
    # ---- tools -----------------------------------------------------------

    def _tool_result(self, state, name, payload, extra=None):
        # The plan's summary rides on the first result after the plan was written.
        note = state.get("plan_note")
        content = _json({"plan": note, **payload} if note and isinstance(payload, dict) else payload)
        return {
            "messages": [*state["messages"], {"role": "tool", "tool_name": name, "content": content}],
            "tools": [*state.get("tools", []), {"name": name, "result": payload}][-30:],
        } | ({"plan_note": None} if note else {}) | (extra or {})

    def act(self, state):
        started = perf_counter()
        call, *queue = state["queue"]
        name, args = call["name"], call.get("arguments") or {}
        base = {"queue": queue}
        if name == "answer":
            return base
        signature = name + _json(args)
        if name in {"search_products", "open_category", "open_product"} and signature in state.get("done_calls", []):
            # The same call twice in one message would read the same page again.
            return base | self._tool_result(state, name, {"note": "You already made this exact call for this message; use its result above."}) | {
                "repeats": state.get("repeats", 0) + 1,
                "events": _event(state, "tool_repeated", name, started),
            }
        if name == "read_cart":
            return base | {"pending": "cart", "job": {"tool": name, "args": args}, "events": _event(state, "tool", "read_cart", started, {"call": {"name": name, "arguments": {}}})}
        if name in {"add_to_cart", "remove_from_cart"}:
            items = self._cart_items(state, name, args)
            if isinstance(items, str):
                return base | self._tool_result(state, name, {"error": items}) | {
                    "events": _event(state, "tool_refused", f"{name}: {items}", started)
                }
            return base | {
                "pending": "cart_change",
                "job": {"tool": name, "args": args, "items": items},
                "events": _event(state, "tool", f"{name} {', '.join(item['id'] for item in items)}", started, {"call": {"name": name, "arguments": _shown_args(args)}}),
            }
        anchor = self._unread_anchor(state) if name in {"search_products", "open_category"} else None
        if anchor:
            # An accessory is judged against the product it is for: read that
            # product's page first, then run this search.
            found = self._target(state, "open_product", {"product": anchor})
            if not isinstance(found, str):
                job = {"tool": "open_product", "args": {"product": anchor}, "url": found[0], "label": found[1]}
                return {"queue": [call, *queue]} | self._read(state, job, started) | {
                    "events": _event(state, "anchor_read_first", f"open_product {anchor} before {name}", started)
                }
        if name in {"search_products", "open_category", "open_product"}:
            target = self._target(state, name, args)
            if isinstance(target, str):
                return base | self._tool_result(state, name, {"error": target}) | {
                    "events": _event(state, "tool_refused", f"{name}: {target}", started)
                }
            url, label = target
            job = {"tool": name, "args": args, "url": url, "label": label}
            done = {"done_calls": [*state.get("done_calls", []), signature]}
            if name == "open_product":
                # Let the browser load the other product pages queued in this step now.
                upcoming = []
                for later in queue:
                    if later["name"] == "open_product":
                        found = self._target(state, "open_product", later.get("arguments") or {})
                        if not isinstance(found, str):
                            upcoming.append(found[0])
                return base | done | self._read(state, job, started, prefetch=upcoming)
            query = str(args.get("query") or "")
            require = _terms(args.get("require"))
            # A search for a planned part is checked against that part's hard
            # specs, as if the model had passed them in require.
            part = None if require else self._plan_part(state, args)
            if part:
                require = checkable_specs(state["plan"]["parts"][part - 1].get("must"))
                job["from_plan"] = part if require else None
            if name == "search_products" and "|" in query:
                # Alternatives ("18W|20W") in the query empty the store's search;
                # they become a requirement instead.
                alternatives = [t for t in query.split() if "|" in t]
                query = " ".join(t for t in query.split() if "|" not in t) or query.replace("|", " ")
                require = _terms([*require, *alternatives])
                found = self._target(state, name, args, query=query)
                if not isinstance(found, str):
                    url, label = found
                    job |= {"url": url, "label": label}
            job |= {"query": query, "tried": [], "require": require, "auto_require": []}
            return base | done | self._read(state, job, started)
        return base | self._tool_result(state, name, {"error": f"Unknown tool {name}."})

    @staticmethod
    def _plan_part(state, args) -> int | None:
        """The plan part a search is for: the one it names, or the only one.

        A lone part that goes with another product is not assumed: the search
        may be for that other product.
        """
        parts = (state.get("plan") or {}).get("parts") or []
        number = args.get("part")
        if isinstance(number, str) and number.strip().isdigit():
            number = int(number)
        if isinstance(number, (int, float)) and 1 <= number <= len(parts):
            return int(number)
        if len(parts) == 1 and not parts[0].get("goes_with"):
            return 1
        return None

    @staticmethod
    def _cart_items(state, name, args):
        """The products a cart change is for, as the browser needs them, or why not."""
        raw = args.get("products")
        ids = [re.sub(r"\D", "", str(value)) for value in (raw if isinstance(raw, list) else [raw]) if value]
        ids = list(dict.fromkeys(i for i in ids if i))[:5]
        if not ids:
            return "Name the products by their ids."
        products = state.get("products", {})
        in_cart = {line["id"] for line in (state.get("cart") or {}).get("items", []) if line.get("id")}
        unknown = [i for i in ids if i not in products or not products[i].get("url")]
        if unknown:
            return "Unknown product ids: " + ", ".join(unknown) + ". Use ids from results, your last answer or the cart."
        if name == "remove_from_cart":
            missing = [i for i in ids if i not in in_cart]
            if missing and state.get("cart") is not None:
                return "Not in the cart when last read: " + ", ".join(missing) + ". Read the cart first."
            return [{"action": "remove", "id": i, "url": products[i]["url"]} for i in ids]
        quantity = args.get("quantity")
        quantity = int(quantity) if isinstance(quantity, (int, float)) and 1 <= quantity <= 10 else 1
        return [{"action": "add", "id": i, "url": products[i]["url"], "quantity": quantity} for i in ids]

    @staticmethod
    def _is_accessory_request(state) -> bool:
        message = TurnRequest.model_validate(state["request"]).message
        parts = (state.get("plan") or {}).get("parts") or []
        return bool(_ACCESSORY.search(message)) or any(part.get("goes_with") for part in parts)

    def _unread_anchor(self, state) -> str | None:
        """The cart product an accessory request is for, when its page is not read yet."""
        plan_parts = (state.get("plan") or {}).get("parts") or []
        message = TurnRequest.model_validate(state["request"]).message
        products = state.get("products", {})
        read_now = set(state.get("turn_seen", []))
        for key, item in products.items():
            if not item.get("anchor") or item.get("read") or key in read_now:
                continue
            title = set(spec_text(item["title"]).split())
            # A plan's "goes with" counts only when it names this product.
            if _ACCESSORY.search(message) or any(
                title & set(spec_text(part.get("goes_with", "")).split()) for part in plan_parts
            ):
                return key
        return None

    def _read(self, state, job, started, prefetch=()):
        # Pages the team wants loaded ahead (the next part's first search) ride
        # on this run's first page read, once.
        ahead = [url for url in state.get("prefetch") or [] if url != job["url"]]
        requirements = Requirements(
            query=job["label"][:120],
            require_in_stock=False,
            directed=True,
            prefetch=tuple(dict.fromkeys([*prefetch, *ahead]))[:6],
        )
        case = self.coordinator.start(requirements, start_url=job["url"], page_limit=2)
        return {
            "pending": "case",
            "child_case_id": case.case_id,
            "prefetch": [],
            "job": job,
            "reads": state.get("reads", 0) + 1,
            "events": _event(
                state, "tool", f"{job['tool']} → {job['url'].removeprefix(BASE_URL)}", started,
                {"call": {"name": job["tool"], "arguments": _shown_args(job.get("args"))}, "url": job["url"]},
            ),
        }

    def _target(self, state, name, args, query=None):
        """Map a tool call to a Tunisianet URL the site itself exposes."""
        if name == "open_product":
            key = re.sub(r"\D", "", str(args.get("product") or ""))
            known = state.get("products", {}).get(key)
            request = TurnRequest.model_validate(state["request"])
            if known:
                return known["url"], known["title"]
            if request.start_url and listing_id(request.start_url) == key:
                return page_target(request.start_url), "Current product"
            return f"Unknown product id {args.get('product')!r}. Use an id from a search result."
        sort = _SORTS.get(str(args.get("sort") or "").strip().lower())
        page = args.get("page")
        page = int(page) if isinstance(page, (int, float)) and 1 < page < 50 else None
        params = {}
        if name == "search_products":
            query = " ".join(str(query if query is not None else args.get("query") or "").split())[:100]
            if not query:
                return "The search needs a query."
            path, params["s"], label = SEARCH, query, query
        else:
            key = str(args.get("category") or "").strip().lower()
            known = state.get("categories", {}).get(key)
            request = TurnRequest.model_validate(state["request"])
            if not known and key == "c0" and request.start_url and not listing_id(request.start_url):
                known = {"url": page_target(request.start_url), "name": "Current page"}
            if not known:
                listed = ", ".join(
                    f"{k} ({v['name']})" for k, v in list(state.get("categories", {}).items())[:12]
                )
                return f"Unknown category {args.get('category')!r}. " + (
                    f"Categories listed so far: {listed}."
                    if listed
                    else "No categories have been listed yet; use search_products."
                )
            split = urlsplit(known["url"])
            path, label = split.path, known["name"]
            params.update(dict(parse_qsl(split.query)))
        if sort:
            params["order"] = sort
        facet = self._facet(state, args)
        if facet:
            params["q"] = facet
        if page:
            params["page"] = str(page)
        url = page_target(f"{BASE_URL}{path}?{urlencode(params)}")
        if not url:
            return "That page is not a Tunisianet catalog page."
        return url, label

    @staticmethod
    def _range(args):
        low, high = _number(args.get("min_price_tnd")), _number(args.get("max_price_tnd"))
        if low is not None and high is not None and low > high:
            low, high = high, low
        return low, high

    def _facet(self, state, args):
        """Use the price filter exactly as the site's own slider describes it."""
        facet = state.get("price_filter")
        low, high = self._range(args)
        if not facet or high is None:
            return None
        # Slider bounds belong to the page they came from, so only the
        # label and unit are reused; the range is the model's own.
        low, high = int(low or 0), int(high + 0.999)
        if low >= high:
            return None
        return f"{facet['label']}-{facet['unit']}-{low}-{high}"

    def collect(self, state):
        pending = state["pending"]
        provided = TurnResult.model_validate(interrupt({"kind": pending}))
        if provided.kind != pending:
            raise ValueError("The reply does not match the pending shopping action.")
        started = perf_counter()
        job = state["job"]
        cleared = {"pending": None, "job": None}
        if pending == "cart":
            return cleared | self._absorb_cart(state, provided, started)
        if pending == "cart_change":
            return cleared | self._absorb_cart_change(state, job, provided, started)
        return cleared | self._absorb_case(state, job, started)

    def _absorb_cart_change(self, state, job, provided, started):
        products = state.get("products", {})
        done = {change.id: change for change in provided.changes or []}
        verb = "added" if job["tool"] == "add_to_cart" else "removed"
        report = []
        for item in job["items"]:
            change = done.get(item["id"])
            line = {"id": item["id"], "title": products.get(item["id"], {}).get("title"), verb: bool(change and change.ok)}
            if not line[verb]:
                line["problem"] = (change.error if change else None) or "The browser did not make this change."
            report.append(line)
        summary = ", ".join(f"{line['id']} {'ok' if line[verb] else 'failed'}" for line in report)
        update = self._absorb_cart(state, provided, started, tool=job["tool"], extra={"changes": report})
        return update | {"events": _event(state | update, "cart_changed", f"{verb}: {summary}", started)}

    def _absorb_cart(self, state, provided, started, tool="read_cart", extra=None):
        try:
            cart = parse_cart(provided.html or "")
        except CartReadError as error:
            return self._tool_result(state, tool, {**(extra or {}), "error": f"The cart could not be read: {error}"}) | {
                "events": _event(state, "cart_failed", str(error), started)
            }
        items = [
            {
                "id": listing_id(item.url),
                "name": item.name,
                "quantity": item.quantity,
                "unit_price": item.unit_price,
                "line_total": item.line_total,
                "variant": item.variant,
                "reference": item.reference,
            }
            for item in cart.items
        ]
        products = dict(state.get("products", {}))
        for item, line in zip(cart.items, items):
            if line["id"]:
                products.setdefault(line["id"], {"title": item.name, "url": page_target(item.url)})
                products[line["id"]]["cart_price"] = item.unit_price
                products[line["id"]]["anchor"] = True
        snapshot = {"items": items, "subtotal": cart.subtotal, "delivery": cart.delivery, "total": cart.total}
        payload = {k: v for k, v in snapshot.items() if v} if items else {"items": [], "note": "The cart is empty."}
        if items and cart.delivery:
            payload["note"] = "The total includes the delivery line."
        if extra:
            payload = {**extra, "cart_now": payload}
        amounts = set(state.get("amounts", []))
        for text in (cart.total, cart.subtotal, cart.delivery, *(i.unit_price for i in cart.items), *(i.line_total for i in cart.items)):
            amounts |= amounts_in(text or "")
        return self._tool_result(state, tool, payload) | {
            "cart": snapshot,
            "products": products,
            "amounts": sorted(amounts),
            "events": _event(state, "cart_read", f"{len(items)} lines", started),
        }

    def _absorb_case(self, state, job, started):
        case = self.coordinator.get(state["child_case_id"])
        read = self.coordinator.page_links(case.case_id)
        outcome = read["outcome"]
        if outcome not in {"parsed", "empty"}:
            reason = {
                "blocked": "Tunisianet blocked the read (a security check may be open in the browser).",
                "timeout": "The page took too long to load.",
                "unsupported_page": "The page did not look like a Tunisianet catalog or product page.",
            }.get(outcome, "The page could not be read.")
            if job.get("pages"):
                # A later result page failed: report what the earlier pages found.
                return self._report_listing(state, job, {}, started, note=reason)
            return self._tool_result(state, job["tool"], {"error": reason}) | {
                "events": _event(state, "page_failed", f"{outcome}", started)
            }
        if job["tool"] == "open_product":
            return self._absorb_product(state, job, case, started)
        return self._absorb_listing(state, job, case, read, started)

    def _absorb_listing(self, state, job, case, read, started):
        links, price_filter = read["category_links"], read["price_filter"]
        next_pages = read["next_pages"]
        low, high = self._range(job["args"])
        products = dict(state.get("products", {}))
        categories = dict(state.get("categories", {}))
        amounts = set(state.get("amounts", []))
        rows, outside = [], 0
        for offer in case.offers:
            values = _listing_values(offer, "listing")
            price = next((i.value for i in values.get("price_millimes", []) if type(i.value) is int), None)
            stock = next((i.value for i in values.get("availability", [])), None)
            summary = next((i.value for i in values.get("spec_summary", [])), None)
            products[offer.listing_id] = products.get(offer.listing_id, {}) | {
                "title": offer.title,
                "url": offer.url,
                "listed_price": _dt(price),
            }
            if offer.image_url:
                products[offer.listing_id]["image"] = offer.image_url
            if price is not None:
                amounts.add(price)
            in_range = price is None or (
                (low is None or price >= low * 1000) and (high is None or price <= high * 1000)
            )
            if not in_range:
                outside += 1
                continue
            row = {"id": offer.listing_id, "title": offer.title, "listed_price": _dt(price), "_price": price}
            if stock:
                row["stock"] = stock.replace("_", " ")
            if summary:
                row["summary"] = summary
            rows.append(row)
        for url, label in list(links.items())[:40]:
            known = next((k for k, v in categories.items() if v["url"] == url), None)
            if known is None:
                known = f"c{len(categories) + 1}"
                categories[known] = {"url": url, "name": label}
        seen = list(dict.fromkeys([*state.get("turn_seen", []), *(r["id"] for r in rows)]))
        update = {
            "products": products,
            "categories": categories,
            "amounts": sorted(amounts),
            "price_filter": price_filter or state.get("price_filter"),
            "turn_seen": seen,
            "events": _event(state, "page_read", f"{len(case.offers)} products, {len(rows)} in range", started),
        }
        current = state | update
        # The site exposed its price filter only now: read the filtered page
        # before the model sees unfiltered results.
        facet_now = self._facet(current, job["args"])
        if (
            facet_now
            and "q" not in dict(parse_qsl(urlsplit(job["url"]).query))
            and not job.get("pages")
            and not job.get("category_tried")
        ):
            target = self._target(current, job["tool"], job["args"] | (
                {"category": next((k for k, v in categories.items() if v["url"] == job["url"].split("?")[0]), "")}
                if job["tool"] == "open_category" else {}
            ), query=job.get("current_query"))
            if not isinstance(target, str) and target[0] != job["url"]:
                return update | self._read(current, job | {"url": target[0]}, started)
        job = dict(job)
        job["pages"] = job.get("pages", 0) + 1
        job["scanned"] = job.get("scanned", 0) + len(case.offers)
        job["outside"] = job.get("outside", 0) + outside
        if case.offers:
            job.setdefault("first_page", job["url"].removeprefix(BASE_URL))
        job["categories"] = [
            {"id": key, "name": value["name"]} for key, value in categories.items() if value["url"] in links
        ] or job.get("categories", [])
        # Nothing found: retry simpler words, then the closest category, in code.
        if not case.offers and job["tool"] == "search_products" and job["pages"] == 1 + len(job["tried"]):
            retry = self._next_search(current, job, links)
            if retry is not None:
                return update | retry
        if job.get("require") or job.get("auto_require"):
            terms = [*job.get("require", []), *job.get("auto_require", [])]
            matches, near = list(job.get("matches", [])), list(job.get("near", []))
            for row in rows:
                text = row["title"] + " " + row.get("summary", "")
                misses = [term for term in terms if not term_met(term, text)]
                if not misses:
                    matches.append(row)
                else:
                    near.append(row | {"misses": misses})
            # Keep the nearest misses only, so a long crawl stays small.
            job["matches"], job["near"] = matches, self._rank_near(near, job["args"])[:10]
            if len(matches) < WANT_MATCHES and next_pages and job["pages"] < CRAWL_PAGES:
                job["more_pages"] = True
                return update | self._read(current, job | {"url": next_pages[0]}, started)
            job["more_pages"] = bool(next_pages)
            return update | self._report_listing(current, job, update, started)
        job["rows"] = [*job.get("rows", []), *rows]
        job["more_pages"] = bool(next_pages)
        job["empty"] = not job["rows"] and not case.offers
        low, high = self._range(job["args"])
        site_filtered = "q" in dict(parse_qsl(urlsplit(job["url"]).query))
        if (
            (low is not None or high is not None)
            and not site_filtered
            and not job["rows"]
            and outside
            and next_pages
            and job["pages"] < CRAWL_PAGES
        ):
            # The site did not filter by price and every product so far was
            # outside the range (often a list sorted most expensive first):
            # keep reading until in-budget products show up.
            job["budget_pages"] = job.get("budget_pages", 0) + 1
            return update | self._read(current, job | {"url": next_pages[0]}, started)
        return update | self._report_listing(current, job, update, started)

    def _next_search(self, state, job, links):
        """Read the next simpler search, or the closest category, after an empty search."""
        original = job["query"]
        tried = {_query_key(t["query"]) for t in job["tried"]} | {_query_key(job.get("current_query") or original)}
        record = [*job["tried"], {"query": job.get("current_query") or original, "results": 0}]
        # Only specs a listing can show become filters: a bare number left
        # from a model name ("Lesia Young 1") would rule out every product.
        specs = [s for s in split_specs(original)[1] if _CHECKABLE.fullmatch(s)]
        for variant in search_variants(original):
            if _query_key(variant) in tried:
                continue
            dropped = [s for s in specs if s not in split_specs(variant)[1]]
            require = [s for s in dropped if not any(term_met(s, t) or term_met(t, s) for t in job["require"])]
            target = self._target(state, "search_products", job["args"], query=variant)
            if isinstance(target, str):
                continue
            next_job = job | {"url": target[0], "current_query": variant, "tried": record, "auto_require": require}
            return self._read(state, next_job, perf_counter())
        # Last resort: the store's own category whose name shares the most words.
        # On a tie, the name with fewer words the search did not have: "meuble de
        # bureau" opens "Bureau" rather than "Chaise de Bureau".
        def content(text):
            # "de", "pour", "the": a shared small word says nothing about the category.
            return {w for w in spec_text(text).split() if len(w) > 2 and w not in _FR and w not in _EN}

        words = content(split_specs(original)[0])
        # The part's own need counts too: a search for "siège de bureau" that
        # serves a "chaise ergonomique" opens the chairs, not the desks.
        number = self._plan_part(state, job["args"])
        if number:
            words |= content((state["plan"]["parts"][number - 1].get("need") or ""))
        best, score = None, (0, 0)
        for url, name in links.items():
            named = content(name)
            overlap = (len(words & named), -len(named - words))
            if overlap[0] and overlap > score:
                best, score = (url, name), overlap
        if best and not job.get("category_tried"):
            url = page_target(best[0])
            if url:
                params = {}
                sort = _SORTS.get(str(job["args"].get("sort") or "").strip().lower())
                if sort:
                    params["order"] = sort
                facet = self._facet(state, job["args"])
                if facet:
                    params["q"] = facet
                url = page_target(f"{url}?{urlencode(params)}") if params else url
                next_job = job | {
                    "url": url,
                    "current_query": None,
                    "tried": record,
                    "category_tried": best[1],
                    "auto_require": [s for s in specs if not any(term_met(s, t) for t in job["require"])],
                }
                return self._read(state, next_job, perf_counter())
        return None

    def _rank_near(self, rows, args) -> list[dict]:
        """Near misses, best first: fewest missed requirements, then the
        smallest shortfall on missed numbers (16 Go is nearer 32 Go than 8 Go
        is), then closest in price to the request. With no price in the
        request, the cheaper comes first: the shopper did not ask to spend more."""
        low, high = self._range(args)
        if low is not None and high is not None:
            target = (low + high) / 2 * 1000
        elif high is not None or low is not None:
            target = (high if high is not None else low) * 1000
        else:
            target = None

        def key(row):
            text = f" {spec_text(row['title'] + ' ' + row.get('summary', ''))} "
            shortfall = sum(_shortfall(term, text) for term in row["misses"])
            price = row.get("_price")
            if price is None:
                distance = float("inf")
            elif target is None:
                distance = price
            else:
                distance = abs(price - target)
            return (len(row["misses"]), shortfall, distance)

        return sorted(rows, key=key)

    def _report_listing(self, state, job, update, started, note=None):
        """Turn what a search or category read found into the tool result."""
        payload = {"page": job.get("first_page", job["url"].removeprefix(BASE_URL))}
        if job["tried"]:
            payload["tried"] = [f"{t['query']} → 0 results" for t in job["tried"]]
            if job.get("current_query"):
                payload["searched_for"] = job["current_query"]
            if job.get("category_tried"):
                payload["opened_category"] = job["category_tried"]

        def short(row):
            item = {k: v for k, v in row.items() if k != "summary" and not k.startswith("_")}
            if row.get("summary"):
                item["summary"] = row["summary"][:220]
            return item

        terms = [*job.get("require", []), *job.get("auto_require", [])]
        if terms:
            matches, near = job.get("matches", []), job.get("near", [])
            if job.get("from_plan"):
                payload["require_from"] = f"must of plan part {job['from_plan']}"
            payload |= {
                "require": terms,
                "pages_read": job.get("pages", 0) - len(job["tried"]),
                "products_checked": job.get("scanned", 0),
                "matches": [short(r) for r in matches[:10]],
            }
            if len(matches) < 3:
                near = self._rank_near(near, job["args"])
                payload["closest"] = [short(r) for r in near[:5]]
                if not matches:
                    payload["note"] = "No product matched every requirement" + (
                        "; the closest ones are listed best first (fewest missed requirements, then nearest "
                        "the requested price), each with what it misses. Recommend from this list and state "
                        "each trade-off." if near else "."
                    )
            if job.get("more_pages") and len(matches) >= WANT_MATCHES:
                payload["more_matches_on_later_pages"] = True
        else:
            rows = job.get("rows", [])
            if job.get("budget_pages"):
                payload["pages_read"] = job.get("pages", 0) - len(job["tried"])
            payload["results"] = [short(r) for r in rows[:MAX_RESULTS]]
            if len(rows) > MAX_RESULTS:
                payload["more_results_on_page"] = len(rows) - MAX_RESULTS
            if job.get("empty"):
                payload["note"] = "No products on this page. Try other words or a category."
            if job.get("more_pages"):
                payload["has_next_page"] = True
        if job.get("outside"):
            payload["outside_price_range"] = job["outside"]
        low, high = self._range(job["args"])
        if low is not None or high is not None:
            facet = dict(parse_qsl(urlsplit(job["url"]).query)).get("q")
            payload["price_filter"] = (
                "applied by Tunisianet" if facet else "not applied by the site; results above were filtered by listed price"
            )
        if job.get("categories"):
            wanted = set(spec_text(job.get("query") or job["label"]).split())
            shown = sorted(job["categories"], key=lambda c: not wanted & set(spec_text(c["name"]).split()))
            payload["categories"] = shown[:12]
        if note:
            payload["error"] = note
        summary = f"{len(job.get('matches', job.get('rows', [])))} kept from {job.get('pages', 0)} pages"
        return self._tool_result(state | update, job["tool"], payload) | {
            "events": _event(state | update, "listing_reported", summary, started)
        }

    def _absorb_product(self, state, job, case, started):
        wanted = listing_id(job["url"])
        offer = next((o for o in case.offers if o.listing_id == wanted), None)
        if offer is None or offer.detail_observation_id is None:
            return self._tool_result(state, "open_product", {"error": "The product page had no readable product."})
        values = _listing_values(offer, "detail")
        price = next(
            (i.value for i in values.get("price_millimes", []) if type(i.value) is int and i.price_basis in (None, "listing", "variant")),
            None,
        )
        stock = next((i.value for i in values.get("availability", [])), None)
        specs = []
        for field, items in values.items():
            if field.startswith("spec_"):
                specs.extend(item.excerpt for item in items)
        specs = list(dict.fromkeys(" ".join(s.split())[:160] for s in specs))[:30]
        products = dict(state.get("products", {}))
        products[wanted] = products.get(wanted, {}) | {
            "title": offer.title,
            "url": offer.url,
            "price": _dt(price),
            "stock": stock,
            "read": True,
            "case_id": case.case_id,
        }
        if offer.image_url:
            products[wanted]["image"] = offer.image_url
        payload = {
            "id": wanted,
            "title": offer.title,
            "price": _dt(price) or "not shown",
            "availability": (stock or "not shown").replace("_", " "),
            "specs": specs,
        }
        amounts = set(state.get("amounts", []))
        amounts |= {i.value for i in values.get("price_millimes", []) if type(i.value) is int}
        return self._tool_result(state, "open_product", payload) | {
            "products": products,
            "amounts": sorted(amounts),
            "turn_seen": list(dict.fromkeys([*state.get("turn_seen", []), wanted])),
            "events": _event(state, "product_read", f"{offer.title[:80]}: {_dt(price)}", started),
        }

    # ---- answer ----------------------------------------------------------

    def _allowed_amounts(self, state) -> set[int]:
        allowed = set(state.get("amounts", []))
        texts = [m["content"] for m in state.get("memory", []) if m.get("role") == "user"]
        texts.append(TurnRequest.model_validate(state["request"]).message)
        for text in texts:
            allowed |= amounts_in(normalize_budget_words(text))
            # Bare numbers the shopper typed ("under 3000") count as theirs.
            allowed |= {int(n) * 1000 for n in re.findall(r"\b\d{2,7}\b", normalize_budget_words(text))}
        return allowed

    @staticmethod
    def _read_ids(state):
        return [k for k, v in state.get("products", {}).items() if v.get("read")][:3]

    @staticmethod
    def _mentioned_ids(state, message, limit=3):
        """Products the reply names, in the order it names them.

        A product is named only when the reply contains two words found in
        no other product's title, or two title words in a row of which at
        least one is found in no other title ("Dell G15", "Lenovo LOQ").
        Words several titles share ("MSI", "i5", "Lightning", "pc portable")
        never name a product on their own.
        """
        reply = spec_text(message).split()
        text = f" {' '.join(reply)} "
        products = state.get("products", {})
        titles = {key: spec_text(item["title"]).split() for key, item in products.items()}
        counts = {}
        for words in titles.values():
            for token in set(words):
                counts[token] = counts.get(token, 0) + 1
        found = []
        for key, words in titles.items():
            # Single letters (the "c" of USB-C, the "g" of G15) are not words.
            unique = {t for t in words if counts[t] == 1 and len(t) > 1}
            positions = [reply.index(t) for t in unique if t in reply]
            pairs = [
                text.index(f" {a} {b} ")
                for a, b in zip(words, words[1:])
                if (a in unique or b in unique) and f" {a} {b} " in text
            ]
            if len(positions) >= 2:
                found.append((min(positions), key))
            elif pairs:
                found.append((len(text[: min(pairs)].split()), key))
        # A name several titles share ("MSI Cyborg 15 A13U" in each RAM variant)
        # names the variant whose other title words the reply also says.
        named = {key for _, key in found}
        runs = {}
        for key, words in titles.items():
            if key in named:
                continue
            run = _longest_run(words, reply)
            # Four words in a row, with a number and a word, that only a few titles
            # hold in that order: a model name ("msi cyborg 15 a 13 u"), not a spec
            # line many products share ("rtx 3050 4 g").
            phrase = " " + " ".join(run) + " "
            if (len(run) >= 4 and any(t.isdigit() for t in run) and any(not t.isdigit() and len(t) > 1 for t in run)
                    and sum(phrase in f" {' '.join(w)} " for w in titles.values()) <= VARIANTS):
                runs[key] = (len(run), len(set(words) & set(reply)), text.index(" " + " ".join(run) + " "))
        picked = [str(i) for p in state.get("picks") or [] for i in (p.get("product_ids") or [])[:1]]
        for place in sorted({at for _, _, at in runs.values()}):
            here = {key: (size, overlap) for key, (size, overlap, at) in runs.items() if at == place}
            top = max(here.values())
            best = [key for key, score in here.items() if score == top]
            if len(best) > 1:
                best = [key for key in best if key in picked]
            if len(best) == 1:
                found.append((len(text[:place].split()), best[0]))
        return [key for _, key in sorted(found)][:limit]

    def _unfit_ids(self, state, message) -> set[str]:
        """Products the reply names only in a line that says they do not fit."""
        lines = [line for line in re.split(r"(?<=[.!?])\s+|\n", message) if line.strip()]
        unfit, fit = set(), set()
        for line in lines:
            named = set(self._mentioned_ids(state, line, limit=12))
            (unfit if _UNFIT.search(line) else fit).update(named)
        return unfit - fit

    def _card_ids(self, state, final) -> list[str]:
        """The products a card is shown for: picked or named, and named in the reply.

        A card never shows a product the reply does not talk about, a product
        from an older request, or the product an accessory is for.
        """
        message = final.get("message") or ""
        products = state.get("products", {})
        seen = set(state.get("turn_seen", []))
        named = self._mentioned_ids(state, message, limit=12)
        picks = final.get("picks") or []
        given = []
        for pick in picks or [{"product_ids": final.get("product_ids") or []}]:
            given.extend(i for i in pick["product_ids"][:PER_PART] if i in products)
        given = list(dict.fromkeys(given))
        pool = [i for i in given if i in named]
        # Products the reply names that this message found, even if not picked.
        pool += [i for i in named if i not in pool and i in seen]
        if not pool:
            pool = [i for i in given if i in seen]
        unfit = self._unfit_ids(state, message)
        pool = [i for i in pool if i not in unfit]
        anchors = {k for k, v in products.items() if v.get("anchor")}
        request = TurnRequest.model_validate(state["request"])
        if request.start_url and listing_id(request.start_url):
            anchors.add(listing_id(request.start_url))
        others = [i for i in pool if i not in anchors]
        if others or self._is_accessory_request(state):
            pool = others
        if given:
            rank = {key: n for n, key in enumerate(given)}
            pool.sort(key=lambda key: rank.get(key, len(rank) + named.index(key) if key in named else 99))
        parts = max(1, len((state.get("plan") or {}).get("parts") or []))
        pool = pool[: PER_PART * min(parts, 2)]
        # Each pick the optimizer settled on gets its card when the reply talks
        # about its part but the matcher found none of that part's products.
        for ids in state.get("required_cards") or []:
            if ids and not any(i in pool for i in ids) and ids[0] in products and ids[0] not in unfit:
                pool.append(ids[0])
        return pool

    def _summary(self, state, problem):
        locale = state.get("locale", "en")
        read = [v for v in state.get("products", {}).values() if v.get("read")]
        french = locale == "fr"
        if not read:
            listed = [v for v in state.get("products", {}).values() if v.get("listed_price")][:3]
            if not listed:
                return (
                    "Je n'ai pas pu terminer la recherche. Pouvez-vous reformuler votre demande ?"
                    if french
                    else "I couldn't finish this search. Could you rephrase what you're looking for?"
                )
            read = listed
        lines = ["Voici ce que j'ai lu sur Tunisianet :" if french else "Here is what I read on Tunisianet:"]
        for item in read[:3]:
            price = item.get("price") or item.get("listed_price")
            lines.append(f"- {item['title']}" + (f" — {price}" if price else ""))
        if problem:
            lines.append(
                "(Le modèle local ne répond plus, ceci est un simple résumé.)"
                if french
                else "(The local model stopped responding, so this is a plain summary.)"
            )
        return "\n".join(lines)

    def _cards(self, state, ids):
        cards = []
        for key in ids:
            item = state.get("products", {}).get(re.sub(r"\D", "", key))
            if not item:
                continue
            facts = []
            case_id = item.get("case_id")
            if case_id:
                case = self.coordinator.get(case_id)
                offer = next((o for o in case.offers if o.url == item["url"]), None)
                if offer:
                    values = _listing_values(offer, "detail")
                    order = ["price_millimes", "availability"] + [f for f in values if f.startswith("spec_")]
                    for field in order:
                        for evidence in values.get(field, [])[:1]:
                            facts.append(evidence.model_dump(mode="json") | {"value": evidence.value})
            # The listed price and stock travel with the card, so a product
            # that was only seen in a listing still shows its price.
            cards.append({
                "title": item["title"],
                "url": item["url"],
                "price": item.get("price") or item.get("listed_price"),
                "image": item.get("image"),
                "stock": (item.get("stock") or "").replace("_", " ") or None,
                "facts": facts[:12],
            })
        return cards

    def finish(self, state):
        if state.get("handoff"):
            return {}
        final = state["final"]
        request = TurnRequest.model_validate(state["request"])
        memory = [
            *state.get("memory", []),
            {"role": "user", "content": request.message},
            {"role": "assistant", "content": final["message"]},
        ][-2 * MEMORY_TURNS:]
        seconds = time() - state.get("started_at", time())
        shown = self._card_ids(state, final)
        return {
            "reply": final["message"],
            "recommended": shown or state.get("recommended", []),
            "view": "cart" if final.get("open_cart") else None,
            "answer": {
                "language": state.get("locale") or "en",
                "decision": None,
                "cards": self._cards(state, shown),
                "source": final.get("source"),
            },
            "memory": memory,
            "events": _event(
                state,
                "replied",
                f"Reply source: {final.get('source')}; {state.get('steps', 0)} model steps, "
                f"{state.get('reads', 0)} pages, {seconds:.0f} s",
            ),
        }

    # ---- API -------------------------------------------------------------

    def view(self, turn_id, state):
        # The turn's own events let the panel show what the agent is doing.
        result = {
            "turn_id": turn_id,
            "pending": state.get("pending"),
            "events": state.get("events", [])[-60:],
        }
        if state.get("pending") == "case":
            result["case"] = verified_case_view(
                self.coordinator.get(state["child_case_id"])
            ).model_dump(mode="json")
        elif state.get("pending") == "cart_change":
            # Only what the browser needs: which product pages, and how many.
            result["cart_change"] = {
                "items": [
                    {key: item[key] for key in ("action", "id", "url", "quantity") if key in item}
                    for item in (state.get("job") or {}).get("items", [])
                ]
            }
        elif not state.get("pending"):
            result |= {"reply": state["reply"], "view": state.get("view"), "answer": state.get("answer")}
        return result

    def start(self, request: TurnRequest, *, legacy=False):
        if legacy or (self.fallback and not self.model.ready()):
            return self.fallback.start(request, legacy=legacy)
        turn_id = uuid4().hex
        state = self.initial_state(request, self._carry(request))
        result = self.graph.invoke(state, self.config(turn_id))
        if result.get("handoff") and self.fallback:
            return self.fallback.start(request)
        return self.view(turn_id, result)

    def initial_state(self, request: TurnRequest, carried: dict) -> dict:
        """A new turn's state: the message, what earlier turns learned, its context."""
        state = {
            "request": request.model_dump(mode="json"),
            "locale": language_of(request.message) or detect_locale(request.message, previous=None),
            "messages": [{"role": "user", "content": request.message}],
            "reads": 0,
            "steps": 0,
            "turn_seen": [],
            "done_calls": [],
            "started_at": time(),
            "events": [{"name": "turn_started", "reason": f"model {self.model.model}, build {BUILD}", "duration_ms": None, "at": 0}],
        } | carried
        state["context"] = self._context(state)
        return state

    def resume(self, turn_id, provided: TurnResult):
        if not self.owns(turn_id):
            return self.fallback.resume(turn_id, provided)
        config = self.config(turn_id)
        snapshot = self.graph.get_state(config)
        if not snapshot.values.get("pending"):
            return self.view(turn_id, snapshot.values)
        if snapshot.values["pending"] != provided.kind:
            raise ValueError("This turn is awaiting a different action.")
        if provided.kind == "case":
            child = snapshot.values["child_case_id"]
            if provided.case_id and provided.case_id != child:
                raise ValueError("This result refers to a different page read.")
            if self.coordinator.get(child).pending:
                raise ValueError("This page read is still running.")
        state = self.graph.invoke(Command(resume=provided.model_dump(mode="json")), config)
        return self.view(turn_id, state)

    def get(self, turn_id):
        """The turn as it stands, so the panel resumes only a turn still running."""
        if not self.owns(turn_id):
            getter = getattr(self.fallback, "get", None)
            if getter is None:
                raise KeyError(turn_id)
            return getter(turn_id)
        return self.view(turn_id, self.graph.get_state(self.config(turn_id)).values)

    def cancel(self, turn_id):
        """Stop a turn: cancel its page read and close it with a short reply."""
        if not self.owns(turn_id):
            raise KeyError(turn_id)
        config = self.config(turn_id)
        state = self.graph.get_state(config).values
        if not state.get("pending"):
            return self.view(turn_id, state)
        child = state.get("child_case_id")
        if state["pending"] == "case" and child:
            try:
                self.coordinator.cancel(child)
            except KeyError:
                pass
        stopped = {
            "message": "Arrêté." if state.get("locale") == "fr" else "Stopped.",
            "product_ids": [],
            "source": "stopped",
        }
        # Written as if the model step had produced it, so the graph's own
        # edge from that step takes the turn to its finish node.
        self.graph.update_state(
            config,
            {"pending": None, "job": None, "queue": [], "final": stopped},
            as_node="think",
        )
        return self.view(turn_id, self.graph.invoke(None, config))

    def trace(self, turn_id):
        if not self.owns(turn_id):
            return self.fallback.trace(turn_id)
        config = self.config(turn_id)
        trace = graph_trace(self.graph, config)
        state = self.graph.get_state(config).values
        trace["build"] = BUILD
        trace["plan"] = state.get("plan")
        trace["timeline"] = state.get("events", [])
        trace["tools"] = state.get("tools", [])
        child = state.get("child_case_id")
        if child:
            trace["catalog"] = self.coordinator.trace(child)
        return trace
