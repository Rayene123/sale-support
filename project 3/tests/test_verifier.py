from datetime import datetime, timedelta, timezone

import pytest

from specialist_agent.benchmark import MODES, run_benchmark
from specialist_agent.contracts import Evidence, Offer, PageObservation, Requirements
from specialist_agent.fixture_demo import FIXTURES, PIONEER, ZENITH
from specialist_agent.researcher import DEFAULT_CATALOG
from specialist_agent.tunisianet import parse_page
from specialist_agent.tunisianet import listing_id
from specialist_agent.verifier import SSDVerifier

NOW = datetime(2026, 11, 26, 12, tzinfo=timezone.utc)
REQUIRED = Requirements(
    category="ssd",
    capacity_gb=1000,
    max_price_millimes=250_000,
    interface="NVMe",
    form_factor="M.2 2280",
)
MATCHING = {
    "capacity_gb": 1000,
    "price_millimes": 250_000,
    "interface": "NVMe",
    "form_factor": "M.2 2280",
    "in_stock": True,
}


def captured(fields, *, source="detail", url=ZENITH, at=NOW, token="capture"):
    return tuple(
        Evidence(
            id=f"{token}-{index}",
            field=field,
            value=value,
            excerpt=f"Captured {field}",
            source=source,
            url=url,
            captured_at=at,
            observation_id=token,
            owner_listing_id=listing_id(url),
            owner_region="fixture",
        )
        for index, (field, value) in enumerate(fields.items())
    )


def verify(
    evidence, *, recorded_at=NOW, token="capture", requirements=REQUIRED, url=ZENITH
):
    offer = Offer(
        listing_id="71003",
        url=url,
        title="Test SSD",
        evidence=evidence,
        detail_observation_id=token,
        detail_observed_at=recorded_at,
    )
    return {
        item.field: item
        for item in SSDVerifier(clock=lambda: NOW)(requirements, (offer,))
    }


def test_exact_budget_and_minimum_capacity_pass():
    findings = verify(captured(MATCHING | {"capacity_gb": 2000}))
    assert set(findings) == REQUIRED.required_fields()
    assert all(
        item.verdict == "pass" and item.evidence_ids for item in findings.values()
    )


@pytest.mark.parametrize(
    ("field", "value", "reason"),
    [
        ("price_millimes", 250_001, "over_budget"),
        ("capacity_gb", 999, "below_minimum_capacity"),
        ("interface", "SATA", "interface_mismatch"),
        ("form_factor", "M.2 2242", "form_factor_mismatch"),
        ("in_stock", False, "out_of_stock"),
    ],
)
def test_failed_constraints_have_their_own_reason(field, value, reason):
    finding = verify(captured(MATCHING | {field: value}))[field]
    assert (finding.verdict, finding.reason, finding.next_check) == (
        "fail",
        reason,
        None,
    )
    assert finding.evidence_ids


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("price_millimes", True),
        ("capacity_gb", "1000"),
        ("interface", "M.2"),
        ("form_factor", "2280"),
        ("in_stock", 1),
    ],
)
def test_malformed_values_are_unknown(field, value):
    finding = verify(captured(MATCHING | {field: value}))[field]
    assert (finding.verdict, finding.reason, finding.next_check) == (
        "unknown",
        "invalid_detail_value",
        "recheck",
    )


def test_exact_source_identity_can_never_be_inferred_from_offer_membership():
    different_product = captured(MATCHING, url=PIONEER)
    expected = verify(different_product)
    assert all(f.verdict == "unknown" and not f.evidence_ids for f in expected.values())
    wrong_offer_identity = verify(captured(MATCHING), url=PIONEER)
    assert {f.reason for f in wrong_offer_identity.values()} == {
        "invalid_listing_identity"
    }


def test_listing_evidence_can_request_details_but_cannot_confirm_a_match():
    cards = captured(MATCHING, source="listing", url=DEFAULT_CATALOG)
    findings = verify(cards, recorded_at=None, token=None)
    assert {f.verdict for f in findings.values()} == {"unknown"}
    assert {f.next_check for f in findings.values()} == {"detail"}


def test_detail_supersedes_card_and_missing_interface_stays_unknown():
    cards = captured(MATCHING, source="listing", url=DEFAULT_CATALOG, token="card")
    specs = {key: value for key, value in MATCHING.items() if key != "interface"}
    findings = verify(cards + captured(specs | {"in_stock": False}))
    assert findings["in_stock"].verdict == "fail"
    assert findings["in_stock"].evidence_ids == ("capture-3",)
    assert findings["interface"].reason == "missing_latest_detail_fact"
    assert findings["interface"].verdict == "unknown"


