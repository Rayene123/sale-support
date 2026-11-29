"""Turn shopping messages into catalog queries and typed constraints."""

import re
from decimal import Decimal

from .attributes import key_for, words
from .contracts import AttributeConstraint, CaseView
from .money import AmbiguousBudget, budget_edit, extract_budget
from .request_merge import (
    RequestChange,
    STOCK,
    cleared_attribute,
    separate_context,
    stock_change,
)
from .tunisianet import listing_id, page_target

_NUMBER = r"\d{1,6}(?:[.,]\d{1,3})?"
_CART = re.compile(
    r"^(?:(?:what(?:['’]s| is)|show|check|see|open|review|affiche|ouvre|voir)\s+(?:me\s+)?(?:in\s+)?"
    r"(?:my|the|mon|le)\s+)?(?:cart|panier|basket)\s*[?.!]*$",
    re.I,
)
_PREFIX = re.compile(
    r"^(?:(?:(?:please|can you|could you)\s+)?(?:find(?: me)?(?: the best)?|(?:can|could) i (?:get|buy|find)|look(?:ing)? for|search(?: for)?|show me|i (?:need|want|am looking for)|i['’]m looking for|do you have|"
    r"أبحث عن|أريد|ابحث عن|نحب|je (?:veux|cherche|voudrais)|cherche(?:-moi)?|trouve(?:-moi)?|montre-moi)\s+)"
    r"(?:(?:a|an|some|the|un|une|des|du|le|la)\s+)?",
    re.I,
)
_REFINE = re.compile(
    r"^(?:actually\s+)?(?:make (?:it|that)|what about|how about|only|instead|plutôt|et si|seulement)\s+",
    re.I,
)
_URL = re.compile(r"https://[^\s<>]+", re.I)
_SSD = re.compile(r"\b(?:ssd|nvme)\b", re.I)
_CAPACITY = re.compile(rf"(?<![\d.,])({_NUMBER})\s*(tb|to|gb|go)\b", re.I)
_FORM = re.compile(r"\bm[.\s]*2\s*[- ]?\s*(2230|2242|2260|2280|22110)\b", re.I)
_EXPLICIT = re.compile(
    r"(?:\b(?:with|avec|where)\s+|[,;]\s*|^)"
    r"([^\W\d](?:(?!\b(?:with|avec|where)\b)[\w .'’/-]){0,55}?)\s*(>=|<=|>|<|=|:|≥|≤)\s*([^,;]+(?:,\d+[^,;]*)?)",
    re.I,
)
_OPERATOR = {
    ">=": "ge",
    "≥": "ge",
    "<=": "le",
    "≤": "le",
    ">": "gt",
    "<": "lt",
    "=": "eq",
    ":": "contains",
}
_QUICK_SPECS = (
    ("refresh_rate", r"hz"),
    ("power", r"kw|w"),
    ("volume", r"ml|litres?|l"),
    ("screen_size", r'pouces?|inches?|["″]|\'\''),
    ("memory", r"gb(?=\s+(?:of\s+)?ram\b)|go(?=\s+(?:de\s+)?ram\b)"),
)
_MIN = r"at least|min(?:imum)?|au moins"
_MAX = r"at most|up to|under|less than|moins de|au plus"
_TRANSLATIONS = {
    "غلاية(?: ماء)?": "bouilloire",
    "حاسوب محمول": "pc portable",
    "طابعة": "imprimante",
    "ثلاجة": "réfrigérateur",
    "monitors?": "écran",
    "laptop (?:bags?|backpacks?|sleeves?)": "sacoche pc portable",
    "laptop chargers?": "chargeur pc portable",
    "laptops?|ordinateurs? portables?|notebooks?": "pc portable",
    "gaming mouse|mouses?|mice": "souris",
    "tablets?": "tablette",
    "headsets?|earphones?|earbuds?": "écouteurs",
    "speakers?": "haut parleur",
    "air fryers?": "friteuse sans huile",
    "televisions?|tvs?": "téléviseur",
    "smart ?watch(?:es)?|watch(?:es)?": "montre connectée",
    "routers?": "routeur",
    "hard drives?|hard disks?": "disque dur",
    "usb (?:keys?|sticks?|drives?)|flash drives?": "clé usb",
    "power banks?": "power bank",
    "chargers?": "chargeur",
    "webcams?": "webcam",
    "microwaves?": "micro-ondes",
    "irons?": "fer à repasser",
    "hair dryers?": "sèche cheveux",
    "fans?": "ventilateur",
    "heaters?": "chauffage",
    "kettles?": "bouilloire",
    "blenders?": "blender",
    "cameras?": "caméra",
    "desktops?|desktop pcs?": "pc de bureau",
    "phones?|smartphones?": "smartphone",
    "refrigerators?|fridges?": "réfrigérateur",
    "coffee machines?|coffee makers?": "machine à café",
    "printers?": "imprimante",
    "keyboards?": "clavier",
    "washing machines?": "machine à laver",
    "vacuum cleaners?": "aspirateur",
    "headphones?": "casque",
    "gaming chairs?": "chaise gaming",
    "toys?": "jouet",
    "external": "externe",
    "internal": "interne",
}
_GREETING = re.compile(
    r"^(?:hi|hey|hello|salut|bonjour|thanks|merci|help|aide)\s*[!.?]*$", re.I
)
_FOLLOWUP = re.compile(
    r"^(?:(?:and|et)\s+)?(?:actually\b|make (?:it|that)\b|only\b|under\b|up to\b|at most\b|at least\b|"
    r"moins de\b|au moins\b|au plus\b|max\b|budget\b|in stock\b|en stock\b|include out of stock\b|\d)",
    re.I,
)


