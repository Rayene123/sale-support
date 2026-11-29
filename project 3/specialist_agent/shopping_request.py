"""Shopping task parsing and budget scope for conversational requests."""

import re

from .attributes import key_for, words
from .chat import catalog_query, parse_turn
from .contracts import Requirements
from .language import Intent, normalize_budget_words
from .money import AmbiguousBudget, extract_budget
from .relevance import product_type
from .request_merge import RequestChange, cleared_attribute, stock_change


_CLAUSE = re.compile(
    r"\s+(?:and|et|or|ou)\s+(?=(?:(?:also(?: find)?|find(?: me)?|show(?: me)?)\s+)?(?:a|an|un|une)\s+)",
    re.I,
)
_COMPARE = re.compile(r"^\s*(?:compare|comparer|comparons)\s+", re.I)
_ALTERNATIVES = re.compile(r"\b(?:or|ou)\b", re.I)
_ORDINALS = {
    "first": 1,
    "second": 2,
    "third": 3,
    "fourth": 4,
    "fifth": 5,
    "sixth": 6,
    "premier": 1,
    "deuxieme": 2,
    "troisieme": 3,
    "quatrieme": 4,
    "cinquieme": 5,
    "sixieme": 6,
}


def product_ordinals(message: str) -> tuple[int, ...]:
    return tuple(
        dict.fromkeys(
            _ORDINALS[word] for word in words(message).split() if word in _ORDINALS
        )
    )


def comparison_request(message: str) -> bool:
    return bool(_COMPARE.match(message))


def requested_field(message: str) -> str | None:
    normalized = words(message)
    if re.search(
        r"\b(?:in stock|stock|available|availability|disponible|disponibilite)\b",
        normalized,
    ):
        return "availability"
    if re.search(r"\b(?:price|prix|cost|how much|combien)\b", normalized):
        return "price_millimes"
    if re.search(r"\b(?:warranty|garantie)\b", normalized):
        return "spec_warranty"
    if match := re.match(
        r"^(?:what is|whats|quel est|quelle est) (?:the |its |le |la )?(.+?)(?: of | for | de | du | on |$)",
        normalized,
    ):
        key = key_for(match[1])
        if key and len(key) <= 80:
            return "spec_" + key
    return None


def task(requirements: Requirements, url: str | None = None) -> dict:
    return {"requirements": requirements.model_dump(mode="json"), "url": url}


def multi_tasks(intent: Intent | None, message: str) -> list[dict]:
    if intent and intent.action not in {"search", "compare"}:
        return []
    compared = _COMPARE.match(message)
    clauses = (
        re.split(
            r"\s+(?:and|et|vs\.?|versus)\s+",
            message[compared.end() :],
            maxsplit=1,
            flags=re.I,
        )
        if compared
        else _CLAUSE.split(message)
    )
    if len(clauses) == 1 and not compared:
        for part in re.finditer(r"\s+(?:and|et|or|ou)\s+", message, re.I):
            before, after = message[: part.start()], message[part.end() :]
            if re.search(r"\b(?:between|entre)\b", before, re.I):
                continue
            _, first_budget = extract_budget(normalize_budget_words(before))
            _, second_budget = extract_budget(normalize_budget_words(after))
            if first_budget and second_budget and product_type(catalog_query(after)):
                clauses = [before, after]
                break
    if intent and intent.action in {"search", "compare"} and intent.items:
        result = []
        _, shared_budget = (
            extract_budget(normalize_budget_words(message))
            if len(clauses) == 1 and len(intent.items) == 1
            else ("", {})
        )
        for index, item in enumerate(intent.items):
            clause = (
                item.wording
                if item.wording and item.wording in message
                else clauses[index]
                if len(clauses) == len(intent.items)
                else None
            )
            if clause is None:
                raise AmbiguousBudget("model did not bind items to clauses")
            _, limits = extract_budget(normalize_budget_words(clause))
            req = merge_request(
                item,
                clause,
                limits=shared_budget | limits,
                local=parse_turn(normalize_budget_words(clause), None).get(
                    "requirements"
                ),
            )
            result.append(task(req))
        return bind_shared_budget(
            intent.alternatives or bool(_ALTERNATIVES.search(message)), result
        )
    if (
        len(clauses) < 2
        or compared
        and any(
            re.fullmatch(
                r"(?:the |le |la )?(?:"
                + "|".join(_ORDINALS)
                + r"|that one|this one|\d+)",
                words(clause),
            )
            for clause in clauses
        )
    ):
        return []
    if len(clauses) > 6:
        raise AmbiguousBudget("too many items")
    result = []
    for clause in clauses:
        parsed = parse_turn(normalize_budget_words(clause.strip()), None)
        if not parsed.get("requirements"):
            raise AmbiguousBudget("unresolved item")
        result.append(task(parsed["requirements"], parsed["start_url"]))
    return bind_shared_budget(bool(_ALTERNATIVES.search(message)), result)


