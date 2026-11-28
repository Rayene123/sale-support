"""Check what a listing sells, using its primary title and exact reference."""

import re

from .attributes import words
from .contracts import Offer

# Aliases share a product identity in French/English. Unlisted types still use the
# primary-title rules below, so the search is not limited to these departments.
_ALIASES = (
    (
        r"pc portables?|ordinateurs? portables?|laptops?|notebooks?|chromebooks?",
        "laptop",
    ),
    (
        r"refrigerateurs?(?: congelateurs?)?|frigos?(?: bars?)?|mini ?bars?|fridges?|refrigerators?",
        "fridge",
    ),
    (r"fontaines?(?: d eau| eau)?|water dispensers?", "dispenser"),
    (r"ecrans?(?: (?:pc|gamer|gaming))?|moniteurs?|monitors?", "monitor"),
    (r"televiseurs?|televisions?|tvs?", "tv"),
    (
        r"telephones?(?: portables?| mobiles?)?|smartphones?|mobile phones?|cell phones?|iphones?",
        "smartphone",
    ),
    (r"machines? a laver|lave linges?|washing machines?|washers?", "washer"),
    (r"lave vaisselles?|dishwashers?", "dishwasher"),
    (r"machines? a cafe|cafetieres?|coffee makers?|coffee machines?", "coffeemaker"),
    (r"imprimantes?|printers?", "printer"),
    (r"aspirateurs?|vacuum cleaners?", "vacuum"),
    (r"climatiseurs?|air conditioners?", "airconditioner"),
    (r"velos?|bicycles?", "bicycle"),
)
_TYPES = {value for _, value in _ALIASES}
_ALIAS_PATTERN = re.compile(
    r"\b(?:"
    + "|".join(f"(?P<{label}>{pattern})" for pattern, label in _ALIASES)
    + r")\b"
)
_RELATED = re.compile(
    r"\b(?:compatible (?:avec|with)|concu(?:e)? pour|destine(?:e)? a|"
    r"pour|avec|with|for|fits?|incluant|including)\b"
)
_PART_HEADS = frozenset(
    "accessoire adaptateur alimentation batterie boitier cable capot cartouche chargeur "
    "clavier coque caddy filtre housse kit nappe piece protection sac sacoche support courroie joint module rechange rouleau tuyau "
    "toner adapter battery bracket cable case charger cover filter keyboard mount "
    "replacement protector stand belt hose gasket".split()
)
_IGNORED = frozenset(
    "a au aux d de des du en et l la le les un une the and tunisie tunisianet".split()
)


def _tokens(text: str) -> list[str]:
    text = _ALIAS_PATTERN.sub(lambda match: match.lastgroup, words(text))
    return [
        token[:-1] if len(token) >= 5 and token.endswith("s") else token
        for token in text.split()
        if token not in _IGNORED
    ]


def _phrase_in(phrase: list[str], text: list[str]) -> bool:
    return any(
        text[i : i + len(phrase)] == phrase for i in range(len(text) - len(phrase) + 1)
    )


def _type(tokens: list[str]) -> str | None:
    return next(
        (token for token in tokens if token in _TYPES or token in _PART_HEADS), None
    )


def product_type(query: str) -> str | None:
    return _type(_tokens(_RELATED.split(words(query), maxsplit=1)[0]))


def identity_verdict(query: str | None, title: str, references=()) -> bool | None:
    """Use primary product evidence. Weak or missing evidence is unresolved."""
    if not query:
        return True
    wanted = _tokens(query)
    if not wanted:
        return None
    reference_key = "".join(words(query).split())
    exact_ref_query = bool(
        re.fullmatch(r"[a-z0-9][a-z0-9 -]{3,30}", query, re.I)
        and re.search(r"[a-z]\d|\d[a-z]", query, re.I)
    )
    if any(char.isdigit() for char in reference_key):
        if any(reference_key == "".join(words(ref).split()) for ref in references):
            return True

    primary_title = _RELATED.split(words(title), maxsplit=1)[0]
    primary = _tokens(primary_title)
    if not primary:
        return None
    wanted_type, title_type = product_type(query), _type(primary)
    if wanted_type:
        if title_type and title_type != wanted_type:
            return False
        if not title_type:
            return None
        if title_type not in primary[:2]:
            return None
        if _compact(wanted_type, query):
            if not _compact(wanted_type, primary_title):
                return False
            wanted = [
                token
                for token in wanted
                if token not in {"mini", "compact", "miniature"}
            ]
        # Compatibility text may describe the target of an explicitly requested
        # accessory, but it cannot make the accessory into the target device.
        seen = _tokens(title) if wanted_type in _PART_HEADS else primary
        return True if set(wanted) <= set(seen) else None

    if primary[0] in _PART_HEADS and primary[0] not in wanted:
        return False
    if not set(wanted) <= set(primary):
        return None if exact_ref_query or not title_type else False
    if primary[0] in wanted or _phrase_in(wanted, primary[1 : 1 + len(wanted)]):
        return True
    if any(char.isdigit() for char in reference_key) and _phrase_in(wanted, primary):
        return True
    return None


def product_matches(
    query: str | None, title: str, url: str = "", references=()
) -> bool:
    # Preserve the public helper signature for archived call sites. A URL
    # category is a retrieval hint, never evidence of the primary product.
    return identity_verdict(query, title, references) is True


def offer_identity(
    query: str | None, offer: Offer, *, detail_only: bool = False
) -> bool | None:
    references = [
        item.value
        for item in offer.evidence
        if item.field == "spec_reference"
        and isinstance(item.value, str)
        and (
            not detail_only
            or item.source == "detail"
            and item.captured_at == offer.detail_observed_at
        )
    ]
    return identity_verdict(query, offer.title, references)


def offer_matches(
    query: str | None, offer: Offer, *, detail_only: bool = False
) -> bool:
    return offer_identity(query, offer, detail_only=detail_only) is True


def _compact(kind: str | None, text: str) -> bool:
    if kind not in {"fridge", "washer", "vacuum", "laptop", "tv"}:
        return False
    qualifiers = "mini|compact|miniature"
    if kind == "fridge":
        qualifiers += "|frigo bar|minibar|sous plan|table top"
    return bool(re.search(rf"\b(?:{qualifiers})\b", words(text)))


def compact_variant(query: str | None, title: str) -> bool:
    """Rank a visibly compact variant behind a standard product for broad searches."""
    if not query:
        return False
    kind = product_type(query)
    return not _compact(kind, query) and _compact(kind, title)
