import json
from unittest.mock import Mock

import pytest

from specialist_agent.contracts import Clarification
from specialist_agent.fixture_demo import ZENITH, run_demo
from specialist_agent.response import (
    OllamaResponseWriter,
    ResponseStyle,
    render_response,
)


@pytest.fixture(scope="module")
def finished_case():
    return run_demo()


def test_plain_answer_uses_only_verified_offers_and_cited_facts(finished_case):
    reply = render_response(finished_case)
    assert reply.source == "plain"
    for text in ("229.500 TND", "1 TB", "NVMe", "M.2 2280", "in stock", ZENITH):
        assert text in reply.text
    assert "Pioneer" not in reply.text
    assert "179.900 TND" not in reply.text


def test_model_can_change_presentation_without_changing_case(finished_case):
    original = finished_case.model_dump()
    writer = Mock(
        return_value=ResponseStyle(
            opening="direct", emphasis="specs", details="compact"
        )
    )
    reply = render_response(finished_case, writer)
    writer.assert_called_once_with(
        {
            "outcome": "complete",
            "verified_match_count": 1,
            "available_details": ["price", "specs", "stock"],
        }
    )
    assert reply.source == "model"
    assert reply.text.startswith("1 verified match")
    assert reply.text.index("NVMe") < reply.text.index("229.500 TND")
    assert ZENITH in reply.text
    assert finished_case.model_dump() == original


def test_unreferenced_page_value_is_ignored(finished_case):
    offer = next(item for item in finished_case.offers if item.url == ZENITH)
    price = next(item for item in offer.evidence if item.field == "price_millimes")
    unsupported = price.model_copy(update={"id": "unreferenced", "value": 10_000})
    replaced = offer.model_copy(update={"evidence": (*offer.evidence, unsupported)})
    case = finished_case.model_copy(update={"offers": (replaced,)})
    reply = render_response(case)
    assert "229.500 TND" in reply.text
    assert "10.000 TND" not in reply.text


@pytest.mark.parametrize(
    "writer",
    [
        Mock(side_effect=TimeoutError),
        Mock(
            return_value={
                "opening": "direct",
                "emphasis": "specs",
                "details": "compact",
                "price": 1,
            }
        ),
    ],
)
def test_unavailable_or_invalid_model_falls_back(finished_case, writer):
    reply = render_response(finished_case, writer)
    assert reply.source == "fallback"
    assert reply.text == render_response(finished_case).text


def test_pending_question_and_cancellation_make_no_model_call(finished_case):
    writer = Mock()
    pending = Clarification(
        action_id="question",
        revision=1,
        field="capacity_gb",
        question="What capacity do you need, in GB?",
    )
    waiting = finished_case.model_copy(
        update={"status": "waiting_for_user", "pending": pending}
    )
    cancelled = finished_case.model_copy(update={"status": "cancelled"})
    assert render_response(waiting, writer).text == pending.question
    assert render_response(cancelled, writer).text == "The search was cancelled."
    writer.assert_not_called()


def test_inconclusive_answer_preserves_uncertainty(finished_case):
    case = finished_case.model_copy(
        update={
            "status": "inconclusive",
            "match_ids": (),
            "stop_reason": "page_budget_exhausted",
        }
    )
    assert (
        render_response(case).text
        == "I reached the search limit before confirming a match."
    )


def test_ollama_request_accepts_only_presentation_style(monkeypatch, finished_case):
    server = Mock()
    server.getresponse.return_value.status = 200
    server.getresponse.return_value.read.return_value = json.dumps(
        {
            "message": {
                "content": json.dumps(
                    {
                        "opening": "direct",
                        "emphasis": "stock",
                        "details": "sentences",
                    }
                )
            }
        }
    ).encode("utf-8")
    connect = Mock(return_value=server)
    monkeypatch.setattr("specialist_agent.response.HTTPConnection", connect)
    result = render_response(finished_case, OllamaResponseWriter("test-model"))
    connect.assert_called_once_with("127.0.0.1", 11434, timeout=20)
    server.close.assert_called_once()
    args, kwargs = server.request.call_args
    assert args == ("POST", "/api/chat")
    request = json.loads(kwargs["body"])
    assert "tools" not in request
    assert request["stream"] is False
    assert request["format"]["additionalProperties"] is False
    assert {message["role"] for message in request["messages"]} == {"user", "system"}
    assert "Zenith" not in request["messages"][1]["content"]
    assert result.source == "model"
    assert result.text.index("marked in stock") < result.text.index("229.500 TND")
