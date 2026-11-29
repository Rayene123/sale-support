from io import BytesIO
import json
import struct
from datetime import datetime, timezone

import pytest

from specialist_agent.contracts import AttributeConstraint, PageObservation
from specialist_agent.language import Intent, LocalLanguage, WrittenReply
from specialist_agent.local_api import open_bridge
from specialist_agent.native_host import serve
from test_catalog import detail, observe
from test_extension_bridge import EMPTY_CART, live_shape


def start(bridge, message, **context):
    status, turn = bridge.dispatch("POST", "/v1/turn", {"message": message, **context})
    assert status == 200
    return turn


def resume(bridge, turn, kind, **payload):
    status, result = bridge.dispatch(
        "POST", f"/v1/turns/{turn['turn_id']}/resume", {"kind": kind, **payload}
    )
    assert status == 200
    return result


@pytest.mark.parametrize(
    "phrase,query,budget",
    [
        ("find me a laptop that is under 2000dt", "pc portable", 2_000_000),
        ("Find me a laptop that’s under two thousand dinars", "pc portable", 2_000_000),
        ("I want a phone under a thousand dinars", "smartphone", 1_000_000),
        ("I want a refrigerator for under 800 DT", "réfrigérateur", 800_000),
    ],
)
def test_ordinary_budget_requests_work_when_model_is_offline(phrase, query, budget):
    with open_bridge(":memory:") as bridge:
        turn = start(bridge, phrase)
        requirements = turn["case"]["requirements"]
        assert requirements["query"] == query
        assert requirements["max_price_millimes"] == budget
        assert requirements["attributes"] == []
        revised = start(
            bridge, "Make it fifteen hundred", case_id=turn["case"]["case_id"]
        )
        assert revised["case"]["requirements"]["max_price_millimes"] == 1_500_000
        assert revised["case"]["requirements"]["query"] == requirements["query"]


def test_cart_recommendations_read_live_cart_before_search_and_record_trace():
    phrase = "Find the cheapest in-stock black laptop bag for my cart item under 50 DT"

    class AccessoryLanguage:
        def interpret(self, message, context):
            return Intent(
                action="complements",
                query="sacoche pc portable",
                require_in_stock=True,
                attributes=(
                    AttributeConstraint(key="color", operator="eq", value="noir"),
                ),
                preferences=("cheapest",),
            )

    with open_bridge(":memory:", language=AccessoryLanguage()) as bridge:
        turn = start(bridge, phrase)
        assert turn["pending"] == "cart"
        result = resume(
            bridge, turn, "cart", html=live_shape(name="PC Portable Lenovo ThinkPad")
        )
        requirements = result["case"]["requirements"]
        assert requirements["query"] == "sacoche pc portable"
        assert requirements["require_in_stock"]
        assert requirements["max_price_millimes"] == 50000
        assert requirements["ranking"] == "cheapest"
        assert requirements["attributes"][0]["value"] == "noir"
        _, trace = bridge.dispatch("GET", f"/v1/turns/{turn['turn_id']}/trace", {})
        seen = [step["name"] for step in trace["timeline"]]
        assert (
            seen.index("cart_requested")
            < seen.index("cart_read")
            < seen.index("search_requested")
        )
        assert trace["catalog"]["steps"]


def test_empty_cart_and_greeting_have_distinct_turn_traces():
    with open_bridge(":memory:") as bridge:
        greeting = start(bridge, "hi")
        cart = start(bridge, "what is in my cart")
        assert greeting["reply"] and greeting["turn_id"] != cart["turn_id"]
        result = resume(bridge, cart, "cart", html=EMPTY_CART)
        assert "empty" in result["reply"]
        _, trace = bridge.dispatch("GET", f"/v1/turns/{cart['turn_id']}/trace", {})
        assert any(step["event"] == "replied" for step in trace["steps"])


class FakeLanguage:
    def interpret(self, message, context):
        return Intent(
            action="search",
            query="pc portable",
            max_price_millimes=2_000,
            soft_attributes=(
                AttributeConstraint(key="memory", operator="ge", value="16 GB"),
            ),
        )

    def write(self, language, facts, fallback):
        assert facts["products"][0]["name"] == "PC portable B"
        assert facts["products"][0]["verified"]["price_tnd"] == "650.000"
        return "I’d pick PC portable B because it has 16 GB of RAM.", "model"


def test_model_translation_is_budget_checked_and_reply_uses_ranked_verified_facts():
    with open_bridge(":memory:", language=FakeLanguage()) as bridge:
        turn = start(
            bridge, "Can I get a laptop for under 800 DT? 16 GB would be nice."
        )
        case = bridge.coordinator.get(turn["case"]["case_id"])
        assert case.requirements.max_price_millimes == 800_000
        a = "https://www.tunisianet.com.tn/pc-portable/101-a.html"
        b = "https://www.tunisianet.com.tn/pc-portable/102-b.html"
        listing = f'''<main><div id="js-product-list">
        <article data-id-product="101"><h2 class="product-title"><a href="{a}">PC portable A</a></h2></article>
        <article data-id-product="102"><h2 class="product-title"><a href="{b}">PC portable B</a></h2></article>
        </div></main>'''
        case = observe(bridge.coordinator, case.pending, listing)
        assert len(case.prefetch_urls) == 1
        pages = {
            a: detail(a, "PC portable A", "RAM", "8 Go", "550,000 DT"),
            b: detail(b, "PC portable B", "RAM", "16 Go", "650,000 DT"),
        }
        while case.pending:
            case = observe(bridge.coordinator, case.pending, pages[case.pending.url])
        assert case.match_ids == ("102", "101")
        reply = resume(bridge, turn, "case")
        assert "PC portable B" in reply["reply"] and "RAM" in reply["reply"]
        assert resume(bridge, turn, "case") == reply


