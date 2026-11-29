"""Local language boundary. Model responses are data, with no tool access."""

import json
import re
from http.client import HTTPConnection, HTTPException
from time import monotonic
from typing import Annotated, Literal

from pydantic import Field, ValidationError

from .attributes import words
from .contracts import AttributeConstraint, Contract

DEFAULT_MODEL = "qwen3.5:9b"
MODEL_ERRORS = (OSError, HTTPException, ValueError, KeyError, TypeError)


class ShoppingItem(Contract):
    subject: str = Field(min_length=1, max_length=120)
    query: str | None = Field(default=None, max_length=120)
    wording: str | None = Field(default=None, max_length=600)
    min_price_millimes: int | None = Field(
        default=None, ge=0, le=1_000_000_000, strict=True
    )
    max_price_millimes: int | None = Field(
        default=None, ge=0, le=1_000_000_000, strict=True
    )
    require_in_stock: bool | None = None
    attributes: tuple[AttributeConstraint, ...] = Field(default=(), max_length=12)
    soft_attributes: tuple[AttributeConstraint, ...] = Field(default=(), max_length=12)
    use_case: str | None = Field(default=None, max_length=160)
    ranking: Literal["value", "cheapest", "near_budget"] = "value"


class Intent(Contract):
    action: Literal[
        "search",
        "refine",
        "cart",
        "complements",
        "checkout",
        "compare",
        "inspect",
        "explain",
        "retry",
        "cancel",
        "greet",
        "clarify",
    ]
    query: str | None = Field(default=None, max_length=120)
    subject: str | None = Field(default=None, max_length=120)
    items: tuple[ShoppingItem, ...] = Field(default=(), max_length=6)
    alternatives: bool = False
    requested_field: str | None = Field(default=None, pattern=r"^[a-z0-9_]{1,100}$")
    comparison_references: tuple[
        Annotated[int, Field(ge=1, le=12, strict=True)], ...
    ] = Field(default=(), max_length=2)
    target_item: int | None = Field(default=None, ge=1, le=6, strict=True)
    soft_attributes: tuple[AttributeConstraint, ...] = Field(default=(), max_length=12)
    use_case: str | None = Field(default=None, max_length=160)
    max_price_millimes: int | None = Field(
        default=None, ge=0, le=1_000_000_000, strict=True
    )
    remove_budget: bool = False
    require_in_stock: bool | None = None
    attributes: tuple[AttributeConstraint, ...] = Field(default=(), max_length=12)
    preferences: tuple[Literal["value", "cheapest", "near_budget"], ...] = Field(
        default=(), max_length=3
    )
    reference: int | None = Field(default=None, ge=1, le=8, strict=True)
    language: Literal["en", "fr", "ar", "tn"] = "en"


class ReplyPresentation(Contract):
    opening: Literal["direct", "conversational"] = "direct"
    paragraphs: bool


class WrittenReply(Contract):
    text: str = Field(min_length=1, max_length=1400)


_INTERPRET = """Translate a shopping conversation turn into the given schema.
No browsing, guessing products, or answering. Pick the action based on meaning.
Query: short French Tunisianet product words or exact model. Exclude filler,
budgets, use cases, and specs that belong in attributes. For example, given "a laptop
under two thousand dinars", query is "pc portable" and max_price_millimes is 2000000. A category alone is valid.
A budget in DT/TND/dinars is in millimes (one dinar = 1000 millimes). Understand written
amounts, typos and Tunisian Arabic. Up to/under is a ceiling; around adds a near_budget
preference. Only explicitly required specs become attributes. Attribute key is a
normalized label (refresh_rate, memory, color, brand, etc). A follow-up changing an
earlier search is refine; return only changed fields. Rechecking availability is inspect
and require_in_stock should stay unset unless requested as a search filter. A product
number in context is reference (starting at 1). Cart questions are cart; things that
go with the cart are complements. Checkout is separate from viewing cart.
When the prior turn asked which cart item, an answer like "the second one" continues
complements with its reference. A comparison or explanation can refer to prior results. For a comparison between displayed listings, use comparison_references.
Use items for a multi-product request or an explicit comparison. Each item includes
the exact clause from the user's message as wording so its budget can be verified,
and a subject naming the thing sold, distinct from its catalog search query.
Set subject for a single search too. Use preferences for explicit ranking, never based on a price ceiling alone.
Keep independent budgets, alternatives, both comparison bounds, use_case and soft_attributes.
For an inspection use requested_field (in_stock, availability, price_millimes or spec_<key>).
For a follow-up about one of multiple items, use target_item. Never invent a budget or spec."""

