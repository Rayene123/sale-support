"""Merge explicitly set search fields and inherit only on refinements."""

import re

from .attributes import key_for, words
from .contracts import (
    AttributeConstraint,
    CompatibilityTarget,
    Contract,
    FormFactor,
    Interface,
    Requirements,
)

from typing import Literal


class RequestChange(Contract):
    category: Literal["ssd", "catalog"] | None = None
    query: str | None = None
    compatibility_target: CompatibilityTarget | None = None
    subject: str | None = None
    attributes: tuple[AttributeConstraint, ...] = ()
    clear_attributes: tuple[str, ...] = ()
    preferences: tuple[AttributeConstraint, ...] = ()
    use_case: str | None = None
    unresolved: tuple[str, ...] = ()
    requested_field: str | None = None
    ranking: Literal["value", "cheapest", "near_budget"] | None = None
    capacity_gb: int | None = None
    min_price_millimes: int | None = None
    min_price_exclusive: bool = False
    max_price_millimes: int | None = None
    max_price_exclusive: bool = False
    interface: Interface | None = None
    form_factor: FormFactor | None = None
    require_in_stock: bool | None = None

    def apply(self, previous: Requirements | None = None) -> Requirements:
        changes = self.model_dump(exclude_unset=True)
        cleared = set(changes.pop("clear_attributes", ()))
        attrs = changes.pop("attributes", ())
        replaced = cleared | {attr["key"] for attr in attrs}
        base = previous.model_dump() if previous else {"require_in_stock": False}
        changes["attributes"] = (
            tuple(
                attr
                for attr in base.get("attributes", ())
                if attr["key"] not in replaced
            )
            + attrs
        )
        if "min_price_millimes" in changes:
            changes.setdefault("min_price_exclusive", False)
        if "max_price_millimes" in changes:
            changes.setdefault("max_price_exclusive", False)
        return Requirements.model_validate(base | changes)


STOCK = re.compile(
    r"\b(?:include out[- ]of[- ]stock|out[- ]of[- ]stock is fine|any stock|même en rupture|in[- ]stock(?: only)?|en stock|disponible)\b",
    re.I,
)
_STOCK_YES = {"in stock", "in stock only", "en stock", "disponible"}
_CLEAR = re.compile(
    r"^(?:the )?(.+?) (?:doesn['’]?t matter(?: anymore)?|does not matter(?: anymore)?|no longer matters|n['’]importe plus)[.!?]*$",
    re.I,
)
_USE = re.compile(
    r"\s+(?:for (?:a |an |the )?|pour (?:une? |la |le )?)([^.!?;]+)$", re.I
)
_QUALITATIVE = re.compile(
    r"\b(?:quiet|low[- ]noise|silent|silencieu[xs]|silencieuse|peu bruyant)\b", re.I
)


def stock_change(clause: str) -> dict:
    found = {words(match[0]) in _STOCK_YES for match in STOCK.finditer(clause)}
    if len(found) > 1:
        return {"unresolved": ("conflicting availability requirements",)}
    return {"require_in_stock": found.pop()} if found else {}


def cleared_attribute(clause: str) -> str | None:
    match = _CLEAR.fullmatch(clause.strip())
    return key_for(match[1]) if match else None


def separate_context(text: str) -> tuple[str, dict]:
    """Keep ordinary use and qualitative preferences available to the answer."""
    first, *sentences = re.split(r"[;!?]|\.(?!\d)", text)
    # Specs separated by semicolons stay in the existing attribute parser.
    if sentences and not any(
        re.search(r"\b(?:must|need|nice|prefer|doit|idéal|si possible)\b", s, re.I)
        for s in sentences
    ):
        first, sentences = text, []
    updates = {}
    if delivery := _USE.search(first):
        updates["use_case"] = delivery[1].strip()[:160]
        first = first[: delivery.start()]
    hard = re.search(
        r"\s+(?:(?:that|which)\s+)?(?:must|has to|needs to|doit)\s+(.+)$", first, re.I
    )
    notes = []
    if hard and words(STOCK.sub(" ", hard[1])) not in {"", "be", "etre"}:
        notes.append("must: " + hard[1].strip()[:150])
        first = first[: hard.start()]
    if match := _QUALITATIVE.search(first):
        notes.append(match[0])
        first = _QUALITATIVE.sub(" ", first)
    for sentence in sentences:
        if not words(STOCK.sub(" ", sentence)).strip() or re.fullmatch(
            r"(?:it|il|elle)?\s*(?:must be|should be|doit être)\s*",
            STOCK.sub(" ", sentence).strip(),
            re.I,
        ):
            continue
        if sentence.strip():
            notes.append(sentence.strip()[:160])
    if notes:
        updates["unresolved"] = tuple(notes[:8])
    return first, updates
