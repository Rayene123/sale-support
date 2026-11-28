"""Shopping task parsing and budget scope for conversational requests."""

import re

from .attributes import key_for, words
from .chat import catalog_query, parse_turn
from .contracts import Requirements
from .language import Intent, normalize_budget_words
from .money import AmbiguousBudget, extract_budget, mentions_budget
from .relevance import product_type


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
            _, limits = (
                extract_budget(normalize_budget_words(clause)) if clause else ("", {})
            )
            if clause is None and len(intent.items) > 1:
                raise AmbiguousBudget("model did not bind items to clauses")
            normalized_query, _ = extract_budget(
                normalize_budget_words(item.query or item.subject)
            )
            req = Requirements.model_validate(
                {
                    "subject": catalog_query(item.subject),
                    "query": catalog_query(normalized_query),
                    "min_price_millimes": item.min_price_millimes
                    if clause and mentions_budget(clause)
                    else None,
                    "max_price_millimes": item.max_price_millimes
                    if clause and mentions_budget(clause)
                    else None,
                    "attributes": item.attributes,
                    "preferences": item.soft_attributes,
                    "use_case": item.use_case,
                    "require_in_stock": bool(item.require_in_stock),
                    "ranking": item.ranking,
                }
                | shared_budget
                | limits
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


def bind_shared_budget(alternatives: bool, tasks: list[dict]) -> list[dict]:
    if len(tasks) <= 1:
        return tasks
    specs = [job["requirements"] for job in tasks]
    price_fields = ("min_price_millimes", "max_price_millimes", "max_price_exclusive")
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
