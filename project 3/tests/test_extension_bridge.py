import json
from datetime import datetime, timezone
from io import BytesIO
from types import SimpleNamespace

import pytest

from specialist_agent.cart import CHECKOUT_URL, CartReadError, parse_cart
from specialist_agent.fixture_demo import (
    DEMO_REQUIREMENTS,
    FIXTURES,
    PIONEER,
    SEARCH,
    ZENITH,
)
from specialist_agent.local_api import EXTENSION_ORIGIN, make_handler, open_bridge
from specialist_agent.researcher import DEFAULT_CATALOG


def live_shape(
    *, name="SSD example", qty=2, subtotal="1 198,000 DT", link=CHECKOUT_URL
):
    return f"""
    <section class="cart-grid">
      <div class="cart-overview js-cart">
        <ul class="cart-items"><li class="cart-item">
          <div class="product-line-info"><a class="label" href="{ZENITH}">{name}</a></div>
          <div class="product-line-info product-price"><div class="current-price"><span class="price">599,000 DT</span></div></div>
          <div class="product-line-actions"><input class="js-cart-line-product-quantity" value="{qty}">
            <span class="product-price"><strong>{subtotal}</strong></span></div>
        </li></ul>
      </div>
      <div id="cart-subtotal-products"><span class="value">{subtotal}</span></div>
      <div id="cart-subtotal-shipping"><span class="value">gratuit</span></div>
      <div class="cart-summary-totals"><div class="cart-total"><span class="value">{subtotal}</span></div></div>
      <div class="checkout"><a class="btn btn-primary" href="{link}">Commander</a></div>
    </section>"""


EMPTY_CART = """
<div class="cart-grid">
  <div class="cart-overview"><span class="no-items">Il n'y a plus d'articles dans votre panier</span></div>
  <div class="cart-summary-totals"><div class="cart-total"><span class="value">0,000 DT</span></div></div>
  <div class="checkout"><button disabled>Commander</button></div>
</div>"""


@pytest.fixture
def bridge():
    with open_bridge(":memory:") as current:
        yield current


def test_cart_reads_retailer_quantities_totals_and_checkout_link():
    cart = parse_cart(live_shape())
    (product,) = cart.items
    assert (product.name, product.url, product.quantity) == ("SSD example", ZENITH, 2)
    assert product.unit_price == "599,000 DT"
    assert cart.total == product.line_total == "1 198,000 DT"
    assert cart.delivery == "gratuit"
    assert cart.checkout_ready and cart.checkout_url == CHECKOUT_URL


@pytest.mark.parametrize(
    "link",
    [
        "https://example.org/commande",
        CHECKOUT_URL + "?confirm=1",
        "https://www.tunisianet.com.tn/panier?action=show",
    ],
)
def test_only_the_native_unmodified_checkout_link_is_accepted(link):
    assert not parse_cart(live_shape(link=link)).checkout_ready


def test_empty_cart_is_distinct_from_unreadable_markup():
    assert not parse_cart(EMPTY_CART).items
    with pytest.raises(CartReadError):
        parse_cart("<h1>Veuillez vous connecter</h1>")
    with pytest.raises(CartReadError):
        parse_cart(live_shape(qty=""))


def test_checkout_reconfirms_changed_cart_and_logs_actual_graph_steps(bridge):
    _, reviewed = bridge.dispatch("POST", "/v1/cart", {"html": live_shape()})
    assert reviewed["status"] == "review"
    path = "/v1/cart/" + reviewed["case_id"]
    changed_html = live_shape(qty=3, subtotal="1 797,000 DT")
    _, changed = bridge.dispatch(
        "POST",
        path + "/checkout",
        {"html": changed_html, "review_id": reviewed["review_id"]},
    )
    assert changed["status"] == "changed"
    assert changed["snapshot"]["items"][0]["quantity"] == 3
    with pytest.raises(CartReadError, match="Review"):
        bridge.dispatch(
            "POST",
            path + "/checkout",
            {"html": changed_html, "review_id": reviewed["review_id"]},
        )
    _, confirmed = bridge.dispatch(
        "POST",
        path + "/checkout",
        {"html": changed_html, "review_id": changed["review_id"]},
    )
    assert confirmed["status"] == "handoff"
    assert confirmed["snapshot"]["checkout_url"] == CHECKOUT_URL
    _, trace = bridge.dispatch("GET", path + "/trace", {})
    assert {"review", "wait_for_checkout", "recheck"} < set(trace["nodes"])
    assert {"cart_changed", "cart_unchanged"} <= {
        step["reason"] for step in trace["steps"]
    }
    assert trace["steps"][-1]["nodes"] == ["__end__"]
    assert "SSD example" not in json.dumps(trace)


def test_checkout_requires_an_available_cart_after_recheck(bridge):
    _, first = bridge.dispatch("POST", "/v1/cart", {"html": live_shape()})
    _, state = bridge.dispatch(
        "POST",
        f"/v1/cart/{first['case_id']}/checkout",
        {
            "html": EMPTY_CART,
            "review_id": first["review_id"],
        },
    )
    assert state["status"] == "empty"
    assert state["snapshot"]["checkout_url"] is None


def test_cart_review_and_checkout_pause_survive_reopening_bridge(tmp_path):
    database = str(tmp_path / "extension.sqlite3")
    with open_bridge(database) as original:
        _, reviewed = original.dispatch("POST", "/v1/cart", {"html": live_shape()})
    with open_bridge(database) as reopened:
        _, confirmed = reopened.dispatch(
            "POST",
            f"/v1/cart/{reviewed['case_id']}/checkout",
            {"html": live_shape(), "review_id": reviewed["review_id"]},
        )
    assert confirmed["status"] == "handoff"


