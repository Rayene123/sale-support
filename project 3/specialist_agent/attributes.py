"""Normalize labeled retailer facts and compare explicit product requirements."""

import re
import unicodedata
from decimal import Decimal

_ALIASES = {
    "refresh_rate": (
        "refresh rate",
        "taux de rafraichissement",
        "frequence de rafraichissement",
    ),
    "memory": ("ram", "memoire vive", "memoire ram", "memory"),
    "storage": ("stockage", "storage", "disque dur", "capacite de stockage"),
    "power": ("power", "puissance", "puissance electrique", "puissance d entree"),
    "pressure": ("pressure", "pression", "pression de la pompe"),
    "weight": ("weight", "poids"),
    "volume": ("volume", "volume net", "volume net total", "volume net totale"),
    "screen_size": (
        "screen size",
        "taille de l ecran",
        "diagonale de l ecran",
        "diagonale",
    ),
    "color": ("color", "colour", "couleur"),
    "brand": ("brand", "marque", "fabricant", "manufacturer"),
    "reference": ("reference", "sku", "ref", "model", "modele", "mpn"),
    "connectivity": ("connectivite", "connectivity", "ports", "connectique"),
    "compatibility": (
        "compatibilite",
        "compatible avec",
        "compatibility",
        "compatible with",
    ),
    "warranty": ("garantie", "warranty"),
}
_KEYS = {label: key for key, labels in _ALIASES.items() for label in labels}
_UNITS = {
    "hz": ("hz", 1),
    "khz": ("hz", 1000),
    "go": ("gb", 1),
    "gb": ("gb", 1),
    "to": ("gb", 1000),
    "tb": ("gb", 1000),
    "w": ("w", 1),
    "kw": ("w", 1000),
    "ml": ("l", "0.001"),
    "l": ("l", 1),
    "litre": ("l", 1),
    "litres": ("l", 1),
    "g": ("kg", "0.001"),
    "kg": ("kg", 1),
    "mm": ("mm", 1),
    "cm": ("mm", 10),
    "m": ("mm", 1000),
    "pouce": ("in", 1),
    "pouces": ("in", 1),
    "inch": ("in", 1),
    "inches": ("in", 1),
    '"': ("in", 1),
    "''": ("in", 1),
    "ms": ("ms", 1),
    "bar": ("bar", 1),
}
_NUMBER = r"\d+(?:[.,]\d+)?"
_QUANTITY = re.compile(
    rf"(?<![\w.,])({_NUMBER})\s*({'|'.join(map(re.escape, sorted(_UNITS, key=len, reverse=True)))})"
    r"(?!\w|\s*/)",
    re.I,
)


def words(text: str) -> str:
    folded = unicodedata.normalize("NFKD", text.casefold())
    text = "".join(char for char in folded if not unicodedata.combining(char))
    return " ".join(re.findall(r"[^\W_]+", text))


def key_for(label: str) -> str:
    normalized = words(label)
    return _KEYS.get(normalized, normalized.replace(" ", "_"))


def quantities(text: str) -> set[tuple[Decimal, str]]:
    return {
        (Decimal(number.replace(",", ".")) * Decimal(factor), unit)
        for number, raw_unit in _QUANTITY.findall(text)
        for unit, factor in (_UNITS[raw_unit.lower()],)
    }


def labeled_fact(snippet: str) -> tuple[str, str] | None:
    match = re.fullmatch(r"([^:：]{1,80})\s*[:：]\s*(.{1,240})", snippet)
    if match:
        key, value = key_for(match[1]), match[2].strip()
        if key and len(key) <= 80 and value:
            return key, value
    # The retailer sometimes prints a known label and its value without a colon.
    for width in (4, 3, 2, 1):
        parts = snippet.split(maxsplit=width)
        if len(parts) > width and (key := _KEYS.get(words(" ".join(parts[:width])))):
            if len(parts[width]) <= 240:
                return key, parts[width]
    return None


def attribute_verdict(actual: str, operator: str, target: str) -> bool | None:
    if operator == "contains":
        haystack, needle = words(actual), words(target)
        if not needle or f" {needle} " not in f" {haystack} ":
            return False
        # Explicit negative phrasing is insufficient to establish a positive feature.
        if re.search(r"\b(?:sans|without|no|not|non|aucun)\b", haystack):
            return None
        return True
    expected = quantities(target)
    if operator == "eq" and not expected:
        return words(actual) == words(target)
    if len(expected) == 1:
        threshold, unit = next(iter(expected))
        found = {value for value, dimension in quantities(actual) if dimension == unit}
    elif not expected and (
        match := re.fullmatch(rf"({_NUMBER})(?:\s*([^\d\s].*))?", target)
    ):
        # Compare an unfamiliar unit against the same unit on the listing.
        # This works for retailer labels such as ppm, tr/min, dB and years.
        threshold = Decimal(match[1].replace(",", "."))
        raw_unit = match[2]
        if raw_unit:
            pattern = rf"(?<![\w.,])({_NUMBER})\s*{re.escape(raw_unit)}(?![\w/])"
            found = {
                Decimal(value.replace(",", "."))
                for value in re.findall(pattern, actual, re.I)
            }
        else:
            found = (
                {Decimal(actual.replace(",", "."))}
                if re.fullmatch(_NUMBER, actual)
                else set()
            )
    else:
        return None
    if len(found) != 1:
        return None
    value = found.pop()
    return {
        "eq": value == threshold,
        "number_eq": value == threshold,
        "ge": value >= threshold,
        "le": value <= threshold,
        "gt": value > threshold,
        "lt": value < threshold,
    }[operator]
