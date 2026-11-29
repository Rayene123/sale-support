"""Parse shopper prices as complete expressions, in integer millimes."""

import re
from dataclasses import dataclass
from decimal import Decimal
from difflib import SequenceMatcher
from unicodedata import decimal

_DIGITS = r"\d[\d.,\u066b\u066c]*"
_NUMBER = rf"[-+\u2212]?{_DIGITS}(?:[ \u00a0\u202f]+{_DIGITS})*"
_UNIT = r"(?:tnd|dt|dinars?|د\.?ت)"
_SCALE = r"(?:k|millions?|malyoun|milyoun|مليون)"
_AMOUNT = rf"{_NUMBER}(?:[ \u00a0\u202f]*{_SCALE}(?!\w))?"
_BOUNDS = r"under|below|less than|at most|up to|max(?:imum)?|budget(?: is| of)?|moins de|au plus|taht|around|environ|at least|au moins|more than|above|over|plus de|أقل من|حتى|تحت"
_RANGE = re.compile(
    rf"\b(?:between|entre|بين)\s+({_AMOUNT})(?:\s*{_UNIT})?\s+(?:and|et|و)\s+({_AMOUNT})\s*{_UNIT}(?!\w)",
    re.I,
)
_BOUND = re.compile(rf"(?<!\w)({_BOUNDS})\s*:?\s*({_AMOUNT})", re.I)
_CURRENCY = re.compile(
    rf"(?<![\w.,\u066b\u066c+\-\u2212])({_AMOUNT})\s*{_UNIT}(?!\w)", re.I
)
_UNIT_START = re.compile(rf"\s*{_UNIT}(?!\w)", re.I)
_BOUND_END = re.compile(
    r"\s*(?:$|[.!?;,]|(?:and|et|with|avec|for|pour|in stock|en stock)\b)", re.I
)
_EDIT = re.compile(
    rf"^\s*(?:(?:actually\s+)?make (?:it|that)|budget|increase (?:my|the) budget by|raise (?:my|the) budget by|reduce (?:my|the) budget by|lower (?:my|the) budget by)\s+({_AMOUNT})(?:\s*{_UNIT})?[.!?]?\s*$",
    re.I,
)
_ENGLISH = re.compile(
    r"\b(?:under|below|at most|up to|less than|between|around|find|show|want|need|make it|budget by)\b",
    re.I,
)
_FRENCH = re.compile(
    r"\b(?:moins de|au plus|au moins|entre|cherche|trouve|veux|voudrais)\b", re.I
)
_BASKET = re.compile(
    r"\b(?:total(?: budget)?|combined|together|in all|altogether|au total|en tout|pour les deux|مجموعة)\b",
    re.I,
)
_STRICT = {"under", "below", "less than", "moins de", "taht", "أقل من", "تحت"}
_LOWER_STRICT = {"more than", "above", "over", "plus de"}
_LOWER = {"at least", "au moins"} | _LOWER_STRICT


class AmbiguousBudget(ValueError):
    pass


@dataclass(frozen=True)
class PriceSpan:
    start: int
    end: int
    text: str
    comparator: str
    amount: int


def original_spans(
    original: str, normalized: str, spans: list[PriceSpan]
) -> list[PriceSpan]:
    if original == normalized:
        return spans
    segments = SequenceMatcher(a=original, b=normalized, autojunk=False).get_opcodes()
    result = []
    for span in spans:
        pieces = [
            (i + max(0, span.start - j), i + min(end, span.end) - j)
            if op == "equal"
            else (i, stop)
            for op, i, stop, j, end in segments
            if j < span.end and span.start < end and end != j
        ]
        if pieces:
            left, right = pieces[0][0], pieces[-1][1]
            result.append(
                PriceSpan(
                    left, right, original[left:right], span.comparator, span.amount
                )
            )
    return result


def mentions_budget(message: str) -> bool:
    return bool(
        re.search(
            rf"(?<!\w){_UNIT}(?!\w)|\b(?:budget|ceiling|price limit|prix|max price)\b",
            message,
            re.I,
        )
    )


