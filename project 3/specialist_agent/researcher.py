"""Choose a bounded catalog action from product evidence and previous reads."""

from collections import Counter
from urllib.parse import urlencode

from .contracts import (
    Offer,
    PageIntent,
    PageObservation,
    PageRead,
    PageRequest,
    Requirements,
    ResearchContext,
)
from .relevance import offer_identity, plausible_identity
from .verifier import check_requirement
from .tunisianet import (
    BASE_URL,
    CATALOG,
    SEARCH,
    SSD_CATEGORY,
    listing_id,
    page_target,
    parse_page,
)

DEFAULT_CATALOG = f"{BASE_URL}{SSD_CATEGORY}?order=product.price.asc"
RETRYABLE = {"timeout", "disconnected"}


def _targeted_query(requirements: Requirements, *, subject: bool = False) -> str:
    if requirements.category == "catalog":
        query = requirements.subject if subject else requirements.query
        if query:
            params = {"s": query}
            order = {"cheapest": "asc", "near_budget": "desc"}.get(requirements.ranking)
            if order:
                params["order"] = f"product.price.{order}"
            return f"{BASE_URL}{SEARCH}?{urlencode(params)}"
        return f"{BASE_URL}{CATALOG}"
    capacity = requirements.capacity_gb
    if capacity is None:
        size = ""
    elif capacity >= 1000 and capacity % 1000 == 0:
        size = f"{capacity // 1000} To"
    else:
        size = f"{capacity} Go"
    terms = " ".join(
        term for term in ("SSD interne", requirements.interface, size) if term
    )
    return f"{BASE_URL}{SEARCH}?{urlencode({'s': terms})}"


def _candidate_rank(offer: Offer, requirements: Requirements) -> tuple:
    # Card evidence suggests where to look. A field with conflicting values is a gap.
    evidence = {}
    for field in requirements.required_fields() | requirements.decision_fields():
        values = {item.value for item in offer.evidence if item.field == field}
        if len(values) == 1:
            evidence[field] = values.pop()
    if requirements.category == "catalog":
        relevance = offer_identity(requirements.subject or requirements.query, offer)
        price = next(
            (item.value for item in offer.evidence if item.field == "price_millimes"),
            None,
        )
        conflicts = sum(
            check_requirement(requirements, field, value)[0] is False
            for field, value in evidence.items()
        )
        return (
            conflicts + (0 if relevance else 1),
            False,
            -len(evidence),
            (-price if requirements.ranking == "near_budget" else price)
            if type(price) is int
            else 10**12,
            offer.listing_id,
        )
    comparisons = {
        "interface": requirements.interface is None
        or evidence.get("interface") == requirements.interface,
        "form_factor": requirements.form_factor is None
        or evidence.get("form_factor") == requirements.form_factor,
        "in_stock": not requirements.require_in_stock
        or evidence.get("in_stock") is True,
        "capacity_gb": (
            isinstance(evidence.get("capacity_gb"), int)
            and evidence["capacity_gb"] >= (requirements.capacity_gb or 0)
        ),
    }
    price = evidence.get("price_millimes")
    if isinstance(price, int) and requirements.max_price_millimes is not None:
        comparisons["price_millimes"] = price <= requirements.max_price_millimes
    conflicts = sum(
        not comparisons[field] for field in evidence if field in comparisons
    )
    return (
        conflicts,
        -len(evidence),
        price if isinstance(price, int) else 10**12,
        offer.listing_id,
    )