_WRITE = """You are The Specialist, a shopping assistant for the Tunisian retailer Tunisianet.
Write the reply to the shopper in the requested language (en English, fr French, ar or tn Arabic).
Use ONLY the verified facts given: the draft answer, products, prices, stock and specs.
Keep every product name, price and number exactly as given. Never add a price, discount,
warranty, delivery, stock status or spec that is not in the facts. Do not invent links.
Explain the recommendation in one or two short, friendly sentences, then mention the
alternatives or limits the draft mentions. Plain text, at most 900 characters."""

_PLAN = """You are the research planner of a Tunisianet shopping agent. Pick the next catalog action
that best helps answer the shopper's request with verified evidence, given what has been read so far.
Options are numbered. Prefer opening a product page that can settle a requirement for a plausible
candidate. Choose "search" only when results look irrelevant, and then give a short French
Tunisianet search query in new_query (product words or exact model, no budget). Choose "stop" when
enough verified matches exist or nothing useful remains. Give a one-sentence rationale."""

_JUDGE = """Decide whether a Tunisianet listing sells the product the shopper asked for (the thing
itself, not an accessory, part or bundle for it). Answer yes, no or unsure from the title and
specs only. Use unsure if the listing could be either."""


class PlanChoice(Contract):
    choice: int = Field(ge=0, le=20, strict=True)
    new_query: str | None = Field(default=None, max_length=80)
    rationale: str = Field(default="", max_length=240)


class IdentityJudgment(Contract):
    verdict: Literal["yes", "no", "unsure"]


_CLAIMS = re.compile(
    r"\b(?:in stock|en stock|out of stock|rupture|disponible|available|unavailable|"
    r"indisponible|warranty|garantie|free|gratuit|offert|livraison|delivery|shipping|"
    r"discount|remise|promo|promotion|sur commande|on order)\b",
    re.I,
)


def _numbers(text: str) -> set[str]:
    found = set()
    for match in re.finditer(r"\d[\d\s.,\u00a0\u202f]*", text):
        raw = re.sub(r"[\s\u00a0\u202f]", "", match[0]).rstrip(".,")
        found.add(raw.replace(",", "").replace(".", "").lstrip("0") or "0")
        # 1,450.000 and 1 450,000 are the same amount; so are 1450 and 1450.000.
        integer = re.split(r"[.,](?=\d{1,3}$)", raw)[0]
        found.add(integer.replace(",", "").replace(".", "").lstrip("0") or "0")
    return found


def grounded_reply(text: str, fallback: str, facts: dict) -> bool:
    """A written reply may only restate numbers and claims present in the facts."""
    if not text or len(text) > 1400 or "http" in text.lower():
        return False
    source = fallback + " " + json.dumps(facts, ensure_ascii=False, default=str)
    if not _numbers(text) <= _numbers(source):
        return False
    claims = {words(m[0]) for m in _CLAIMS.finditer(text)}
    if not claims <= {words(m[0]) for m in _CLAIMS.finditer(source)}:
        return False
    products = facts.get("products") or []
    if products and products[0].get("name") and products[0]["name"] in fallback:
        # The recommendation must stay the verified first choice.
        if words(products[0]["name"]) not in words(text):
            return False
        for other in products[1:]:
            name = other.get("name")
            if name and words(name) in words(text) and words(text).index(
                words(name)
            ) < words(text).index(words(products[0]["name"])):
                return False
    return True


