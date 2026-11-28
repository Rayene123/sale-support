"""Offline walkthrough of the coordinator, researcher, and independent verifier."""

from argparse import ArgumentParser
from datetime import datetime, timezone
from pathlib import Path

from .contracts import CaseView, PageObservation, PageRequest, Requirements
from .coordinator import open_coordinator
from .researcher import DEFAULT_CATALOG, TunisianetResearcher
from .response import OllamaResponseWriter, render_response
from .tunisianet import BASE_URL
from .verifier import SSDVerifier

FIXTURES = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "ssd"
PIONEER = f"{BASE_URL}/disques-ssd/71001-ssd-pioneer.html"
ZENITH = f"{BASE_URL}/disques-ssd/71003-ssd-zenith.html"
SEARCH = f"{BASE_URL}/recherche?s=SSD+interne+NVMe+1+To"
DEMO_REQUIREMENTS = Requirements(
    category="ssd",
    capacity_gb=1000,
    max_price_millimes=250_000,
    interface="NVMe",
    form_factor="M.2 2280",
)


def run_demo(*, direct: bool = False, database: str = ":memory:") -> CaseView:
    pages = {
        DEFAULT_CATALOG: "search.html" if direct else "category.html",
        SEARCH: "search.html",
        PIONEER: "pioneer.html",
        ZENITH: "zenith.html",
    }
    with open_coordinator(
        database, TunisianetResearcher(), SSDVerifier()
    ) as coordinator:
        case = coordinator.start(DEMO_REQUIREMENTS)
        while isinstance(request := case.pending, PageRequest):
            fixture = pages.get(request.url)
            observation = PageObservation(
                case_id=request.case_id,
                revision=request.revision,
                action_id=request.action_id,
                url=request.url,
                captured_at=datetime.now(timezone.utc),
                html=(FIXTURES / fixture).read_text(encoding="utf-8")
                if fixture
                else None,
                error=None if fixture else "unavailable",
            )
            case = coordinator.observe(observation)
    return case


def main() -> int:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument(
        "--direct",
        action="store_true",
        help="Use a catalog that suggests the match immediately",
    )
    parser.add_argument(
        "--database",
        default=":memory:",
        help="SQLite path for keeping the completed trace",
    )
    parser.add_argument(
        "--response-model",
        metavar="MODEL",
        help="Use an installed local Ollama model to phrase the finished result",
    )
    args = parser.parse_args()
    case = run_demo(direct=args.direct, database=args.database)
    for event in case.events:
        print(f"{event.sequence:02d} {event.name:<22} {event.reason}")
    for offer in case.offers:
        if offer.listing_id in case.match_ids:
            print(f"Match: {offer.title} ({offer.url})")
        for finding in case.findings:
            if finding.listing_id == offer.listing_id and finding.verdict == "fail":
                excerpt = next(
                    item.excerpt
                    for item in offer.evidence
                    if item.id in finding.evidence_ids
                )
                print(f"Rejected {offer.title} on {finding.field}: {excerpt}")
    print(f"Status: {case.status} | pages: {case.pages_scheduled}")
    writer = OllamaResponseWriter(args.response_model) if args.response_model else None
    response = render_response(case, writer)
    print(f"\nResponse ({response.source})\n{response.text}")
    return 0 if case.match_ids else 1


if __name__ == "__main__":
    raise SystemExit(main())