def split_budget(message: str) -> tuple[str, int | None]:
    """Compatibility view of the complete budget parser."""
    product, limits = extract_budget(message)
    return product, limits.get("max_price_millimes")


def _repair_search_prefix(text: str) -> str:
    if _PREFIX.match(text):
        return text
    # Only repair a transposed first verb in an otherwise recognizable request.
    match = re.match(
        r"([a-z]{4,12})(?=\s+(?:me|for|a|an|the|un|une|des)\s)", text, re.I
    )
    if not match:
        return text
    verb = match[1]
    for index in range(len(verb) - 1):
        corrected = (
            verb[:index]
            + verb[index + 1]
            + verb[index]
            + verb[index + 2 :]
            + text[match.end() :]
        )
        if _PREFIX.match(corrected):
            return corrected
    return text


def catalog_query(text: str) -> str:
    text = _PREFIX.sub("", _repair_search_prefix(text.strip()), count=1)
    text = re.sub(
        r"\b(?:on|sur|from|chez)\s+tunisianet\b|\bplease\b", " ", text, flags=re.I
    )
    text = re.sub(
        r"(?:\s+|^)(?:with|avec|and|et|for|pour|de|à|a|at|sous|max)\s*[.,;]*$",
        "",
        text.strip(),
        flags=re.I,
    )
    text = re.sub(r"^(?:(?:a|an|un|une)\s+)", "", text.strip(), flags=re.I)
    for phrase, localized in _TRANSLATIONS.items():
        text = re.sub(rf"\b(?:{phrase})\b", localized, text, flags=re.I)
    return " ".join(text.strip(" .,;?!").split())[:120].strip()