class LocalLanguage:
    def __init__(self, model: str = DEFAULT_MODEL):
        self.model = model
        self._retry_after = 0.0

    def _chat(self, instruction, data, schema, *, timeout, tokens):
        connection = HTTPConnection("127.0.0.1", 11434, timeout=timeout)
        try:
            connection.request(
                "POST",
                "/api/chat",
                json.dumps(
                    {
                        "model": self.model,
                        "stream": False,
                        "think": False,
                        "keep_alive": "15m",
                        "format": schema.model_json_schema(),
                        "options": {
                            "temperature": 0,
                            "num_predict": tokens,
                            "num_ctx": 4096,
                        },
                        "messages": [
                            {"role": "system", "content": instruction},
                            {
                                "role": "user",
                                "content": json.dumps(data, ensure_ascii=False),
                            },
                        ],
                    },
                    ensure_ascii=False,
                ).encode("utf-8"),
                {"Content-Type": "application/json"},
            )
            response = connection.getresponse()
            if response.status != 200:
                raise OSError(f"Ollama returned HTTP {response.status}")
            return schema.model_validate_json(
                json.loads(response.read(65536))["message"]["content"]
            )
        finally:
            connection.close()

    def interpret(self, message: str, context: dict) -> Intent | None:
        return self.interpret_with_status(message, context)[0]

    def interpret_with_status(
        self, message: str, context: dict
    ) -> tuple[Intent | None, str]:
        if monotonic() < self._retry_after:
            return None, "local model reconnect pending"
        try:
            intent = self._chat(
                _INTERPRET,
                {"message": message, "context": context},
                Intent,
                timeout=10,
                tokens=520,
            )
            return intent, "model"
        except TimeoutError:
            self._retry_after = monotonic() + 12
            return None, "local model timed out"
        except (OSError, HTTPException):
            self._retry_after = monotonic() + 12
            return None, "local model unavailable"
        except (ValueError, KeyError, TypeError):
            return None, "local model returned an invalid intent"

    def write(self, language: str, facts: dict, fallback: str) -> tuple[str, str]:
        if monotonic() < self._retry_after:
            return fallback, "fallback"
        payload = {
            "language": language,
            "draft": fallback,
            "facts": {
                key: value
                for key, value in facts.items()
                if key not in {"answer", "conversational"}
            },
        }
        try:
            reply = self._chat(
                _WRITE, payload, WrittenReply, timeout=15, tokens=360
            )
            if isinstance(reply, WrittenReply):
                text = reply.text.strip()
                if grounded_reply(text, fallback, facts):
                    return text, "model"
                return fallback, "fallback"
        except TimeoutError:
            return fallback, "fallback"
        except MODEL_ERRORS + (ValidationError,):
            pass
        return fallback, "fallback"

    def plan(self, payload: dict) -> PlanChoice | None:
        """Choose one of the offered catalog actions. Never invents an action."""
        if monotonic() < self._retry_after:
            return None
        try:
            return self._chat(_PLAN, payload, PlanChoice, timeout=12, tokens=160)
        except TimeoutError:
            self._retry_after = monotonic() + 12
        except MODEL_ERRORS + (ValidationError,):
            pass
        return None

    def judge_identity(self, subject: str, title: str, specs: dict) -> bool | None:
        if monotonic() < self._retry_after:
            return None
        try:
            result = self._chat(
                _JUDGE,
                {"shopper_wants": subject, "listing_title": title, "specs": specs},
                IdentityJudgment,
                timeout=8,
                tokens=20,
            )
        except TimeoutError:
            self._retry_after = monotonic() + 12
            return None
        except MODEL_ERRORS + (ValidationError,):
            return None
        return {"yes": True, "no": False}.get(result.verdict)


_ONES = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen"
_NUMBER_WORDS = dict(zip(_ONES.split(), range(20), strict=True))
_NUMBER_WORDS.update(
    zip(
        "twenty thirty forty fifty sixty seventy eighty ninety".split(),
        range(20, 100, 10),
        strict=True,
    )
)
_NUMBER_WORDS["a"] = 1
_SMALL = "(?:" + "|".join(sorted(_NUMBER_WORDS, key=len, reverse=True)) + ")"
_SUBTHOUSAND = (
    rf"{_SMALL}(?:[- ]{_SMALL})?(?: hundred(?: (?:and )?{_SMALL}(?:[- ]{_SMALL})?)?)?"
)
_AMOUNT = rf"(?:{_SMALL}(?:[- ]{_SMALL})? thousand(?: (?:and )?{_SUBTHOUSAND})?|{_SUBTHOUSAND})"
_WRITTEN_EN = re.compile(
    rf"\b{_AMOUNT}(?=\s*(?:tnd|dt|dinars?)\b|[.!?]?\s*$|\s+and\s+(?:{_AMOUNT}|\d))",
    re.I,
)


def _word_amount(match: re.Match) -> str:
    current = total = 0
    for word in re.split(r"[ -]+", match[0].lower()):
        if word == "thousand":
            total += current * 1000
            current = 0
        elif word == "hundred":
            current *= 100
        elif word != "and":
            current += _NUMBER_WORDS[word]
    return str(total + current)


