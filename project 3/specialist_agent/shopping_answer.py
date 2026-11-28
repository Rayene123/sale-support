"""Verified conversation answers and their product evidence."""

from datetime import datetime, timedelta, timezone

from .attributes import attribute_verdict
from .response import _verified_values
from .verifier import DEFAULT_OFFER_MAX_AGE


_AVAILABILITY = {
    "in_stock": "in stock",
    "on_order": "available on order",
    "arriving": "listed as arriving",
    "unavailable": "unavailable",
}


def case_facts(case, *, current_decision=False):
    by_id = {offer.listing_id: offer for offer in case.offers}
    products = []
    expired_matches = 0
    for listing_id in case.match_ids:
        offer = by_id[listing_id]
        values = _verified_values(case, offer)
        values.pop("product_title", None)
        observed = offer.detail_observed_at
        fresh = (
            observed is not None
            and timedelta(0)
            <= datetime.now(timezone.utc) - observed
            <= DEFAULT_OFFER_MAX_AGE
        )
        if not fresh:
            if current_decision and case.requirements.required_fields() & {
                "price_millimes",
                "in_stock",
            }:
                expired_matches += 1
                continue
            for field in ("price_millimes", "in_stock", "availability"):
                values.pop(field, None)
        by_evidence = {item.id: item for item in offer.evidence}
        cards = []
        for finding in case.findings:
            if (
                finding.listing_id != listing_id
                or finding.verdict != "pass"
                or finding.field not in values
            ):
                continue
            evidence = next(
                (
                    by_evidence.get(key)
                    for key in finding.evidence_ids
                    if key in by_evidence
                ),
                None,
            )
            if evidence:
                cards.append(
                    evidence.model_dump(mode="json") | {"value": values[finding.field]}
                )
        if "price_millimes" in values:
            values["price_tnd"] = f"{values.pop('price_millimes') / 1000:.3f}"
        products.append(
            {
                "name": offer.title,
                "url": offer.url,
                "id": listing_id,
                "verified": values,
                "facts": cards,
                "fresh": fresh,
            }
        )
        if len(products) == 3:
            break
    requirements = case.requirements
    preference_matched = False
    reason = None
    if products:
        first = products[0]["verified"]
        preferences_met = [
            field_label(preference.field)
            for preference in requirements.preferences
            if preference.field in first
            and attribute_verdict(
                first[preference.field], preference.operator, preference.value
            )
            is True
        ]
        if preferences_met:
            preference_matched = True
            reason = "It meets your preference for " + ", ".join(preferences_met) + "."
        if requirements.ranking == "cheapest" and first.get("price_tnd"):
            reason = "It had the lowest price I verified."
        elif (
            requirements.ranking == "near_budget"
            and first.get("price_tnd")
            and requirements.max_price_millimes is not None
        ):
            reason = (
                "Its verified price is "
                + first["price_tnd"]
                + " DT against your "
                + format_budget(requirements.max_price_millimes)
                + " budget."
            )
    failures = {}
    for finding in case.findings:
        if finding.verdict != "pass":
            failures[finding.reason] = failures.get(finding.reason, 0) + 1
    return {
        "products": products,
        "decision": case.stop_reason,
        "expired_matches": expired_matches,
        "selection_reason": reason,
        "preference_matched": preference_matched,
        "use_case": requirements.use_case,
        "checks": failures,
        "ranking": case.requirements.ranking,
        "budget_millimes": case.requirements.max_price_millimes,
    }


def format_budget(millimes: int) -> str:
    dinars, fraction = divmod(millimes, 1000)
    return f"{dinars:,}" + (f".{fraction:03d}" if fraction else "") + " DT"


def field_label(field: str) -> str:
    return {
        "price_millimes": "price",
        "price_tnd": "price",
        "in_stock": "availability",
        "spec_memory": "RAM",
    }.get(field, field.removeprefix("spec_").replace("_", " "))


def display_value(product, field):
    values = product["verified"]
    if field in {"availability", "in_stock"}:
        status = _AVAILABILITY.get(values.get("availability"))
        if status is not None:
            return status
        value = values.get("in_stock")
        return None if value is None else ("in stock" if value else "out of stock")
    if field in {"price_millimes", "price_tnd"}:
        price = values.get("price_tnd")
        return f"{price} DT" if price else None
    value = values.get(field)
    return str(value) if value is not None else None


def compare_products(products, field=None):
    if len(products) < 2:
        return "I need two verified products to compare."
    first, second = products[:2]
    if field:
        checked = [display_value(option, field) for option in (first, second)]
        label = field_label(field)
        rows = [
            f"{option['name']}: {value or 'unverified'}"
            for option, value in zip((first, second), checked, strict=True)
        ]
        return f"{label.capitalize()} — " + "; ".join(rows) + "."
    fields = ["price_tnd", "availability"]
    fields.extend(
        sorted(
            key
            for key in first["verified"]
            if key.startswith("spec_") and key != "spec_reference"
        )
    )
    differences = []
    for key in fields:
        a, b = display_value(first, key), display_value(second, key)
        if a and b and a != b:
            differences.append(f"{field_label(key)}: {a} versus {b}")
    names = f"{first['name']} and {second['name']}"
    return (
        f"Comparing {names}, in that order: " + ", ".join(differences[:3]) + "."
        if differences
        else f"I couldn't verify a difference on shared facts for {names}."
    )


def shopping_summary(facts):
    first, *alternatives = facts["products"]
    price = display_value(first, "price_tnd")
    stock = display_value(first, "availability")
    text = f"I'd pick {first['name']} among the listings I verified"
    specifics = [value for value in (price, stock) if value]
    if specifics:
        text += " (" + ", ".join(specifics) + ")"
    text += "."
    if reason := facts.get("selection_reason"):
        text += " " + reason
    if alternatives:
        text += " " + compare_products([first, alternatives[0]])
    checks = facts.get("checks", {})
    if checks.get("over_budget"):
        count = checks["over_budget"]
        text += f" I ruled out {count} listing{'s' if count > 1 else ''} outside your price limit."
    if facts["decision"] == "partial_verified":
        text += " I couldn't finish checking all the other listings."
    if facts.get("use_case") and not facts.get("preference_matched"):
        text += (
            f" I couldn't verify suitability for {facts['use_case']} from the listing."
        )
    return text