def test_writer_drops_a_reply_with_an_invented_number(monkeypatch):
    language = LocalLanguage()
    monkeypatch.setattr(
        language, "_chat", lambda *args, **kwargs: WrittenReply(text="It costs 999 DT.")
    )
    assert language.write("en", {"price": 800}, "It costs 800 DT.") == (
        "It costs 800 DT.",
        "fallback",
    )


def test_native_session_can_exchange_multiple_frames_without_reopening_bridge():
    def frame(data):
        value = json.dumps(data).encode()
        return struct.pack("<I", len(value)) + value

    requests = [
        {"id": 1, "method": "GET", "path": "/v1/health"},
        {"id": 2, "method": "POST", "path": "/v1/turn", "body": {"message": "Hi"}},
    ]
    output = BytesIO()
    with open_bridge(":memory:") as bridge:
        serve(bridge, BytesIO(b"".join(map(frame, requests))), output, 500_000)
    output.seek(0)
    for number in (1, 2):
        result = json.loads(output.read(struct.unpack("<I", output.read(4))[0]))
        assert result["id"] == number and result["status"] == 200
    assert not output.read()


def test_timeout_after_a_verified_product_returns_partial_result():
    with open_bridge(":memory:") as bridge:
        turn = start(bridge, "Laptop under 800 DT")
        case = bridge.coordinator.get(turn["case"]["case_id"])
        a = "https://www.tunisianet.com.tn/pc-portable/201-a.html"
        b = "https://www.tunisianet.com.tn/pc-portable/202-b.html"
        listing = f"""<main><div id="js-product-list">
        <article data-id-product="201"><h2 class="product-title"><a href="{a}">PC portable A</a></h2></article>
        <article data-id-product="202"><h2 class="product-title"><a href="{b}">PC portable B</a></h2></article>
        </div></main>"""
        case = observe(bridge.coordinator, case.pending, listing)
        assert case.pending.url == a
        case = observe(
            bridge.coordinator, case.pending, detail(a, "PC portable A", "RAM", "8 Go")
        )
        while case.pending:
            pending = case.pending
            assert pending.url == b
            case = bridge.coordinator.observe(
                PageObservation(
                    case_id=case.case_id,
                    revision=case.revision,
                    action_id=pending.action_id,
                    url=b,
                    captured_at=datetime.now(timezone.utc),
                    error="timeout",
                )
            )
        assert case.stop_reason == "partial_verified"
        assert case.match_ids == ("201",)
        assert "couldn't finish" in resume(bridge, turn, "case")["reply"]


class EchoBudgetLanguage:
    def interpret(self, message, context):
        return Intent(action="search", query="laptop under two thousand dinars")

    def write(self, language, facts, fallback):
        return fallback, "fallback"


def test_model_echoed_budget_is_removed_before_search_and_verified():
    with open_bridge(":memory:", language=EchoBudgetLanguage()) as bridge:
        turn = start(bridge, "Find me a laptop that\u2019s under two thousand dinars")
        case = bridge.coordinator.get(turn["case"]["case_id"])
        assert case.pending.url.endswith("/recherche?s=pc+portable")
        assert case.requirements.max_price_millimes == 2_000_000
        product = "https://www.tunisianet.com.tn/pc-portable/301-test.html"
        listing = f"""<main><div id="js-product-list">
        <article data-id-product="301"><h2 class="product-title">
        <a href="{product}">PC portable Lenovo</a></h2></article></div></main>"""
        case = observe(bridge.coordinator, case.pending, listing)
        case = observe(
            bridge.coordinator,
            case.pending,
            detail(product, "PC portable Lenovo", "RAM", "8 Go", "1 699,000 DT"),
        )
        assert case.match_ids == ("301",)
        result = resume(bridge, turn, "case")
        assert "PC portable Lenovo" in result["reply"]
        _, trace = bridge.dispatch("GET", f"/v1/turns/{turn['turn_id']}/trace", {})
        edges = {(edge["source"], edge["target"]) for edge in trace["edges"]}
        assert {
            ("route", "collect"),
            ("collect", "reply"),
            ("reply", "__end__"),
        } <= edges
        assert any(
            "pc portable with a limit of 2,000 DT" in step["reason"]
            for step in trace["timeline"]
        )


def test_tunisianet_empty_results_are_reported_as_no_match():
    empty = """<main><section id="products"><section class="page-not-found">
        <h4>Sorry for the inconvenience.</h4>
        <p>Search again what you are looking for</p>
        <div class="search-widget"><form></form></div>
        </section></section></main>"""
    with open_bridge(":memory:") as bridge:
        turn = start(bridge, "Find a fridge under 100 DT")
        case = bridge.coordinator.get(turn["case"]["case_id"])
        case = observe(bridge.coordinator, case.pending, empty)
        assert case.stop_reason == "no_matching_offer"
        assert (
            "no matching listings within 100 DT"
            in resume(bridge, turn, "case")["reply"]
        )