_FR_UNITS = {
    "zero": 0, "un": 1, "une": 1, "deux": 2, "trois": 3, "quatre": 4, "cinq": 5,
    "six": 6, "sept": 7, "huit": 8, "neuf": 9, "dix": 10, "onze": 11, "douze": 12,
    "treize": 13, "quatorze": 14, "quinze": 15, "seize": 16, "vingt": 20,
    "vingts": 20, "trente": 30, "quarante": 40, "cinquante": 50, "soixante": 60,
}
_FR_WORD = r"(?:" + "|".join(sorted(_FR_UNITS, key=len, reverse=True)) + r"|cents?|mille|et)"
_FRENCH_AMOUNT = re.compile(
    rf"\b{_FR_WORD}(?:[\s-]+{_FR_WORD})*\b(?=\s*(?:tnd|dt|dinars?)\b|[.!?]?\s*$)",
    re.I,
)


def _french_value(tokens: list[str]) -> int | None:
    total = current = 0
    previous = None
    for token in tokens:
        if token == "et":
            previous = token
            continue
        if token == "mille":
            total += (current or 1) * 1000
            current = 0
        elif token in {"cent", "cents"}:
            current = (current or 1) * 100
        elif token in {"vingt", "vingts"} and previous == "quatre":
            current += 80 - 4
        elif token in _FR_UNITS:
            value = _FR_UNITS[token]
            # "soixante-dix", "quatre-vingt-dix" and the teens after them.
            if value in range(10, 17) and current % 100 in {60, 80}:
                current += value
            else:
                current += value
        else:
            return None
        previous = token
    return total + current


def _french_amount(match: re.Match) -> str:
    tokens = [t for t in re.split(r"[\s-]+", match[0].lower()) if t]
    # A lone small word ("un", "deux") is a quantity, not a written price.
    priced = re.match(r"\s*(?:tnd|dt|dinars?)\b", match.string[match.end() :], re.I)
    if (
        not any(t in {"mille", "cent", "cents"} for t in tokens)
        and len(tokens) < 2
        and not priced
    ):
        return match[0]
    if tokens and tokens[0] == "et":
        return match[0]
    value = _french_value(tokens)
    return str(value) if value else match[0]


def normalize_budget_words(text: str) -> str:
    """Normalize common written budget amounts in ordinary shopper phrasing."""
    text = _FRENCH_AMOUNT.sub(_french_amount, text)
    if re.search(
        r"\b(?:budget|dinars?|dt|tnd|under|below|make it|less than|up to|at most|between|at least|around)\b",
        text,
        re.I,
    ):
        if match := re.search(
            rf"\bbetween ({_AMOUNT}) and ({_AMOUNT})(?=\s*(?:tnd|dt|dinars?)\b)",
            text,
            re.I,
        ):
            a, b = tuple(_WRITTEN_EN.sub(_word_amount, part) for part in match.groups())
            text = text[: match.start()] + f"between {a} and {b}" + text[match.end() :]
        text = _WRITTEN_EN.sub(_word_amount, text)
    return re.sub(
        r"\b(?:(?:that|which)(?:['’]s|\s+(?:is|are))|that costs?|which costs?)\s+"
        r"(?=(?:under|below|at most|up to|less than)\b)",
        "",
        text,
        flags=re.I,
    )


def fallback_intent(message: str, previous: bool) -> str | None:
    text = words(message)
    if re.search(
        r"^add\b.*\bto (?:my|the) (?:cart|basket)\b|^ajoute\b.*\bpanier\b", text
    ):
        return "clarify"
    if re.search(r"\b(cart|basket|panier)\b", text):
        if re.search(
            r"\b(goes?|along|fits?|works? with|compatible|complement\w*|accessor\w*|add|ajouter|avec)\b",
            text,
        ):
            return "complements"
        if text in {"cart", "panier", "basket"} or re.search(
            r"\b(my cart|my basket|mon panier|in the cart|dans le panier|show (?:the )?cart)\b",
            text,
        ):
            return "cart"
    if re.search(r"\b(checkout|passer commande)\b", text):
        return "checkout"
    if previous:
        for pattern, action in (
            (r"^(compare|comparaison)\b", "compare"),
            (r"^(why|pourquoi)\b", "explain"),
            (r"^(retry|try again|reessaie)\b", "retry"),
            (r"^(stop|cancel|annule)\b", "cancel"),
            (r"\b(in stock|available|en stock|disponible)\b", "inspect"),
        ):
            if re.search(pattern, text) and (
                action != "inspect" or re.search(r"\b(this|that|one|it|celui)\b", text)
            ):
                return action
    return None
