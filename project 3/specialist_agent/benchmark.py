"""Compare the three catalog research modes on the same offline scenarios."""

import argparse
import json
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import timedelta

from langgraph.checkpoint.memory import InMemorySaver

from .benchmark_cases import NOW, SEARCH, Scenario, Snapshot, scenarios
from .contracts import (
    CaseView,
    Finding,
    Offer,
    PageIntent,
    PageObservation,
    PageRequest,
    Requirements,
    ResearchContext,
)
from .coordinator import Coordinator
from .researcher import RETRYABLE, TunisianetResearcher
from .tunisianet import listing_id
from .verifier import CatalogVerifier, check_requirement

MODES = ("fixed_scan", "adaptive", "adaptive_verified")
_MODE_NAMES = {
    "fixed_scan": "Fixed scan",
    "adaptive": "Adaptive",
    "adaptive_verified": "Adaptive + verifier",
}


class FixedScan(TunisianetResearcher):
    """Inspect discovered candidates in page order, then follow catalog pages."""

    def choose(self, context: ResearchContext) -> PageIntent | None:
        if not context.attempts:
            return super().choose(context)
        last = context.attempts[-1]
        if last.outcome == "blocked":
            return None
        repeats = sum(
            a.request.url == last.request.url
            and a.request.operation == last.request.operation
            for a in context.attempts
        )
        if last.outcome in RETRYABLE and repeats == 1:
            return super().choose(context)
        inspected = {
            listing_id(a.request.url)
            for a in context.attempts
            if a.request.operation == "inspect"
        }
        for offer in context.offers:
            if offer.listing_id not in inspected:
                return PageIntent(
                    operation="inspect",
                    url=offer.url,
                    listing_id=offer.listing_id,
                    reason="fixed_listing_order",
                )
        browsed = {
            a.request.url for a in context.attempts if a.request.operation == "browse"
        }
        pages = context.next_pages
        if context.requirements.category == "ssd":
            pages = (*pages, SEARCH)
        for url in pages:
            if url not in browsed:
                return PageIntent(
                    operation="browse", url=url, reason="fixed_catalog_order"
                )
        return None


def research_only_checks(
    requirements: Requirements, offers: tuple[Offer, ...]
) -> tuple[Finding, ...]:
    """Baseline rules check values from cards or details without freshness checks."""
    findings = []
    for offer in offers:
        for field in sorted(requirements.required_fields()):
            candidates = [item for item in offer.evidence if item.field == field]
            if not candidates:
                continue
            rank = max(
                (item.captured_at, item.source == "detail") for item in candidates
            )
            latest = [
                item
                for item in candidates
                if (item.captured_at, item.source == "detail") == rank
            ]
            if len({item.value for item in latest}) != 1:
                continue
            passes, reason = check_requirement(requirements, field, latest[0].value)
            if passes is None:
                continue
            findings.append(
                Finding(
                    listing_id=offer.listing_id,
                    field=field,
                    verdict="pass" if passes else "fail",
                    reason="parsed_value_matches" if passes else reason,
                    evidence_ids=tuple(item.id for item in latest),
                )
            )
    return tuple(findings)


@dataclass(frozen=True)
class CaseResult:
    scenario: str
    mode: str
    correct: bool
    expected_reason: str
    actual_status: str
    actual_reason: str | None
    matches: tuple[str, ...]
    false_matches: int
    unsupported_claims: int
    justified_stop: bool
    page_reads: int
    action_reasons: tuple[str, ...]
    findings: tuple[str, ...]


def _score(
    case: CaseView, scenario: Scenario, mode: str, page_reads: int
) -> CaseResult:
    false_matches = 0
    unsupported = 0
    offers = {offer.listing_id: offer for offer in case.offers}
    by_field = {(item.listing_id, item.field): item for item in case.findings}
    unsupported_findings = []
    for sku in case.match_ids:
        expected = scenario.truth.get(sku, scenario.rejected_facts.get(sku, {}))
        offer = offers[sku]
        evidence = {item.id: item for item in offer.evidence}
        field_mismatch = sku not in scenario.truth
        for field in sorted(scenario.requirements.required_fields()):
            finding = by_field.get((sku, field))
            cited = (
                tuple(evidence[key] for key in finding.evidence_ids if key in evidence)
                if finding
                else ()
            )
            value = expected.get(field)
            agrees = bool(cited) and all(
                type(item.value) is type(value) and item.value == value
                for item in cited
            )
            detail_supported = agrees and all(
                item.source == "detail"
                and listing_id(item.url) == sku
                and (
                    offer.detail_observation_id is None
                    or item.observation_id == offer.detail_observation_id
                )
                and item.captured_at <= NOW
                and (
                    field not in {"in_stock", "price_millimes"}
                    or NOW - item.captured_at <= timedelta(minutes=15)
                )
                for item in cited
            )
            if not detail_supported:
                unsupported += 1
                explanation = (
                    "fixture value disagrees or is unknown"
                    if not agrees
                    else "missing current detail support"
                )
                unsupported_findings.append(
                    f"{sku}/{field}=unsupported ({explanation})"
                )
            field_mismatch |= not agrees
        false_matches += field_mismatch
    right_disposition = (case.status, case.stop_reason) == (
        scenario.expected_status,
        scenario.expected_reason,
    )
    expects_match = scenario.expected_reason == "verified_match"
    justified_stop = right_disposition and not expects_match and not case.match_ids
    return CaseResult(
        scenario=scenario.name,
        mode=mode,
        correct=right_disposition
        and bool(case.match_ids) == expects_match
        and unsupported == 0
        and false_matches == 0,
        expected_reason=scenario.expected_reason,
        actual_status=case.status,
        actual_reason=case.stop_reason,
        matches=case.match_ids,
        false_matches=false_matches,
        unsupported_claims=unsupported,
        justified_stop=justified_stop,
        page_reads=page_reads,
        action_reasons=tuple(
            event.reason for event in case.events if event.name == "page_requested"
        ),
        findings=tuple(
            f"{item.listing_id}/{item.field}={item.verdict} ({item.reason})"
            for item in case.findings
            if item.verdict != "pass"
        )
        + tuple(unsupported_findings),
    )


