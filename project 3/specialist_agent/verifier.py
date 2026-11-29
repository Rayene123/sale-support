"""Verify catalog constraints against the latest detail evidence for the exact listing."""

import re
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import get_args

from .attributes import attribute_verdict, quantities, words
from .contracts import (
    CaseView,
    Evidence,
    Finding,
    FormFactor,
    Interface,
    Offer,
    ProductField,
    Requirements,
)
from .relevance import identity_verdict
from .tunisianet import listing_id

DEFAULT_OFFER_MAX_AGE = timedelta(minutes=15)
_VOLATILE = {"price_millimes", "in_stock", "availability"}
_INTERFACES = frozenset(get_args(Interface))
_FORM_FACTORS = frozenset(get_args(FormFactor))


_identity_judge = None
_judgments: dict[tuple[str, str], bool | None] = {}


def set_identity_judge(judge) -> None:
    """Install a model that settles titles the rules leave unresolved.

    The judge sees only the shopper's product and the listing's own title and
    specs. It may confirm or reject an unresolved identity. It never overrides a
    rule verdict, and price, stock and specs are still checked by rules.
    """
    global _identity_judge
    _identity_judge = judge
    _judgments.clear()


def _judge(subject: str, title: str, specs: dict) -> bool | None:
    if _identity_judge is None or not subject:
        return None
    key = (subject.casefold(), title.casefold())
    if key not in _judgments:
        try:
            _judgments[key] = _identity_judge(subject, title, specs)
        except Exception:
            return None
        if len(_judgments) > 2000:
            _judgments.pop(next(iter(_judgments)))
    return _judgments[key]


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _valid_value(field: ProductField, value: object) -> bool:
    if field == "price_millimes":
        return type(value) is int and value >= 0
    if field == "capacity_gb":
        return type(value) is int and value > 0
    if field == "in_stock":
        return type(value) is bool
    if field == "availability":
        return value in ("in_stock", "on_order", "arriving", "unavailable")
    if field == "product_title" or field.startswith("spec_"):
        return isinstance(value, str) and bool(value.strip())
    allowed = _INTERFACES if field == "interface" else _FORM_FACTORS
    return isinstance(value, str) and value in allowed


def lists_exact_target(value: str, reference: str) -> bool:
    # Keep hyphens and variant suffixes significant. An exclusion or an
    # ambiguous explanatory phrase is insufficient to establish exact fit.
    if re.search(
        r"\b(?:not|no|except|excluding|exclus|sauf|sans|sauf pour|non|incompatible)\b",
        value,
        re.I,
    ):
        return False
    parts = re.split(r"\s*[,;/|]\s*", value.strip())
    prefix = r"(?:(?:compatible (?:avec|with)|fits?|models?|modèles?)\s*[: ]\s*)?"
    return any(
        re.fullmatch(prefix + re.escape(reference.strip()), part.strip(), re.I)
        for part in parts
    )


def check_requirement(
    requirements: Requirements,
    field: ProductField,
    value: int | str | bool,
    *,
    url: str = "",
    brands=(),
    designations=(),
) -> tuple[bool | None, str]:
    """Compare an already normalized value with the user's constraint."""
    if field == "product_title":
        parts = str(value).split("\n")
        result = identity_verdict(
            requirements.subject or requirements.query,
            parts[0],
            parts[1:],
            brands,
            designations,
        )
        return (
            result,
            "product_identity_unresolved"
            if result is None
            else "product_query_mismatch",
        )
    if field.startswith("spec_"):
        target = requirements.compatibility_target
        if (
            field == "spec_compatibility"
            and target
            and not lists_exact_target(str(value), target.reference)
        ):
            return None, "exact_compatibility_unverified"
        comparisons = [
            attribute_verdict(value, constraint.operator, constraint.value)
            for constraint in requirements.attributes
            if constraint.field == field
        ]
        if False in comparisons:
            return False, "attribute_mismatch"
        if None in comparisons:
            return None, "attribute_value_ambiguous"
        return True, "detail_verified"
    if field == "availability":
        return True, "detail_verified"
    if field == "price_millimes":
        low, high = requirements.min_price_millimes, requirements.max_price_millimes
        if low is not None and (
            value < low or (value == low and requirements.min_price_exclusive)
        ):
            return False, "below_budget"
        if high is not None and (
            value > high or (value == high and requirements.max_price_exclusive)
        ):
            return False, "over_budget"
        return True, "detail_verified"
    if field == "capacity_gb":
        return (
            requirements.capacity_gb is None or value >= requirements.capacity_gb,
            "below_minimum_capacity",
        )
    if field == "interface":
        return (
            requirements.interface is None or value == requirements.interface,
            "interface_mismatch",
        )
    if field == "form_factor":
        return (
            requirements.form_factor is None or value == requirements.form_factor,
            "form_factor_mismatch",
        )
    return not requirements.require_in_stock or value is True, "out_of_stock"


