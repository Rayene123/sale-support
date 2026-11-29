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


def identity_verdict(
    query: str | None, title: str, references=(), brands=(), designations=()
) -> bool | None:
    """Confirm a primary designation, or leave weaker associations unresolved."""
    if not query:
        return True
    wanted = _tokens(query)
    if not wanted:
        return None
    reference_key = "".join(words(query).split())
    if any(char.isdigit() for char in reference_key) and any(
        reference_key == "".join(words(ref).split()) for ref in references
    ):
        return True

    bundle = r"\b(?:bundle|pack|lot|ensemble)\b"
    if (
        re.search(bundle, words(title)) or re.search(r"\s\+\s", title)
    ) and not re.search(bundle, words(query)):
        return None
    primary_title = _RELATED.split(words(title), maxsplit=1)[0]
    primary = _tokens(primary_title)
    wanted_type = product_type(query)
    compact = _compact(wanted_type, query)
    if compact and not _compact(wanted_type, primary_title):
        return False
    if compact:
        wanted = [
            token for token in wanted if token not in {"mini", "compact", "miniature"}
        ]
        if primary[:1] in (["mini"], ["compact"], ["miniature"]):
            primary = primary[1:]
    if not primary or not wanted:
        return None
    # Only a retailer-identified brand may precede the primary designation.
    brand = next(
        (
            prefix
            for name in brands
            if (prefix := _tokens(name)) and primary[: len(prefix)] == prefix
        ),
        None,
    )
    title_tokens = primary[len(brand) :] if brand else primary
    if brand and wanted[: len(brand)] == brand:
        wanted = wanted[len(brand) :]
    if not title_tokens or not wanted:
        return None
    head = title_tokens[0]
    # When the shopper names a reference it may be printed only in the details.
    lookup = len(wanted) <= 3 and bool(
        re.search(r"[a-z]\d|\d[a-z]", reference_key, re.I)
    )
    if head in (_TYPES | _PART_HEADS) and head != wanted[0] and wanted_type != head:
        return None if lookup else False
    if wanted[0] in _PART_HEADS and head == wanted[0]:
        return True if set(wanted) <= set(_tokens(title)) else None
    if wanted_type and wanted[0] == wanted_type and head == wanted_type:
        return True if set(wanted) <= set(title_tokens) else None
    if title_tokens[: len(wanted)] == wanted:
        return True
    if any(_tokens(value) == wanted for value in designations):
        return True
    return None


def product_matches(
    query: str | None, title: str, url: str = "", references=(), *, brands=()
) -> bool:
    return identity_verdict(query, title, references, brands) is True


def plausible_identity(subject: str, title: str) -> bool:
    wanted = _tokens(subject)
    return bool(
        set(wanted) & set(_tokens(title))
        or re.search(r"[a-z]\d|\d[a-z]", "".join(wanted), re.I)
    )


def offer_identity(
    query: str | None, offer: Offer, *, detail_only: bool = False
) -> bool | None:
    def values(field):
        return tuple(
            item.value
            for item in offer.evidence
            if item.field == field
            and isinstance(item.value, str)
            and item.owner_listing_id == offer.listing_id
            and item.owner_region
            and (
                not detail_only
                or (
                    item.source == "detail"
                    and item.captured_at == offer.detail_observed_at
                    and item.observation_id == offer.detail_observation_id
                )
            )
        )

    return identity_verdict(
        query,
        offer.title,
        values("spec_reference"),
        values("spec_brand"),
        values("spec_product_type"),
    )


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
