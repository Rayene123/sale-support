"""Model-led research planning on top of the bounded catalog policy.

The local model chooses the next catalog action from a closed list of legal
actions built from the case evidence. It can also reformulate the search query.
The deterministic policy supplies the options and remains the fallback when the
model is unavailable, so the graph keeps working offline. The model never
reads pages itself and never decides what a page proves: the verifier does.
"""

from urllib.parse import urlencode

from .contracts import PageIntent, ResearchContext
from .relevance import offer_identity, plausible_identity
from .tunisianet import BASE_URL, SEARCH, listing_id, page_target

MAX_SEARCHES = 3


def _price(offer) -> int | None:
    return next(
        (
            item.value
            for item in offer.evidence
            if item.field == "price_millimes" and type(item.value) is int
        ),
        None,
    )


def _tnd(millimes: int | None) -> str | None:
    return None if millimes is None else f"{millimes / 1000:.3f} DT"


class AgentResearcher:
    """Let a local model pick among legal catalog actions, with rule fallback."""

    def __init__(self, policy, planner):
        self.policy = policy
        self.planner = planner

    def __getattr__(self, name):
        # shortlist(), read() and any other policy helper stay available.
        return getattr(self.policy, name)

    def read(self, request, observation):
        return self.policy.read(request, observation)

    def choose(self, context: ResearchContext) -> PageIntent | None:
        rule = self.policy.choose(context)
        if not self._should_plan(context, rule):
            return rule
        options = self._options(context, rule)
        if len(options) < 2:
            return rule
        payload = self._payload(context, options)
        decision = self.planner.plan(payload) if self.planner else None
        if decision is None or not 0 <= decision.choice < len(options):
            return rule
        kind, intent = options[decision.choice]
        rationale = " ".join((decision.rationale or "").split())[:200]
        if kind == "stop":
            return None
        if kind == "search":
            intent = self._search(context, decision.new_query)
            if intent is None:
                return rule
        reason = ("Agent: " + rationale) if rationale else intent.reason
        return intent.model_copy(update={"reason": reason[:300]})

    @staticmethod
    def _should_plan(context: ResearchContext, rule: PageIntent | None) -> bool:
        attempts = [a for a in context.attempts if a.outcome != "superseded"]
        if not attempts or context.requirements.category != "catalog":
            return False
        if context.start_url and listing_id(context.start_url):
            return False
        if rule is not None and (
            rule.operation == "recheck" or rule.reason.startswith("retry_")
        ):
            return False
        if attempts[-1].outcome == "blocked":
            return False
        return (context.remaining_reads or 0) >= 1

    def _verified(self, context: ResearchContext) -> set[str]:
        required = (
            context.requirements.required_fields()
            | context.requirements.decision_fields()
        )
        passed: dict[str, set[str]] = {}
        for finding in context.findings:
            if finding.verdict == "pass":
                passed.setdefault(finding.listing_id, set()).add(finding.field)
        return {key for key, fields in passed.items() if required <= fields}

    def _options(self, context: ResearchContext, rule: PageIntent | None):
        attempts = [a for a in context.attempts if a.outcome != "superseded"]
        visited = {(a.request.operation, a.request.url) for a in attempts}
        inspected = {
            a.request.listing_id or listing_id(a.request.url)
            for a in attempts
            if a.request.operation in {"inspect", "recheck"}
        }
        browsed = {url for operation, url in visited if operation == "browse"}
        subject = context.requirements.subject or context.requirements.query
        rejected = {f.listing_id for f in context.findings if f.verdict == "fail"}
        options: list[tuple[str, PageIntent | None]] = []
        seen: set[str] = set()

        def add(kind, intent):
            if intent is None or intent.url in seen:
                return
            if (intent.operation, intent.url) in visited:
                return
            seen.add(intent.url)
            options.append((kind, intent))

        if rule is not None:
            add("policy", rule)
        candidates = [
            offer
            for offer in context.offers
            if offer.listing_id not in inspected
            and offer.listing_id not in rejected
            and page_target(offer.url) == offer.url
            and offer_identity(subject, offer) is not False
            and (
                offer_identity(subject, offer) is True
                or plausible_identity(subject or "", offer.title)
            )
        ]
        candidates.sort(key=lambda offer: (_price(offer) is None, _price(offer) or 0))
        for offer in candidates[:6]:
            add(
                "inspect",
                PageIntent(
                    operation="inspect",
                    url=offer.url,
                    listing_id=offer.listing_id,
                    reason="agent_inspect_candidate",
                ),
            )
        for url in [*context.category_pages, *reversed(context.next_pages)][:6]:
            if page_target(url) == url and not listing_id(url) and url not in browsed:
                add(
                    "browse",
                    PageIntent(operation="browse", url=url, reason="agent_browse"),
                )
        searches = sum(1 for url in browsed if SEARCH in url)
        if searches < MAX_SEARCHES and (context.remaining_reads or 0) > 1:
            options.append(("search", None))
        if self._verified(context) or (context.remaining_reads or 0) <= 1:
            options.append(("stop", None))
        return options[:14]

    def _search(self, context: ResearchContext, query: str | None):
        query = " ".join((query or "").split())[:80]
        if not query:
            return None
        params = {"s": query}
        order = {"cheapest": "asc", "near_budget": "desc"}.get(
            context.requirements.ranking
        )
        if order:
            params["order"] = f"product.price.{order}"
        url = f"{BASE_URL}{SEARCH}?{urlencode(params)}"
        if page_target(url) != url:
            return None
        if any(
            a.request.url == url and a.outcome != "superseded" for a in context.attempts
        ):
            return None
        return PageIntent(operation="browse", url=url, reason="agent_new_search")

    def _payload(self, context: ResearchContext, options) -> dict:
        req = context.requirements
        verdicts: dict[str, dict[str, str]] = {}
        for finding in context.findings:
            verdicts.setdefault(finding.listing_id, {})[finding.field] = (
                finding.verdict
            )
        offers = [
            {
                "id": offer.listing_id,
                "title": offer.title,
                "listed_price": _tnd(_price(offer)),
                "checks": verdicts.get(offer.listing_id, {}),
            }
            for offer in context.offers[:15]
        ]
        described = []
        for index, (kind, intent) in enumerate(options):
            if kind == "search":
                text = "search: run a new catalog search with your own new_query"
            elif kind == "stop":
                text = "stop: answer the shopper with what is verified now"
            elif intent.operation == "inspect":
                title = next(
                    (o.title for o in context.offers if o.listing_id == intent.listing_id),
                    intent.url,
                )
                text = f"inspect product page: {title}"
            else:
                text = f"browse listing page: {intent.url.removeprefix(BASE_URL)}"
            if kind == "policy":
                text += " (default policy choice)"
            described.append({"option": index, "action": text})
        return {
            "shopper_request": {
                "product": req.subject or req.query,
                "search_query": req.query,
                "max_price": _tnd(req.max_price_millimes),
                "min_price": _tnd(req.min_price_millimes),
                "must_be_in_stock": req.require_in_stock,
                "required_specs": [
                    f"{a.key} {a.operator} {a.value}" for a in req.attributes
                ],
                "nice_to_have": [
                    f"{a.key} {a.operator} {a.value}" for a in req.preferences
                ],
                "ranking": req.ranking,
                "use_case": req.use_case,
            },
            "reads_left": context.remaining_reads,
            "pages_read": [
                {"action": a.request.operation, "url": a.request.url.removeprefix(BASE_URL), "outcome": a.outcome}
                for a in context.attempts
            ][-8:],
            "verified_matches": sorted(self._verified(context)),
            "offers_seen": offers,
            "options": described,
        }