def test_same_snapshot_conflict_requests_a_recheck():
    evidence = captured(MATCHING)
    current_price = next(item for item in evidence if item.field == "price_millimes")
    conflict = current_price.model_copy(
        update={"id": "another-price", "value": 199_500}
    )
    finding = verify(evidence + (conflict,))["price_millimes"]
    assert finding.verdict == "unknown"
    assert finding.reason == "conflicting_detail_evidence"
    assert finding.next_check == "recheck"
    assert set(finding.evidence_ids) == {current_price.id, conflict.id}


def test_newer_card_conflict_cannot_override_a_detail_fact():
    earlier = NOW - timedelta(minutes=2)
    detail = captured(MATCHING, at=earlier)
    card = captured(
        {"in_stock": False}, source="listing", url=DEFAULT_CATALOG, token="card"
    )
    findings = verify(detail + card, recorded_at=earlier)
    assert findings["in_stock"].reason == "newer_card_conflict"
    assert findings["in_stock"].verdict == "unknown"
    assert findings["in_stock"].next_check == "recheck"
    assert findings["price_millimes"].verdict == "pass"


def test_ambiguous_detail_interface_is_not_replaced_by_a_title_hint():
    html = (FIXTURES / "zenith.html").read_text(encoding="utf-8")
    html = html.replace("Disque interne Zenith", "Disque interne NVMe Zenith")
    html = html.replace("Interface PCIe x4 NVMe", "Interface SATA ou NVMe")
    details = parse_page(
        PageObservation(
            case_id="test",
            revision=1,
            action_id="capture",
            url=ZENITH,
            html=html,
            captured_at=NOW,
        )
    )
    finding = SSDVerifier(clock=lambda: NOW)(REQUIRED, details.offers)
    (interface,) = (item for item in finding if item.field == "interface")
    assert interface.verdict == "unknown"
    assert interface.reason == "missing_latest_detail_fact"


def test_new_observation_id_invalidates_old_stock_even_at_the_same_time():
    old = captured(MATCHING, token="old")
    newer = captured({"price_millimes": 220_500}, token="new")
    findings = verify((*old, *newer), token="new")
    assert findings["price_millimes"].evidence_ids == ("new-0",)
    assert findings["in_stock"].reason == "missing_latest_detail_fact"
    assert not findings["in_stock"].evidence_ids


@pytest.mark.parametrize(
    ("age", "reason"),
    [
        (timedelta(minutes=15), "detail_verified"),
        (timedelta(minutes=15, microseconds=1), "stale_offer_evidence"),
        (timedelta(seconds=-1), "future_detail_capture"),
    ],
)
def test_freshness_boundary(age, reason):
    captured_at = NOW - age
    findings = verify(captured(MATCHING, at=captured_at), recorded_at=captured_at)
    assert findings["price_millimes"].reason == reason
    assert findings["in_stock"].reason == reason
    if age >= timedelta(0):
        assert findings["interface"].verdict == "pass"


def test_optional_requirements_are_not_manufactured():
    findings = verify(
        captured({"capacity_gb": 1000, "price_millimes": 250_000}),
        requirements=Requirements(
            category="ssd",
            capacity_gb=1000,
            max_price_millimes=250_000,
            require_in_stock=False,
        ),
    )
    assert set(findings) == {"capacity_gb", "price_millimes"}
    assert all(f.verdict == "pass" for f in findings.values())


def test_benchmark_checks_all_modes_and_preserves_each_scenario():
    results = run_benchmark()
    names = {case.scenario for case in results}
    by_scenario = {(case.scenario, case.mode): case for case in results}
    assert set(by_scenario) == {(name, mode) for name in names for mode in MODES}
    verified = [case for case in results if case.mode == "adaptive_verified"]
    assert all(case.correct for case in verified), [
        case for case in verified if not case.correct
    ]
    assert sum(case.false_matches + case.unsupported_claims for case in verified) == 0
    assert by_scenario["cheaper_mislabelled_interface", "adaptive"].false_matches == 1
    assert by_scenario["promising_candidate_out_of_order", "fixed_scan"].page_reads == 3
    assert by_scenario["promising_candidate_out_of_order", "adaptive"].page_reads == 2
    assert (
        "recheck_in_stock"
        in by_scenario[
            "stale_offer_refreshed_without_stock", "adaptive_verified"
        ].action_reasons
    )
    assert by_scenario["cancel_before_observation", "adaptive_verified"].page_reads == 0
