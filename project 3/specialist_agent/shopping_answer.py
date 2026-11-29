"""Verified conversation answers and their product evidence."""

from datetime import datetime, timedelta, timezone

from .answer_language import say
from .attributes import attribute_verdict
from .response import _verified_values
from .verifier import DEFAULT_OFFER_MAX_AGE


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
            if current_decision and (
                case.requirements.required_fields()
                | case.requirements.decision_fields()
            ) & {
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
    preferences_met = []
    if products:
        first = products[0]["verified"]
        preferences_met = [
            preference.field
            for preference in requirements.preferences
            if preference.field in first
            and attribute_verdict(
                first[preference.field], preference.operator, preference.value
            )
            is True
        ]
    failures = {}
    for finding in case.findings:
        if finding.verdict != "pass":
            failures[finding.reason] = failures.get(finding.reason, 0) + 1
    return {
        "products": products,
        "decision": case.stop_reason,
        "expired_matches": expired_matches,
        "preferences_met": preferences_met,
        "use_case": requirements.use_case,
        "unresolved": requirements.unresolved,
        "checks": failures,
        "ranking": case.requirements.ranking,
        "budget_millimes": case.requirements.max_price_millimes,
    }


def project_cards(products):
    return [
        {
            "title": product["name"],
            "url": product["url"],
            "facts": product["facts"][:20],
        }
        for product in products
    ]


def format_budget(millimes: int, locale="en", *, precision=False) -> str:
    dinars, fraction = divmod(millimes, 1000)
    whole = f"{dinars:,}"
    point = "."
    if locale in {"fr", "ar", "tn"}:
        whole = whole.replace(",", "\u202f")
        point = ","
    return whole + (f"{point}{fraction:03d}" if fraction or precision else "") + " DT"


def field_label(field: str, locale="en") -> str:
    names = {
        "price_millimes": "price",
        "price_tnd": "price",
        "in_stock": "availability",
        "availability": "availability",
        "spec_warranty": "warranty",
    }
    if field in names:
        return say(locale, names[field])
    if field == "spec_memory":
        return "RAM"
    return field.removeprefix("spec_").replace("_", " ")


def display_value(product, field, locale="en"):
    values = product["verified"]
    if field in {"availability", "in_stock"}:
        if status := values.get("availability"):
            return say(locale, status)
        value = values.get("in_stock")
        return (
            None
            if value is None
            else say(locale, "in_stock" if value else "out_of_stock")
        )
    if field in {"price_millimes", "price_tnd"}:
        price = values.get("price_tnd")
        if price is not None:
            whole, fractional = price.split(".")
            return format_budget(
                int(whole) * 1000 + int(fractional), locale, precision=True
            )
        return None
    value = values.get(field)
    return str(value) if value is not None else None


def compare_products(products, field=None, locale="en"):
    if len(products) < 2:
        return say(locale, "need_two")
    first, second = products[:2]
    if field:
        checked = [display_value(option, field, locale) for option in (first, second)]
        label = field_label(field, locale)
        rows = [
            option["name"] + ": " + (value or say(locale, "unknown"))
            for option, value in zip((first, second), checked, strict=True)
        ]
        return f"{label.capitalize()} - " + "; ".join(rows) + "."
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
        a, b = display_value(first, key, locale), display_value(second, key, locale)
        if a and b and a != b:
            differences.append(
                f"{field_label(key, locale)}: {a} {say(locale, 'versus')} {b}"
            )
    return say(
        locale,
        "compare" if differences else "no_difference",
        first=first["name"],
        second=second["name"],
        details=", ".join(differences[:3]),
    )


def shopping_summary(facts, locale="en"):
    first, *alternatives = facts["products"]
    price = display_value(first, "price_tnd", locale)
    stock = display_value(first, "availability", locale)
    specifics = [value for value in (price, stock) if value]
    details = " (" + ", ".join(specifics) + ")" if specifics else ""
    rows = [say(locale, "pick", name=first["name"], details=details)]
    if facts["ranking"] == "cheapest" and price:
        rows.append(say(locale, "least"))
    elif (
        (
            facts["ranking"] == "near_budget"
            or facts["ranking"] == "value"
            and not facts.get("preferences_met")
        )
        and price
        and facts["budget_millimes"] is not None
    ):
        rows.append(
            say(
                locale,
                "near",
                price=price,
                budget=format_budget(facts["budget_millimes"], locale),
            )
        )
    elif fields := facts.get("preferences_met"):
        rows.append(
            say(
                locale,
                "preference",
                fields=", ".join(field_label(field, locale) for field in fields),
            )
        )
    if alternatives:
        rows.append(compare_products([first, alternatives[0]], locale=locale))
    if count := facts.get("checks", {}).get("over_budget"):
        rows.append(say(locale, "over_budget", count=count, s="s" if count > 1 else ""))
    if facts["decision"] == "partial_verified":
        rows.append(say(locale, "partial"))
    if facts.get("use_case"):
        rows.append(say(locale, "use_unknown", use=facts["use_case"]))
    if facts.get("unresolved"):
        rows.append(
            say(locale, "details_unknown", details=", ".join(facts["unresolved"]))
        )
    return " ".join(rows)


def empty_answer(case, locale="en"):
    if case.stop_reason == "requires_fresh_verification":
        return say(locale, "stale")
    if case.stop_reason == "objective_unresolved":
        return say(
            locale,
            "cheapest_unknown"
            if case.requirements.ranking == "cheapest"
            else "near_unknown",
        )
    if case.requirements.compatibility_target:
        return say(
            locale, "no_fit", reference=case.requirements.compatibility_target.reference
        )
    if (
        case.stop_reason == "no_matching_offer"
        and case.requirements.max_price_millimes is not None
    ):
        return say(
            locale,
            "no_budget_match",
            budget=format_budget(case.requirements.max_price_millimes, locale),
        )
    if locale == "en":
        from .response import render_response

        return render_response(case).text
    return say(locale, "inconclusive" if case.status == "inconclusive" else "no_match")