def _ssd_options(text: str, updates: dict) -> str:
    if capacity := _CAPACITY.search(text):
        size = Decimal(capacity[1].replace(",", ".")) * (
            1000 if capacity[2].lower() in {"tb", "to"} else 1
        )
        if size > 0 and size == size.to_integral_value():
            updates["capacity_gb"] = int(size)
            text = _CAPACITY.sub(" ", text, count=1)
    if re.search(r"\bany interface\b|\b(?:nvme or sata|sata or nvme)\b", text, re.I):
        updates["interface"] = None
        text = re.sub(
            r"\bany interface\b|\b(?:nvme or sata|sata or nvme)\b",
            " ",
            text,
            flags=re.I,
        )
    elif interface := re.search(r"\b(nvme|sata)\b", text, re.I):
        updates["interface"] = {"nvme": "NVMe", "sata": "SATA"}[interface[1].lower()]
        text = text[: interface.start()] + " " + text[interface.end() :]
    if form := _FORM.search(text):
        updates["form_factor"] = "M.2 " + form[1]
        text = _FORM.sub(" ", text, count=1)
    elif form := re.search(
        r'\b2[.,]5\s*(?:-?\s*(?:inches?|pouces?)\b|["″])', text, re.I
    ):
        updates["form_factor"] = "2.5-inch"
        text = text[: form.start()] + " " + text[form.end() :]
    elif re.search(r"\bany form factor\b", text, re.I):
        updates["form_factor"] = None
        text = re.sub(r"\bany form factor\b", " ", text, flags=re.I)
    return text