class TunisianetResearcher:
    """An agent policy over browser reads, with no network or model dependency."""

    def shortlist(self, context: ResearchContext) -> tuple[Offer, ...]:
        return tuple(
            sorted(
                (
                    offer
                    for offer in context.offers
                    if page_target(offer.url) == offer.url
                    and _candidate_rank(offer, context.requirements)[0] == 0
                ),
                key=lambda offer: _candidate_rank(offer, context.requirements),
            )
        )

    def choose(self, context: ResearchContext) -> PageIntent | None:
        attempts = [
            attempt for attempt in context.attempts if attempt.outcome != "superseded"
        ]
        visited = Counter(
            (attempt.request.operation, attempt.request.url) for attempt in attempts
        )
        browsed = {url for operation, url in visited if operation == "browse"}
        if attempts:
            last = attempts[-1]
            request = last.request
            if last.outcome == "blocked":
                return None
            if (
                last.outcome in RETRYABLE
                and visited[request.operation, request.url] == 1
            ):
                return PageIntent(
                    operation=request.operation,
                    url=request.url,
                    listing_id=request.listing_id,
                    reason=f"retry_{last.outcome}",
                )
        else:
            start = (
                page_target(context.start_url)
                if context.start_url
                else _targeted_query(context.requirements)
                if context.requirements.category == "catalog"
                else DEFAULT_CATALOG
            )
            if start is None:
                return None
            product_id = listing_id(start)
            return PageIntent(
                operation="inspect" if product_id else "browse",
                url=start,
                listing_id=product_id,
                reason="inspect_fresh_listing"
                if product_id
                and context.requirements.requested_field
                in {"price_millimes", "availability", "in_stock"}
                else "inspect_current_page"
                if context.start_url
                else "search_catalog"
                if context.requirements.category == "catalog"
                else "browse_ssds_by_price",
            )

        if context.start_url and listing_id(context.start_url):
            # An explicit product URL is a request to inspect that exact item.
            # It can recheck the same listing below if its facts conflict.
            if not any(finding.next_check == "recheck" for finding in context.findings):
                return None

        by_id = {offer.listing_id: offer for offer in context.offers}
        decisive_fields = (
            context.requirements.required_fields()
            | context.requirements.decision_fields()
            | {context.requirements.requested_field}
        )
        if context.requirements.category == "catalog":
            decisive_fields.add("price_millimes")
        rejected = {
            finding.listing_id
            for finding in context.findings
            if finding.verdict == "fail"
        }
        for finding in context.findings:
            if (
                finding.verdict == "unknown"
                and finding.next_check == "recheck"
                and finding.field in decisive_fields
                and finding.listing_id not in rejected
            ):
                offer = by_id.get(finding.listing_id)
                if (
                    offer
                    and page_target(offer.url) == offer.url
                    and ("recheck", offer.url) not in visited
                ):
                    return PageIntent(
                        operation="recheck",
                        url=offer.url,
                        listing_id=offer.listing_id,
                        reason=f"recheck_{finding.field}",
                    )

        inspected_ids = {
            attempt.request.listing_id or listing_id(attempt.request.url)
            for attempt in attempts
            if attempt.request.operation in {"inspect", "recheck"}
        }
        pending_offers = sorted(
            (
                offer
                for offer in context.offers
                if offer.listing_id not in inspected_ids
                and page_target(offer.url) == offer.url
            ),
            key=lambda offer: _candidate_rank(offer, context.requirements),
        )
        if (
            context.requirements.category == "catalog"
            and context.requirements.ranking == "value"
        ):
            inspected = sum(
                attempt.request.operation == "inspect" for attempt in attempts
            )
            if inspected == 1:
                # Inspect a different price tier before spending all reads on cheap lookalikes.
                pending_offers.sort(
                    key=lambda offer: (
                        _candidate_rank(offer, context.requirements)[0],
                        -max(
                            (
                                item.value
                                for item in offer.evidence
                                if item.field == "price_millimes"
                                and type(item.value) is int
                            ),
                            default=-1,
                        ),
                    )
                )
        for offer in pending_offers:
            if _candidate_rank(offer, context.requirements)[0]:
                break
            unresolved = sorted(
                {
                    finding.field
                    for finding in context.findings
                    if finding.listing_id == offer.listing_id
                    and finding.verdict == "unknown"
                }
            )
            reason = (
                "inspect_to_resolve_" + "_and_".join(unresolved)
                if unresolved
                else "verify_promising_offer"
            )
            return PageIntent(
                operation="inspect",
                url=offer.url,
                listing_id=offer.listing_id,
                reason=reason,
            )

        if context.start_url and listing_id(context.start_url):
            return None
        targeted = _targeted_query(context.requirements)
        if targeted not in browsed and (
            context.requirements.query or context.requirements.category == "ssd"
        ):
            return PageIntent(
                operation="browse", url=targeted, reason="refine_search_by_requirements"
            )
        subject = context.requirements.subject or context.requirements.query
        if (
            subject
            and context.requirements.category == "catalog"
            and not inspected_ids
            and not any(
                attempt.request.reason == "inspect_unresolved_identity"
                for attempt in attempts
            )
        ):
            unresolved = next(
                (
                    offer
                    for offer in pending_offers
                    if offer_identity(subject, offer) is None
                    and plausible_identity(subject, offer.title)
                ),
                None,
            )
            if unresolved:
                return PageIntent(
                    operation="inspect",
                    url=unresolved.url,
                    listing_id=unresolved.listing_id,
                    reason="inspect_unresolved_identity",
                )
        for url in reversed(context.next_pages):
            if page_target(url) == url and not listing_id(url) and url not in browsed:
                return PageIntent(
                    operation="browse", url=url, reason="explore_next_catalog_page"
                )
        if context.requirements.category == "catalog" and (
            context.requirements.subject
            and context.requirements.subject != context.requirements.query
            and not any(
                check.field == "product_title" and check.verdict == "pass"
                for check in context.findings
            )
        ):
            broad = _targeted_query(context.requirements, subject=True)
            if broad not in browsed:
                return PageIntent(
                    operation="browse", url=broad, reason="search_by_requested_product"
                )
        # A card can be wrong. Check its detail after exhausting the better leads.
        if context.requirements.category == "catalog":
            # Check price/spec conflicts after pagination, but never substitute a different product type.
            pending_offers = [
                offer
                for offer in pending_offers
                if offer_identity(
                    context.requirements.subject or context.requirements.query, offer
                )
                is not False
            ]
        if pending_offers:
            offer = pending_offers[0]
            return PageIntent(
                operation="inspect",
                url=offer.url,
                listing_id=offer.listing_id,
                reason="inspect_to_confirm_listing_conflict",
            )
        return None

    def read(self, request: PageRequest, observation: PageObservation) -> PageRead:
        result = parse_page(observation)
        if (
            request.listing_id
            and result.outcome == "parsed"
            and (
                len(result.offers) != 1
                or result.offers[0].listing_id != request.listing_id
            )
        ):
            return PageRead(outcome="unsupported_page")
        return result
