"""Parse explicit shopper price expressions without partial numeric matches."""

import re
from decimal import Decimal

_NUMBER = r"\d+(?:[.,]\d+)*(?:[ \u00a0\u202f]\d{3})*"
_UNIT = r"(?:tnd|dt|dinars?|د\.?ت)"
_BOUNDS = r"under|below|less than|at most|up to|max(?:imum)?|budget(?: is| of)?|moins de|au plus|taht|around|environ|at least|au moins|فوق|أقل من|تحت"
_SCALE = re.compile(r"\b(?:millions?|malyoun|milyoun|مليون)\b", re.I)
_RANGE = re.compile(
    rf"\b(?:between|entre)\s+({_NUMBER})\s*(?:{_UNIT})?\s+(?:and|et)\s+({_NUMBER})\s*{_UNIT}\b",
    re.I,
)
_BOUND = re.compile(
    rf"(?<!\w)({_BOUNDS})\s*:?\s*({_NUMBER})(?![\d.,])"
    rf"(?:\s*{_UNIT}(?!\w)|(?=\s*(?:$|[.!?;,]|(?:and|et|with|avec|for|pour|in stock|en stock)\b)))",
    re.I,
)
_CURRENCY = re.compile(rf"(?<![\w.,-])({_NUMBER})\s*{_UNIT}(?!\w)", re.I)

_EDIT = re.compile(
    rf"^\s*(?:(?:actually\s+)?make (?:it|that)|budget|increase (?:my|the) budget by|raise (?:my|the) budget by|reduce (?:my|the) budget by|lower (?:my|the) budget by)\s+({_NUMBER})(?:\s*{_UNIT})?[.!?]?\s*$",
    re.I,
)
_ENGLISH = re.compile(
    r"\b(?:under|below|at most|up to|less than|between|find|show|want|need|make it|budget by)\b",
    re.I,
)
_FRENCH = re.compile(
    r"\b(?:moins de|au plus|au moins|entre|cherche|trouve|veux|voudrais)\b", re.I
)


def mentions_budget(message: str) -> bool:
    return bool(
        re.search(
            rf"(?<!\w){_UNIT}(?!\w)|\b(?:budget|ceiling|price limit|prix|max price)\b",
            message,
            re.I,
        )
    )


class AmbiguousBudget(ValueError):
    pass


def millimes(raw: str, context: str) -> int:
    raw = re.sub(r"\s+", "", raw).translate(
        str.maketrans("٠١٢٣٤٥٦٧٨٩٫٬", "0123456789.,")
    )
    if "." in raw and "," in raw:
        decimal = "." if raw.rfind(".") > raw.rfind(",") else ","
        group = "," if decimal == "." else "."
        integer, fraction = raw.rsplit(decimal, 1)
        if not re.fullmatch(rf"\d{{1,3}}(?:{re.escape(group)}\d{{3}})+", integer):
            raise AmbiguousBudget(raw)
        raw = integer.replace(group, "") + "." + fraction
    elif re.fullmatch(r"\d{1,3}(?:,\d{3})+", raw):
        if raw.count(",") > 1 or (
            _ENGLISH.search(context) and not _FRENCH.search(context)
        ):
            raw = raw.replace(",", "")
        elif not _FRENCH.search(context):
            raise AmbiguousBudget(raw)
        else:
            raw = raw.replace(",", ".")
    else:
        raw = raw.replace(",", ".")
    if not re.fullmatch(r"\d+(?:\.\d{1,3})?", raw):
        raise AmbiguousBudget(raw)
    amount = int(Decimal(raw) * 1000)
    if amount > 1_000_000_000:
        raise AmbiguousBudget(raw)
    return amount


def extract_budget(message: str) -> tuple[str, dict]:
    if _SCALE.search(message) and (
        _BOUND.search(message)
        or mentions_budget(message)
        or re.search(_BOUNDS, message, re.I)
    ):
        raise AmbiguousBudget("million")
    limits = {}
    spans = []
    if match := _RANGE.search(message):
        low, high = (millimes(part, message) for part in match.groups())
        if low > high:
            raise AmbiguousBudget("reversed range")
        limits.update(min_price_millimes=low, max_price_millimes=high)
        spans.append(match.span())
    else:
        for match in _BOUND.finditer(message):
            direction, number = match.groups()
            amount = millimes(number, message)
            lower = direction.casefold() in {"at least", "au moins", "فوق"}
            key = "min_price_millimes" if lower else "max_price_millimes"
            if key in limits:
                raise AmbiguousBudget("multiple bounds")
            limits[key] = amount
            if not lower and direction.casefold() in {
                "under",
                "below",
                "less than",
                "moins de",
                "taht",
                "أقل من",
                "تحت",
            }:
                limits["max_price_exclusive"] = True
            if direction.casefold() in {"around", "environ"}:
                limits["ranking"] = "near_budget"
            spans.append(match.span())
        if not spans and (match := _CURRENCY.search(message)):
            if _CURRENCY.search(message, match.end()):
                raise AmbiguousBudget("multiple amounts")
            limits["max_price_millimes"] = millimes(match[1], message)
            spans.append(match.span())
    for start, end in reversed(spans):
        message = message[:start] + " " + message[end:]
    return message, limits


def budget_edit(message: str, previous_max: int | None) -> int | None:
    match = _EDIT.fullmatch(message)
    if not match:
        return None
    amount = millimes(match[1], message)
    if " budget by " in message.lower():
        if previous_max is None:
            raise AmbiguousBudget("no previous budget")
        if message.lower().startswith(("reduce", "lower")):
            amount = -amount
        amount += previous_max
        if amount < 0:
            raise AmbiguousBudget("negative budget")
    return amount
