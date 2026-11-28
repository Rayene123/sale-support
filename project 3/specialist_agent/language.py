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

_STYLE = "Choose a natural opening and whether to use paragraphs for these evidence-backed answers. Return only the style JSON."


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
        try:
            style = self._chat(
                _STYLE,
                {
                    "language": language,
                    "direct": fallback,
                    "conversational": facts.get("conversational", fallback),
                },
                ReplyPresentation,
                timeout=3,
                tokens=36,
            )
            if isinstance(style, ReplyPresentation):
                text = (
                    facts.get("conversational", fallback)
                    if style.opening == "conversational"
                    else fallback
                )
                return (
                    text.replace("\n", "\n\n") if style.paragraphs else text
                ), "model"
        except MODEL_ERRORS + (ValidationError,):
            pass
        return fallback, "fallback"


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


def normalize_budget_words(text: str) -> str:
    """Normalize common written budget amounts in ordinary shopper phrasing."""
    text = re.sub(
        r"\b(?:mille cinq cents|deux mille|mille)\b",
        lambda m: {"mille cinq cents": "1500", "deux mille": "2000", "mille": "1000"}[
            m[0].lower()
        ],
        text,
        flags=re.I,
    )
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
    text = re.sub(
        r"(?<![\w.])(\d{1,3})k(?=\s*(?:tnd|dt|dinars?)\b|[.!?]?\s*$)",
        lambda m: str(int(m[1]) * 1000),
        text,
        flags=re.I,
    )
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
            r"\b(goes?|along|compatible|complement\w*|accessor\w*|add|ajouter|avec)\b",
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