def parse_turn(
    message: str, previous: CaseView | None, start_url: str | None = None
) -> dict:
    """Return a reply, cart action, or search with explicit user constraints."""
    message = _repair_search_prefix(message.strip())
    if _CART.fullmatch(message) or re.fullmatch(
        r"(?:go to |open |continue to )?checkout[?.!]*", message, re.I
    ):
        return {"view": "cart", "reply": "I'll check your Tunisianet cart."}
    if previous and re.fullmatch(
        r"(?:why|explain)(?:\s+(?:this|that|the results?))?[?.!]*", message, re.I
    ):
        return {"explain": True}
    if _GREETING.fullmatch(message):
        return {
            "reply": "Tell me what you're looking for on Tunisianet, or paste a product link."
        }
    if match := _URL.search(message):
        start_url = page_target(match[0].rstrip(".,;!)"))
        if not start_url:
            return {"reply": "Use a Tunisianet product, category, or search link."}
        message = message[: match.start()] + " " + message[match.end() :]

    if (
        start_url
        and listing_id(start_url)
        and re.match(
            r"^(?:is|est|was|does|how much|what(?:['’]s| is)|quel(?:le)? est|combien)\b",
            message.strip(),
            re.I,
        )
        and not re.search(r"\b(?:a|an|un|une)\s+\w", message, re.I)
    ):
        message = ""
    updates = stock_change(message)
    ranking = re.compile(
        r"\b(?:cheapest|least expensive|lowest(?:-priced| price)|moins cher(?:e)?)\b",
        re.I,
    )
    if ranking.search(message):
        updates["ranking"] = "cheapest"
        message = ranking.sub(" ", message)
    near_ceiling = re.compile(
        r"\b(?:closest to (?:my |the )?budget|near (?:my|the) budget|proche du budget)\b",
        re.I,
    )
    if near_ceiling.search(message):
        updates["ranking"] = "near_budget"
        message = near_ceiling.sub(" ", message)
    base = previous.requirements if previous else None
    if base and (cleared := cleared_attribute(message)):
        return {
            "requirements": RequestChange(clear_attributes=(cleared,)).apply(base),
            "start_url": previous.start_url,
        }
    try:
        revised = (
            budget_edit(message, base.max_price_millimes)
            if base and not start_url
            else None
        )
        if revised is not None:
            change = RequestChange(
                max_price_millimes=revised, max_price_exclusive=False
            )
            return {
                "requirements": change.apply(base),
                "start_url": previous.start_url,
            }
        message, limits = extract_budget(message)
    except (AmbiguousBudget, ValueError):
        return {
            "reply": "What is your budget in DT? Please enter the amount in digits, such as 2000 DT."
        }
    message, context = separate_context(message) if not start_url else (message, {})
    updates.update(context)
    message = STOCK.sub(" ", message)
    updates.update(limits)
    if "max_price_millimes" in limits:
        updates.setdefault("max_price_exclusive", False)
    # An exact page and the question about that page are independent inputs.
    if start_url and listing_id(start_url):
        message = re.sub(
            r"^(?:is|est)(?:\s*-\s*ce\s+que)?\s+(?:(?:this|that|it|ceci|cela|cette?)\s+)?(?:(?:a|an|un|une)\s+)?",
            "",
            message.strip(),
            flags=re.I,
        )
        message = re.sub(
            r"^(?:inspect|check|show(?: me)?|look at)(?:\s+(?:this|the|current|page|tab|product|listing|link))*[?.!\s]*$",
            "",
            message.strip(),
            flags=re.I,
        )

    prefix = _PREFIX.match(message)
    edit = _REFINE.match(message)
    followup = bool(
        base
        and not start_url
        and not prefix
        and (edit or _FOLLOWUP.match(message) or not words(message))
    )
    text = message[(prefix or edit).end() :] if prefix or edit else message
    text = text.strip()
    attributes = []
    prior_query = (
        (base.query or ("SSD" if base.category == "ssd" else "")) if base else ""
    )
    if _SSD.search(text) or (followup and _SSD.search(prior_query)):
        text = _ssd_options(text, updates)
        if not words(text) and not followup and not start_url:
            text = "SSD"

    def explicit(match: re.Match) -> str:
        key = key_for(match[1])
        if key and len(key) <= 80:
            mode = _OPERATOR[match[2]]
            attributes.append(
                AttributeConstraint(
                    key=key, operator=mode, value=match[3].strip(" .?!")[:160]
                )
            )
            return " "
        return match[0]

    text = re.sub(
        r"\b(?:and|et)\s+(?=[^,;]{1,50}?(?:>=|<=|[≥≤=:]))", "; ", text, flags=re.I
    )
    text = _EXPLICIT.sub(explicit, text)
    for key, unit in _QUICK_SPECS:
        pattern = re.compile(
            rf"(?<![\w.,])(?:(?P<direction>{_MIN}|{_MAX})\s+)?(?P<amount>{_NUMBER})\s*(?P<unit>{unit})(?!\w|\s*/)"
            + (r"(?:\s+(?:of\s+|de\s+)?ram\b)" if key == "memory" else ""),
            re.I,
        )
        if match := pattern.search(text):
            direction = words(match["direction"] or "")
            operator = (
                "le"
                if direction in {"at most", "up to", "au plus"}
                else (
                    "lt"
                    if direction in {"under", "less than", "moins de"}
                    else "ge"
                    if direction or key in {"refresh_rate", "memory", "volume"}
                    else "number_eq"
                )
            )
            attributes.append(
                AttributeConstraint(
                    key=key,
                    operator=operator,
                    value=match["amount"] + " " + match["unit"],
                )
            )
            text = text[: match.start()] + " " + text[match.end() :]

    query = catalog_query(text)
    if followup and base:
        # Constraint-only turns keep the product. Explicitly naming a new product starts a fresh search.
        if not query or query.casefold() in {
            "actually",
            "and",
            "et",
            "make it",
            "make that",
        }:
            query = base.query
        elif (
            edit
            and words(edit[0]) in {"what about", "how about", "only", "seulement"}
            and base.query
            and not re.match(r"^(?:a|an|un|une|des)\s+", text, re.I)
            and query not in _TRANSLATIONS.values()
        ):
            if not words(base.query).endswith(words(query)):
                query = f"{base.query} {query}"[:120]
            else:
                query = base.query
        elif query != base.query:
            followup = False
    if followup and not query and not start_url and previous:
        start_url = previous.start_url
    if (not query or not words(query)) and not start_url:
        return {"reply": "What product should I look for on Tunisianet?"}

    values = updates | {"query": query or None}
    if not followup or query != base.query:
        values["subject"] = query or None
    if attributes:
        values["attributes"] = attributes
    try:
        requirements = RequestChange.model_validate(values).apply(
            base if followup else None
        )
    except ValueError:
        return {"reply": "Could you confirm your product requirements and price range?"}
    return {"requirements": requirements, "start_url": start_url}
