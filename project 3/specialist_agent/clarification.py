"""Frozen options for a follow-up question persisted in a turn checkpoint."""

import re
from typing import Literal
from uuid import uuid4

from pydantic import Field

from .attributes import words
from .contracts import CatalogURL, Contract
from .shopping_request import product_ordinals


class QuestionOption(Contract):
    id: str
    name: str
    url: CatalogURL | None = None
    reference: str | None = None
    variant: str | None = None


class PendingQuestion(Contract):
    id: str = Field(default_factory=lambda: uuid4().hex)
    action: Literal["inspect", "refine", "cart_item", "cart_model"]
    prompt: str
    field: str | None = None
    options: tuple[QuestionOption, ...] = ()
    source_case: str | None = None
    source_revision: int | None = None
    original: str
    intent: dict | None = None
    limits: dict = Field(default_factory=dict)
    language: str = "en"

    def resolve(self, message: str) -> QuestionOption | str | None:
        text = words(message)
        if self.action == "cart_model":
            value = re.sub(
                r"^(?:model(?: number)?(?: is)?|référence|reference)\s*[: ]\s*",
                "",
                message.strip(),
                flags=re.I,
            )
            if (
                re.fullmatch(r"[\w-]+(?: [\w-]+){0,3}", value)
                and any(char.isdigit() for char in value)
                and any(char.isalpha() for char in value)
            ):
                return value
            return None
        number = re.fullmatch(
            r"(?:(?:number|item|option|num[eé]ro|رقم)\s+)?(\d+|one|two|three|four|five|six)",
            text,
        )
        ordinals = product_ordinals(message)
        if number:
            token = number[1]
            index = (
                int(token)
                if token.isdecimal()
                else ("one", "two", "three", "four", "five", "six").index(token) + 1
            )
        elif len(ordinals) == 1 and len(text.split()) <= 5:
            index = ordinals[0]
        else:
            named = [
                option
                for option in self.options
                if text in {words(option.name), words(option.reference or "")}
            ]
            if not named:
                # "the Beta one" names a word that only one option has.
                wanted = set(text.split()) - _FILLER
                named = [
                    option
                    for option in self.options
                    if wanted and wanted <= set(words(option.name).split())
                ]
            return named[0] if len(named) == 1 else None
        return self.options[index - 1] if 0 < index <= len(self.options) else None


    def answer_like(self, message: str) -> bool:
        """A short reference that failed to resolve keeps the question open."""
        text = words(message)
        if self.action == "cart_model":
            return len(text.split()) <= 3 and any(c.isdigit() for c in text)
        return len(text.split()) <= 3 and bool(
            re.search(r"\d|\b(?:number|item|option|numero)\b", text)
            or product_ordinals(message)
        )


_FILLER = frozenset(
    "the one le la celui celle that this ce cet cette un une a an".split()
)


def new_task(message: str) -> bool:
    return message.strip().startswith("https://") or bool(
        re.match(
            r"^(?:find|search|show|look for|i need|i want|compare|stop|cancel|retry|checkout|what is in|cherche|trouve|montre|annule|أبحث|أريد)\b",
            words(message),
            re.I,
        )
    )