class CatalogVerifier:
    """Emit one structured finding per required field, without external calls."""

    def __init__(
        self,
        *,
        clock: Callable[[], datetime] = _utc_now,
        offer_max_age: timedelta = DEFAULT_OFFER_MAX_AGE,
    ) -> None:
        if offer_max_age <= timedelta(0):
            raise ValueError("The offer freshness window must be positive")
        self._clock = clock
        self._offer_max_age = offer_max_age

    def __call__(
        self, requirements: Requirements, offers: tuple[Offer, ...]
    ) -> tuple[Finding, ...]:
        now = self._clock()
        if now.utcoffset() is None:
            raise ValueError("The verifier clock must include a time zone")
        required = requirements.required_fields()
        findings = []
        for offer in offers:
            if listing_id(offer.url) != offer.listing_id:
                findings.extend(
                    Finding(
                        listing_id=offer.listing_id,
                        field=field,
                        verdict="unknown",
                        reason="invalid_listing_identity",
                    )
                    for field in sorted(required)
                )
                continue
            detail = tuple(
                item
                for item in offer.evidence
                if item.source == "detail"
                and listing_id(item.url) == offer.listing_id
                and item.owner_listing_id == offer.listing_id
                and item.owner_region
            )
            # Earlier saved cases can recover the timestamp from their evidence.
            latest = offer.detail_observed_at
            if latest is None and detail:
                latest = max(item.captured_at for item in detail)
            snapshot = tuple(
                item
                for item in detail
                if item.captured_at == latest
                and (
                    offer.detail_observation_id is None
                    or item.observation_id == offer.detail_observation_id
                )
            )
            fields = required | requirements.decision_fields()
            if requirements.requested_field:
                fields.add(requirements.requested_field)
            if requirements.category == "catalog":
                fields.update(
                    item.field
                    for item in snapshot
                    if item.field.startswith("spec_") or item.field in _VOLATILE
                )
            findings.extend(
                self._check(requirements, offer, field, snapshot, latest, now)
                for field in sorted(fields)
            )
        return tuple(findings)

    def _check(
        self,
        requirements: Requirements,
        offer: Offer,
        field: ProductField,
        snapshot: tuple[Evidence, ...],
        captured_at: datetime | None,
        now: datetime,
    ) -> Finding:
        bound = {"listing_id": offer.listing_id, "field": field}
        if requirements.category == "ssd" and (
            (field == "price_millimes" and requirements.max_price_millimes is None)
            or (field == "capacity_gb" and requirements.capacity_gb is None)
        ):
            return Finding(**bound, verdict="unknown", reason="missing_requirement")
        if captured_at is None:
            return Finding(
                **bound,
                verdict="unknown",
                reason="detail_required",
                next_check="detail",
            )
        current = tuple(item for item in snapshot if item.field == field)
        if field in requirements.decision_fields():
            current = tuple(item for item in current if item.price_basis == "listing")
        cited = tuple(dict.fromkeys(item.id for item in current))
        if captured_at > now:
            return Finding(
                **bound,
                verdict="unknown",
                reason="future_detail_capture",
                evidence_ids=cited,
                next_check="recheck",
            )
        if (
            field in _VOLATILE
            or field == "spec_compatibility"
            and requirements.compatibility_target
        ) and now - captured_at > self._offer_max_age:
            return Finding(
                **bound,
                verdict="unknown",
                reason="stale_offer_evidence",
                evidence_ids=cited,
                next_check="recheck",
            )
        if not current:
            return Finding(
                **bound, verdict="unknown", reason="missing_latest_detail_fact"
            )
        if any(not _valid_value(field, item.value) for item in current):
            return Finding(
                **bound,
                verdict="unknown",
                reason="invalid_detail_value",
                evidence_ids=cited,
                next_check="recheck",
            )
        # The same labeled fact may appear in the spec table and short description.
        is_numeric_check = any(
            item.field == field
            and item.operator in {"ge", "gt", "le", "lt", "number_eq"}
            for item in requirements.attributes
        )
        distinct = set()
        for item in current:
            value = item.value
            if field.startswith("spec_") and isinstance(value, str):
                numbers = quantities(value) if is_numeric_check else set()
                value = next(iter(numbers)) if len(numbers) == 1 else words(value)
            distinct.add(value)
        if len(distinct) > 1:
            return Finding(
                **bound,
                verdict="unknown",
                reason="conflicting_detail_evidence",
                evidence_ids=cited,
                next_check="recheck",
            )
        if field in _VOLATILE:
            disagreeing_cards = tuple(
                item.id
                for item in offer.evidence
                if item.source == "listing"
                and item.field == field
                and captured_at < item.captured_at <= now
                and _valid_value(field, item.value)
                and item.value != current[0].value
            )
            if disagreeing_cards:
                return Finding(
                    **bound,
                    verdict="unknown",
                    reason="newer_card_conflict",
                    evidence_ids=tuple(dict.fromkeys((*cited, *disagreeing_cards))),
                    next_check="recheck",
                )
        passes, failure_reason = check_requirement(
            requirements,
            field,
            current[0].value,
            url=offer.url,
            brands=tuple(
                item.value
                for item in snapshot
                if item.field == "spec_brand" and isinstance(item.value, str)
            ),
            designations=tuple(
                item.value
                for item in snapshot
                if item.field == "spec_product_type" and isinstance(item.value, str)
            ),
        )
        if passes is None and field == "product_title" and cited:
            judged = _judge(
                requirements.subject or requirements.query or "",
                str(current[0].value).split("\n")[0],
                {
                    item.field.removeprefix("spec_"): item.value
                    for item in snapshot
                    if item.field.startswith("spec_") and isinstance(item.value, str)
                },
            )
            if judged is not None:
                return Finding(
                    **bound,
                    verdict="pass" if judged else "fail",
                    reason="model_identity_judgment"
                    if judged
                    else "model_identity_mismatch",
                    evidence_ids=cited,
                )
        if passes is None:
            return Finding(
                **bound,
                verdict="unknown",
                reason=failure_reason,
                evidence_ids=cited,
            )
        return Finding(
            **bound,
            verdict="pass" if passes else "fail",
            reason="detail_verified" if passes else failure_reason,
            evidence_ids=cited,
            compatibility_target=requirements.compatibility_target
            if passes and field == "spec_compatibility"
            else None,
        )


def verified_case_view(case: CaseView) -> CaseView:
    """Project saved matches under current proof rules without rewriting history."""
    if not case.match_ids:
        return case
    candidates = tuple(
        offer for offer in case.offers if offer.listing_id in case.match_ids
    )
    current = CatalogVerifier()(case.requirements, candidates)
    required = case.requirements.required_fields() | case.requirements.decision_fields()
    shown = tuple(
        key
        for key in case.match_ids
        if required
        <= {f.field for f in current if f.listing_id == key and f.verdict == "pass"}
    )
    findings = (
        tuple(f for f in case.findings if f.listing_id not in case.match_ids) + current
    )
    updates = {"match_ids": shown, "findings": findings}
    if not shown and not case.pending and case.status == "complete":
        updates.update(status="inconclusive", stop_reason="requires_fresh_verification")
    elif len(shown) < len(case.match_ids) and case.status == "complete":
        updates["stop_reason"] = "partial_verified"
    return case.model_copy(update=updates)


# Import compatibility for the original SSD benchmark and fixtures.
SSDVerifier = CatalogVerifier