def test_bridge_can_drive_real_research_and_return_graph_history(bridge):
    _, case = bridge.dispatch(
        "POST",
        "/v1/cases",
        {
            "requirements": DEMO_REQUIREMENTS.model_dump(mode="json"),
        },
    )
    path = "/v1/cases/" + case["case_id"]
    pages = {
        DEFAULT_CATALOG: "category.html",
        SEARCH: "search.html",
        PIONEER: "pioneer.html",
        ZENITH: "zenith.html",
    }
    while case["pending"]:
        request = case["pending"]
        _, case = bridge.dispatch(
            "POST",
            path + "/observe",
            {
                "case_id": case["case_id"],
                "action_id": request["action_id"],
                "revision": request["revision"],
                "url": request["url"],
                "captured_at": datetime.now(timezone.utc).isoformat(),
                "html": (FIXTURES / pages[request["url"]]).read_text(encoding="utf-8"),
            },
        )
    assert case["match_ids"] == ["71003"]
    _, trace = bridge.dispatch("GET", path + "/trace", {})
    assert any(
        edge["source"] == "verify" and edge["target"] == "step"
        for edge in trace["edges"]
    )
    assert any(
        step["reason"] == "refine_search_by_requirements" for step in trace["steps"]
    )
    _, response = bridge.dispatch("GET", path + "/response", {})
    assert response["source"] == "plain"
    assert ZENITH in response["text"]


def raw_http(bridge, headers, request="GET /v1/health"):
    handler = make_handler(bridge, "test-code")
    instance = handler.__new__(handler)
    instance.rfile = BytesIO(
        (
            request
            + " HTTP/1.1\r\n"
            + "".join(f"{key}: {value}\r\n" for key, value in headers.items())
            + "\r\n"
        ).encode()
    )
    instance.wfile = BytesIO()
    instance.server = SimpleNamespace(server_port=8767)
    instance.client_address = ("127.0.0.1", 60000)
    instance.handle_one_request()
    return instance.wfile.getvalue()


def test_loopback_bridge_requires_a_token_and_rejects_a_web_origin(bridge):
    host = {"Host": "127.0.0.1:8767"}
    assert b"401 Unauthorized" in raw_http(bridge, host)
    auth = host | {"Authorization": "Bearer test-code"}
    assert b"403 Forbidden" in raw_http(
        bridge, auth | {"Origin": "https://example.org"}
    )
    assert b"403 Forbidden" in raw_http(bridge, auth | {"Host": "example.org"})
    response = raw_http(bridge, auth | {"Origin": EXTENSION_ORIGIN})
    assert b"200 OK" in response and b'{"ready": true' in response


def test_pairing_is_automatic_and_limited_to_the_specialist_origin(bridge):
    host = {"Host": "127.0.0.1:8767"}
    for origin in (None, "https://example.org", "chrome-extension://" + "a" * 32):
        headers = host | ({"Origin": origin} if origin else {})
        denied = raw_http(bridge, headers, "POST /v1/pair")
        assert b"403 Forbidden" in denied and b"test-code" not in denied
    paired = raw_http(bridge, host | {"Origin": EXTENSION_ORIGIN}, "POST /v1/pair")
    assert b"200 OK" in paired and b'{"token": "test-code"}' in paired
    assert b"Access-Control-Allow-Origin: " + EXTENSION_ORIGIN.encode() in paired


def test_chat_starts_without_required_budget_and_keeps_followup_constraints(bridge):
    _, first = bridge.dispatch(
        "POST", "/v1/chat", {"message": "I need a 1 TB NVMe SSD, M.2 2280."}
    )
    first = first["case"]
    assert first["pending"]["kind"] == "page"
    assert first["requirements"]["max_price_millimes"] is None
    _, answer = bridge.dispatch(
        "POST", "/v1/chat", {"message": "Under 650 TND", "case_id": first["case_id"]}
    )
    after = answer["case"]
    assert after["case_id"] != first["case_id"]
    assert after["requirements"]["max_price_millimes"] == 650_000
    _, followup = bridge.dispatch(
        "POST",
        "/v1/chat",
        {
            "message": "Actually make it 2 TB and under 720.500 DT.",
            "case_id": after["case_id"],
        },
    )
    revised = followup["case"]
    assert revised["case_id"] != after["case_id"]
    assert revised["requirements"]["capacity_gb"] == 2000
    assert revised["requirements"]["max_price_millimes"] == 720_500
    assert revised["requirements"]["interface"] == "NVMe"
    assert revised["requirements"]["form_factor"] == "M.2 2280"


def test_chat_understands_french_and_supports_other_categories(bridge):
    _, result = bridge.dispatch(
        "POST",
        "/v1/chat",
        {
            "message": "Je veux un SSD SATA 500 Go à moins de 300 DT, en stock.",
        },
    )
    assert result["case"]["requirements"]["capacity_gb"] == 500
    assert result["case"]["requirements"]["max_price_millimes"] == 300_000
    assert result["case"]["requirements"]["interface"] == "SATA"
    _, laptop = bridge.dispatch(
        "POST", "/v1/chat", {"message": "Find a laptop under 700 TND"}
    )
    assert laptop["case"]["requirements"]["query"] == "pc portable"
    assert laptop["case"]["requirements"]["max_price_millimes"] == 700_000
    assert laptop["case"]["pending"]["kind"] == "page"
    _, cart = bridge.dispatch("POST", "/v1/chat", {"message": "What’s in my cart?"})
    assert cart["view"] == "cart"