def millimes(raw: str, context: str) -> int:
    raw = raw.strip().lower()
    multiplier = 1000 if raw.endswith("k") else 1
    if multiplier != 1:
        raw = raw[:-1].strip()
    raw = "".join(
        str(n) if (n := decimal(char, None)) is not None else char for char in raw
    )
    raw = raw.translate(str.maketrans("\u00a0\u202f\u066b\u066c", "  .,"))
    if raw.endswith(".") and re.fullmatch(r"\d+(?: \d{3})*\.", raw):
        # Only callers recognizing terminal sentence punctuation may remove it.
        raise AmbiguousBudget(raw)
    if " " in raw:
        if not re.fullmatch(r"\d{1,3}(?: \d{3})+(?:[.,]\d{1,3})?", raw):
            raise AmbiguousBudget(raw)
        raw = raw.replace(" ", "").replace(",", ".")
    elif "." in raw and "," in raw:
        point = "." if raw.rfind(".") > raw.rfind(",") else ","
        group = "," if point == "." else "."
        integer, fraction = raw.rsplit(point, 1)
        if not re.fullmatch(rf"\d{{1,3}}(?:{re.escape(group)}\d{{3}})+", integer):
            raise AmbiguousBudget(raw)
        raw = integer.replace(group, "") + "." + fraction
    elif re.fullmatch(r"\d{1,3}(?:,\d{3})+", raw):
        if raw.count(",") > 1 or (
            _ENGLISH.search(context) and not _FRENCH.search(context)
        ):
            raw = raw.replace(",", "")
        elif _FRENCH.search(context) or "\u066b" in context:
            raw = raw.replace(",", ".")
        else:
            raise AmbiguousBudget(raw)
    elif raw.count(".") > 1 and re.fullmatch(r"\d{1,3}(?:\.\d{3})+", raw):
        raw = raw.replace(".", "")
    else:
        raw = raw.replace(",", ".")
    if not re.fullmatch(r"\d+(?:\.\d{1,3})?", raw):
        raise AmbiguousBudget(raw)
    amount = Decimal(raw) * multiplier * 1000
    if amount > 1_000_000_000:
        raise AmbiguousBudget(raw)
    return int(amount)


def extract_budget(
    message: str, *, evidence: list[PriceSpan] | None = None
) -> tuple[str, dict]:
    if mentions_budget(message) and re.search(
        r"\b(?:half|quarter)\s+(?:a|of)\b", message, re.I
    ):
        raise AmbiguousBudget("unresolved multiplier")
    if mentions_budget(message) and _BASKET.search(message):
        raise AmbiguousBudget("basket total")
    spans = []
    limits = {}

    def record(start, end, comparator, amount):
        spans.append((start, end))
        if evidence is not None:
            evidence.append(
                PriceSpan(start, end, message[start:end], comparator, amount)
            )

    if match := _RANGE.search(message):
        low, high = (millimes(part, message) for part in match.groups())
        limits.update(
            min_price_millimes=low,
            min_price_exclusive=False,
            max_price_millimes=high,
            max_price_exclusive=False,
        )
        record(match.start(1), match.end(1), "minimum", low)
        record(match.start(2), match.end(2), "maximum", high)
        spans[:] = [match.span()]
    for match in _BOUND.finditer(message):
        if any(start <= match.start() < end for start, end in spans):
            continue
        direction, lexeme = match.groups()
        tail = message[match.end() :]
        unit = _UNIT_START.match(tail)
        if not unit and not _BOUND_END.match(tail):
            if mentions_budget(tail.split(",", 1)[0].split(";", 1)[0]) and re.match(
                r"^\s*[%.,\d+-]", tail
            ):
                raise AmbiguousBudget("malformed amount")
            continue
        end = match.end() + (unit.end() if unit else 0)
        if not unit and lexeme.endswith(".") and not tail.strip():
            lexeme = lexeme[:-1]
            end -= 1
        amount = millimes(lexeme, message)
        direction = direction.casefold()
        lower = direction in _LOWER
        key = "min_price_millimes" if lower else "max_price_millimes"
        exclusive_key = "min_price_exclusive" if lower else "max_price_exclusive"
        strict = direction in (_LOWER_STRICT if lower else _STRICT)
        previous = limits.get(key)
        if previous is None or (amount > previous if lower else amount < previous):
            limits[key] = amount
            limits[exclusive_key] = strict
        elif amount == previous and strict:
            limits[exclusive_key] = True
        if direction in {"around", "environ"}:
            limits["ranking"] = "near_budget"
        record(match.start(), end, direction, amount)
    for match in _CURRENCY.finditer(message):
        if any(start <= match.start() < end for start, end in spans):
            continue
        if limits:
            raise AmbiguousBudget("unbound amount")
        amount = millimes(match[1], message)
        limits.update(max_price_millimes=amount, max_price_exclusive=False)
        record(match.start(), match.end(), "ceiling", amount)
    low, high = limits.get("min_price_millimes"), limits.get("max_price_millimes")
    if (
        low is not None
        and high is not None
        and (
            low > high
            or (
                low == high
                and (limits["min_price_exclusive"] or limits["max_price_exclusive"])
            )
        )
    ):
        raise AmbiguousBudget("empty price range")
    for start, end in sorted(spans, reverse=True):
        message = message[:start] + " " + message[end:]
    return message, limits


def budget_edit(message: str, previous_max: int | None) -> int | None:
    match = _EDIT.fullmatch(message)
    if not match:
        return None
    lexeme = match[1]
    if lexeme.endswith(".") and message.strip().endswith("."):
        lexeme = lexeme[:-1]
    amount = millimes(lexeme, message)
    if " budget by " in message.lower():
        if previous_max is None:
            raise AmbiguousBudget("no previous budget")
        if message.lower().startswith(("reduce", "lower")):
            amount = -amount
        amount += previous_max
        if not 0 <= amount <= 1_000_000_000:
            raise AmbiguousBudget("budget outside supported range")
    return amount
