"""The replay set itself: sample store, cart, scenario selection and general checks."""

import re

from specialist_agent import agent_check as check
from specialist_agent.cart import parse_cart


def _turn(reply, ids):
    cards = []
    for ident in ids:
        folder = next(f for _, _, f, item in check._items() if str(item[0]) == ident)
        cards.append({"url": f"{check.BASE_URL}/{folder}/{ident}-sample.html", "title": ident})
    return {"reply": reply, "answer": {"cards": cards}}


def test_every_scenario_has_a_unique_id_tags_and_a_known_follow():
    ids = [s["id"] for s in check.SCENARIOS]
    assert len(ids) == len(set(ids)) and len(ids) >= 30
    for scenario in check.SCENARIOS:
        assert scenario["tags"][0] in {"core", "broad"} and len(scenario["tags"]) >= 4
        assert scenario.get("follow_of") in (None, *ids)


def test_the_store_search_needs_every_word_and_finds_the_new_departments():
    page = check._page(f"{check.BASE_URL}/recherche?s=machine+laver")
    assert "1001-sample" in page and "Aucun produit" not in page
    assert "Aucun produit" in check._page(f"{check.BASE_URL}/recherche?s=rooteur")
    assert "2402-sample" in check._page(f"{check.BASE_URL}/recherche?s=routeur+wifi")


def test_each_general_scenario_has_a_product_that_fits():
    for scenario in check.SCENARIOS:
        checks = scenario["checks"]
        if getattr(checks, "__name__", "") != "checks" or not checks.__closure__:
            continue
        parts = next(c.cell_contents for c in checks.__closure__ if isinstance(c.cell_contents, tuple))
        for part in parts:
            items = check._department(part["dept"])
            fitting = part.get("ids") or {str(i[0]) for i in items if check._fits(i, part.get("budget"), part.get("must", []))}
            assert fitting, (scenario["id"], part)
            assert fitting <= {str(i[0]) for i in items}, (scenario["id"], part)


def test_the_cart_holds_its_products_and_adds_delivery():
    cart = parse_cart(check._cart_html([check.PHONE_ID, "1001"]))
    assert [line.name for line in cart.items][1].startswith("Machine à Laver Frontale Samsung 8kg")
    assert cart.total == "1 882,500 DT" and cart.delivery == "7,000 DT"
    # The core six read the same phone-only cart as before.
    assert parse_cart(check._cart_html([check.PHONE_ID])).total == "183,500 DT"


def test_selection_by_tag_brings_the_turns_a_follow_up_needs():
    chosen = [s["id"] for s in check.select(["n24"])]
    assert chosen == ["n13", "n24"]
    assert [s["id"] for s in check.select(["core"])] == ["1", "2", "3", "4", "5", "6", "7"]


def test_general_checks_pass_a_good_bundle_and_fail_a_bad_one():
    bundle = next(s for s in check.SCENARIOS if s["id"] == "n8")["checks"]
    good = dict(bundle(_turn("The Samsung 970 EVO Plus and the Corsair Vengeance, 838 DT together.", ["1701", "1802"]), [], {}))
    assert all(good.values()), good
    bad = dict(bundle(_turn("The Kingston A400 likely uses SATA.", ["1702"]), [], {}))
    assert not bad["part 1 (disques ssd) named a fitting product"]
    assert not bad["part 2 (memoire ram) named a fitting product"]
    assert not bad["picks together within 900 DT"] and not bad["no guessed specs"]


def test_a_clarifying_turn_must_ask_and_show_nothing():
    assert all(ok for _, ok in check.asks_back(_turn("What would you like to buy?", []), [], {}))
    assert not all(ok for _, ok in check.asks_back(_turn("Here is a laptop.", ["901"]), [], {}))


def test_the_total_is_named_with_delivery():
    assert check._total_named("Your cart total is now 1 882,500 DT with delivery.", [check.PHONE_ID, "1001"])
    assert not check._total_named("Your cart total is 176,500 DT.", [check.PHONE_ID, "1001"])
    assert re.search(r"\d", check._money(12.5))


def test_the_price_check_counts_only_true_bundle_sums_of_read_prices():
    from types import SimpleNamespace

    from specialist_agent.assistant import Assistant

    products = {"1701": {"title": "SSD", "price": "389 DT"}, "1802": {"title": "RAM", "price": "449 DT"}}
    values = {"products": products, "turn_seen": ["1701", "1802"], "amounts": [389_000, 449_000],
              "request": {"message": "an SSD and RAM"}, "memory": [], "events": [{"name": "model_planned"}]}
    assistant = Assistant(None, None, None)
    conversation = SimpleNamespace(
        graph=SimpleNamespace(get_state=lambda config: SimpleNamespace(values=values)),
        config=lambda turn_id: {},
        _allowed_amounts=assistant._allowed_amounts,
        assistant=assistant,
    )
    bridge = SimpleNamespace(conversation=conversation)

    def price_check(reply):
        turn = {"turn_id": "t", "reply": reply, "answer": {"source": "model", "cards": []}}
        return dict(check._common_checks(bridge, turn, "en")[0])["every price was read"]

    assert price_check("The SSD is 389 DT and the RAM 449 DT, 838 DT together.")
    assert not price_check("The SSD is 389 DT and the RAM 449 DT, 799 DT together.")
