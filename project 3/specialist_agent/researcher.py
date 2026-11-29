"""Choose a bounded catalog action from product evidence and previous reads."""

from collections import Counter
from urllib.parse import parse_qsl, urlencode, urlsplit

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
            (
                -price
                if _seek_budget_value(requirements)
                or requirements.ranking == "near_budget"
                else price
            )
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


def _seek_budget_value(requirements: Requirements) -> bool:
    return (
        requirements.category == "catalog"
        and requirements.ranking == "value"
        and requirements.max_price_millimes is not None
    )


def _browse_scope(url: str) -> tuple:
    parts = urlsplit(url)
    query = tuple(
        sorted((key, value) for key, value in parse_qsl(parts.query) if key != "page")
    )
    return parts.path, query


def _next_budget_page(context: ResearchContext, attempts, browsed) -> str | None:
    # Reserve detail reads so catalog discovery cannot use up the whole run.
    requirements = context.requirements
    if not _seek_budget_value(requirements) or (context.remaining_reads or 0) <= 3:
        return None
    last_browse = next(
        (
            attempt.request.url
            for attempt in reversed(attempts)
            if attempt.request.operation == "browse" and attempt.outcome == "parsed"
        ),
        None,
    )
    if not last_browse or dict(parse_qsl(urlsplit(last_browse).query)).get(
        "order"
    ) not in {None, "product.price.asc"}:
        return None
    subject = requirements.subject or requirements.query
    prices = [
        item.value
        for offer in context.offers
        if offer_identity(subject, offer) is True
        for item in offer.evidence
        if item.source == "listing"
        and item.url == last_browse
        and item.field == "price_millimes"
        and type(item.value) is int
    ]
    if not prices or max(prices) >= requirements.max_price_millimes:
        return None
    scope = _browse_scope(last_browse)
    return next(
        (
            url
            for url in reversed(context.next_pages)
            if url not in browsed
            and page_target(url) == url
            and _browse_scope(url) == scope
        ),
        None,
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
        subject = context.requirements.subject or context.requirements.query
        catalog_search = subject and context.requirements.category == "catalog"
        can_discover = context.remaining_reads is None or context.remaining_reads > 1
        if catalog_search and not context.start_url and can_discover:
            # With a ceiling, prefer collecting a scoped price range before
            # inspecting individual cards from a broader search.
            budget_value = _seek_budget_value(context.requirements)
            query_only = all(urlsplit(url).path == SEARCH for url in browsed)
            if not any(
                _candidate_rank(offer, context.requirements)[0] == 0
                for offer in pending_offers
            ) or (budget_value and query_only):
                order = (
                    "product.price.asc"
                    if context.requirements.max_price_millimes is not None
                    or context.requirements.ranking == "cheapest"
                    else None
                )
                for url in context.category_pages:
                    target = url + ("?order=" + order if order else "")
                    if page_target(target) == target and target not in browsed:
                        return PageIntent(
                            operation="browse",
                            url=target,
                            reason="browse_retailer_category",
                        )

        if next_page := _next_budget_page(context, attempts, browsed):
            return PageIntent(
                operation="browse", url=next_page, reason="scout_budget_price_range"
            )

        if _seek_budget_value(context.requirements) and len(inspected_ids) == 1:
            # The first read checks a near-limit option. Give a lower price
            # tier a detail read too when one is available.
            pending_offers.sort(
                key=lambda offer: (
                    _candidate_rank(offer, context.requirements)[0],
                    min(
                        (
                            item.value
                            for item in offer.evidence
                            if item.field == "price_millimes"
                            and type(item.value) is int
                        ),
                        default=10**12,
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
        if catalog_search and (not inspected_ids or not can_discover):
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