def run_case(scenario: Scenario, mode: str) -> CaseResult:
    if mode not in MODES:
        raise ValueError(f"Unsupported benchmark mode {mode}")
    researcher = FixedScan() if mode == "fixed_scan" else TunisianetResearcher()
    verifier = (
        CatalogVerifier(clock=lambda: NOW)
        if mode == "adaptive_verified"
        else research_only_checks
    )
    coordinator = Coordinator(researcher, verifier, InMemorySaver())
    case = coordinator.start(
        scenario.requirements,
        start_url=scenario.start_url,
        page_limit=scenario.page_limit,
    )
    used = Counter()
    if scenario.cancel:
        case = coordinator.cancel(case.case_id)
    while isinstance(request := case.pending, PageRequest):
        snapshots = scenario.pages.get(request.url, (Snapshot(error="unavailable"),))
        snapshot = snapshots[min(used[request.url], len(snapshots) - 1)]
        used[request.url] += 1
        case = coordinator.observe(
            PageObservation(
                case_id=request.case_id,
                action_id=request.action_id,
                revision=request.revision,
                url=request.url,
                captured_at=snapshot.captured_at,
                html=snapshot.html,
                error=snapshot.error,
            )
        )
    return _score(case, scenario, mode, sum(used.values()))


def run_benchmark() -> tuple[CaseResult, ...]:
    return tuple(run_case(scenario, mode) for scenario in scenarios() for mode in MODES)


def markdown_report(results: tuple[CaseResult, ...]) -> str:
    lines = [
        "# Project 3 rewrite · Person 3 benchmark",
        "",
        "The three modes receive identical saved catalog pages, case inputs, and page budgets. "
        "The scorer uses hand-written expected decisions and facts. An unsupported claim can have "
        "the right value without current product-detail evidence. A false match has at least one "
        "required fact that disagrees with the fixture or remains unknown.",
        "",
        "| Mode | Correct cases | False matches | Unsupported claims | Justified stops | Page reads |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for mode in MODES:
        rows = [row for row in results if row.mode == mode]
        lines.append(
            f"| {_MODE_NAMES[mode]} | {sum(r.correct for r in rows)}/{len(rows)} | "
            f"{sum(r.false_matches for r in rows)} | {sum(r.unsupported_claims for r in rows)} | "
            f"{sum(r.justified_stop for r in rows)} | {sum(r.page_reads for r in rows)} |"
        )
    lines.extend(
        [
            "",
            "The saved pages are fictional. Page counts include errors returned for attempted reads. "
            "The benchmark makes zero model calls and measures offline behavior.",
            "",
            "| Scenario | Expected outcome | Fixed scan | Adaptive | Adaptive + verifier |",
            "| --- | --- | --- | --- | --- |",
        ]
    )
    for name in dict.fromkeys(row.scenario for row in results):
        rows = [row for row in results if row.scenario == name]
        outcomes = " | ".join(
            ("Pass" if r.correct else "Fail") + f" ({r.page_reads} reads)" for r in rows
        )
        lines.append(
            f"| {name.replace('_', ' ')} | `{rows[0].expected_reason}` | {outcomes} |"
        )
    lines.extend(["", "## Failed cases", ""])
    for row in (item for item in results if not item.correct):
        findings = ", ".join(row.findings) or "No failed field verdict surfaced"
        lines.append(
            f"- **{_MODE_NAMES[row.mode]} · {row.scenario.replace('_', ' ')}.** "
            f"Expected `{row.expected_reason}`, observed `{row.actual_reason}`. "
            f"False matches {row.false_matches}, unsupported claims {row.unsupported_claims}. {findings}."
        )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print per-case data and action reasons as JSON",
    )
    args = parser.parse_args()
    results = run_benchmark()
    if args.json:
        print(json.dumps([asdict(row) for row in results], indent=2))
    else:
        print(markdown_report(results))
    return (
        0
        if all(row.correct for row in results if row.mode == "adaptive_verified")
        else 1
    )


if __name__ == "__main__":
    raise SystemExit(main())