def cart_product_request(message: str):
    # The cart names the target of the relation, never the product being bought.
    prefix = re.split(
        r"\s+(?:(?:that |qui )?(?:fits?|works? with|is compatible with|convient|est compatible avec)|"
        r"(?:for|pour)\s+(?:the item in |l['’]article de )?(?:my cart|the cart|mon panier))\b",
        message,
        maxsplit=1,
        flags=re.I,
    )
    return parse_turn(prefix[0], None).get("requirements") if len(prefix) == 2 else None


def merge_request(
    proposal, wording, *, limits=None, local=None, previous=None, extra=None
):
    """Ground model changes in the clause, then apply the common reducer."""
    changes = {}
    if proposal.query or getattr(proposal, "subject", None):
        retrieval, _ = extract_budget(
            normalize_budget_words(proposal.query or proposal.subject)
        )
        changes["query"] = catalog_query(retrieval) or None
        changes["subject"] = (
            catalog_query(getattr(proposal, "subject", None) or retrieval) or None
        )
    explicit = words(wording)
    translated = {
        "noir": "black",
        "blanc": "white",
        "bleu": "blue",
        "rouge": "red",
        "go": "gb",
        "to": "tb",
    }

    def grounded(attr):
        value = words(attr.value)
        alternate = " ".join(translated.get(word, word) for word in value.split())
        return bool(value) and any(
            f" {term} " in f" {explicit} " for term in (value, alternate)
        )

    attrs = tuple(attr for attr in proposal.attributes if grounded(attr))
    if local:
        changes.update(unresolved=local.unresolved)
        if local.use_case:
            changes["use_case"] = local.use_case
        explicit_keys = {value.key for value in local.attributes}
        attrs = (
            *local.attributes,
            *(attr for attr in attrs if attr.key not in explicit_keys),
        )
    if attrs:
        changes["attributes"] = attrs
    if prefs := tuple(attr for attr in proposal.soft_attributes if grounded(attr)):
        changes["preferences"] = prefs
    if proposal.use_case and (
        not changes.get("use_case")
        and (
            words(proposal.use_case) in explicit
            or re.search(r"\b(?:for|pour)\b", explicit)
        )
    ):
        changes["use_case"] = proposal.use_case
    rankings = getattr(proposal, "preferences", ())
    if local and local.ranking != "value":
        changes["ranking"] = local.ranking
    elif rankings and rankings[0] != "near_budget":
        if re.search(
            r"\b(?:cheap|cheapest|lowest|moins cher|least expensive)\b", explicit
        ):
            changes["ranking"] = rankings[0]
    changes.update(stock_change(wording))
    if cleared := cleared_attribute(wording):
        changes["clear_attributes"] = (cleared,)
    if getattr(proposal, "remove_budget", False) and re.search(
        r"\b(?:no|remove|ignore|without|sans|enleve)\b", explicit
    ):
        changes.update(
            min_price_millimes=None,
            max_price_millimes=None,
            min_price_exclusive=False,
            max_price_exclusive=False,
        )
    changes.update(limits or {})
    changes.update(extra or {})
    return RequestChange.model_validate(changes).apply(previous)


def bind_shared_budget(alternatives: bool, tasks: list[dict]) -> list[dict]:
    if len(tasks) <= 1:
        return tasks
    specs = [job["requirements"] for job in tasks]
    price_fields = (
        "min_price_millimes",
        "max_price_millimes",
        "min_price_exclusive",
        "max_price_exclusive",
    )
    bounded = [
        spec for spec in specs if any(spec[key] is not None for key in price_fields[:2])
    ]
    if len(bounded) != 1:
        return tasks
    if not alternatives:
        raise AmbiguousBudget("budget scope across products")
    for spec in specs:
        spec.update({key: bounded[0][key] for key in price_fields})
    return tasks
