from datetime import datetime, timezone

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from specialist_agent.contracts import (
    Clarification,
    Evidence,
    Finding,
    Offer,
    PageIntent,
    PageObservation,
    PageRead,
    PageRequest,
    Requirements,
)
from specialist_agent.coordinator import Coordinator, open_coordinator

ROOT = "https://www.tunisianet.com.tn/"
TARGETS = (ROOT + "product/101", ROOT + "product/102")
REQUIREMENTS = Requirements(
    category="ssd",
    capacity_gb=1000,
    max_price_millimes=250_000,
    interface="NVMe",
    form_factor="M.2 2280",
)


class StubResearcher:
    def choose(self, context):
        used = {a.request.url for a in context.attempts if a.outcome != "superseded"}
        for url in TARGETS:
            if url not in used:
                reason = (
                    "initial_candidate"
                    if not context.findings
                    else "try_candidate_after_verification"
                )
                return PageIntent(operation="inspect", url=url, reason=reason)
        return None

    def read(self, request, observation):
        if observation.error:
            return PageRead(outcome=observation.error)
        listing_id = request.url.rsplit("/", 1)[-1]
        values = {
            "capacity_gb": 1000,
            "price_millimes": 220_000,
            "interface": observation.html,
            "form_factor": "M.2 2280",
            "in_stock": True,
        }
        evidence = tuple(
            Evidence(
                id=f"{listing_id}:{field}",
                field=field,
                value=value,
                excerpt=str(value),
                url=request.url,
                captured_at=observation.captured_at,
                source="detail",
            )
            for field, value in values.items()
        )
        return PageRead(
            outcome="parsed",
            offers=(
                Offer(
                    listing_id=listing_id,
                    title="Test SSD",
                    url=request.url,
                    evidence=evidence,
                ),
            ),
        )


def stub_verifier(requirements, offers):
    required = {
        "capacity_gb": requirements.capacity_gb,
        "interface": requirements.interface,
        "form_factor": requirements.form_factor,
        "in_stock": True,
    }
    findings = []
    for offer in offers:
        for item in offer.evidence:
            if item.field not in requirements.required_fields():
                continue
            passes = (
                item.value <= requirements.max_price_millimes
                if item.field == "price_millimes"
                else item.value == required[item.field]
            )
            findings.append(
                Finding(
                    listing_id=offer.listing_id,
                    field=item.field,
                    verdict="pass" if passes else "fail",
                    reason="fixture_check",
                    evidence_ids=(item.id,),
                )
            )
    return tuple(findings)


@pytest.fixture
def coordinator():
    return Coordinator(StubResearcher(), stub_verifier, InMemorySaver())


def reply(request, html="NVMe"):
    assert isinstance(request, PageRequest)
    return PageObservation(
        case_id=request.case_id,
        revision=request.revision,
        action_id=request.action_id,
        url=request.url,
        captured_at=datetime.now(timezone.utc),
        html=html,
    )


def test_immediate_success_and_identical_replay(coordinator):
    case = coordinator.start(REQUIREMENTS)
    assert case.status == "waiting_for_page"
    observation = reply(case.pending)
    done = coordinator.observe(observation)
    assert (done.status, done.match_ids, done.pages_scheduled) == (
        "complete",
        ("101",),
        1,
    )
    assert coordinator.observe(observation) == done
    with pytest.raises(ValueError, match="different observation"):
        coordinator.observe(observation.model_copy(update={"html": "SATA"}))


def test_verification_changes_next_action(coordinator):
    case = coordinator.start(REQUIREMENTS)
    alternate = coordinator.observe(reply(case.pending, "SATA"))
    assert alternate.pending.url == TARGETS[1]
    assert alternate.pending.reason == "try_candidate_after_verification"
    assert any(
        f.field == "interface" and f.verdict == "fail" for f in alternate.findings
    )
    done = coordinator.observe(reply(alternate.pending))
    assert done.match_ids == ("102",)
    assert [event.sequence for event in done.events] == list(
        range(1, len(done.events) + 1)
    )


def test_clarification_from_missing_budget(coordinator):
    request = REQUIREMENTS.model_copy(update={"max_price_millimes": None})
    case = coordinator.start(request)
    assert isinstance(case.pending, Clarification)
    assert case.pending.field == "max_price_millimes"
    assert case.pages_scheduled == 0
    with pytest.raises(ValueError):
        coordinator.answer(case.case_id, case.pending.action_id, -1)
    after = coordinator.answer(case.case_id, case.pending.action_id, 250_000)
    assert after.requirements == REQUIREMENTS
    assert coordinator.observe(reply(after.pending)).match_ids == ("101",)


def test_page_budget_and_cancellation(coordinator):
    case = coordinator.start(REQUIREMENTS, page_limit=1)
    done = coordinator.observe(reply(case.pending, "SATA"))
    assert (done.status, done.stop_reason) == ("inconclusive", "page_budget_exhausted")
    waiting = coordinator.start(REQUIREMENTS)
    cancelled = coordinator.cancel(waiting.case_id)
    assert (cancelled.status, cancelled.pending) == ("cancelled", None)
    with pytest.raises(ValueError, match="pending action"):
        coordinator.observe(reply(waiting.pending))


def test_edit_rejects_stale_reply_and_reuses_evidence(coordinator):
    original = coordinator.start(REQUIREMENTS)
    lower = REQUIREMENTS.model_copy(update={"max_price_millimes": 200_000})
    changed = coordinator.revise(original.case_id, lower, expected_revision=1)
    assert changed.revision == 2
    assert changed.pending.url == original.pending.url
    assert changed.pending.action_id != original.pending.action_id
    with pytest.raises(ValueError, match="stale"):
        coordinator.observe(reply(original.pending))
    with pytest.raises(ValueError, match="requested page"):
        coordinator.observe(
            reply(changed.pending).model_copy(update={"url": TARGETS[1]})
        )
    after_observation = coordinator.observe(reply(changed.pending))
    verified = coordinator.revise(original.case_id, REQUIREMENTS, expected_revision=2)
    assert verified.match_ids == ("101",)
    assert verified.offers == after_observation.offers
    assert verified.pages_scheduled == after_observation.pages_scheduled


def test_sqlite_resume_after_reopening_database(tmp_path):
    database = tmp_path / "case.sqlite3"
    with open_coordinator(database, StubResearcher(), stub_verifier) as first:
        case = first.start(REQUIREMENTS)
    with open_coordinator(database, StubResearcher(), stub_verifier) as second:
        assert second.get(case.case_id) == case
        done = second.observe(reply(case.pending))
        assert done.match_ids == ("101",)
    with open_coordinator(database, StubResearcher(), stub_verifier) as third:
        assert third.get(case.case_id) == done
