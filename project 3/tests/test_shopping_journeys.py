"""Public extension turn regressions, using replayable retailer pages."""

from datetime import datetime, timedelta

import pytest

from specialist_agent.language import Intent
from specialist_agent.local_api import open_bridge
from specialist_agent.tunisianet import BASE_URL

from test_catalog import detail, observe
from test_conversation import resume, start
from test_extension_bridge import live_shape
from test_relevance import listing


def finish(bridge, turn, products):
    case = bridge.coordinator.get(turn["case"]["case_id"])
    if case.pending.operation == "browse":
        case = observe(
            bridge.coordinator, case.pending, listing(*(data[0] for data in products))
        )
    while case.pending:
        _, product = next(data for data in products if data[0][1] == case.pending.url)
        case = observe(bridge.coordinator, case.pending, product)
    return resume(bridge, turn, "case", case_id=case.case_id)


def page(ident, category, name, price, label="Color", value="White"):
    url = f"{BASE_URL}/{category}/{ident}-fixture.html"
    return (str(ident), url, name), detail(url, name, label, value, price)


@pytest.mark.parametrize(
    "message,low,high",
    [
        ("Find a printer under 1,500 DT", None, 1_500_000),
        ("Find a printer between 300 and 500 DT", 300_000, 500_000),
        (
            "Find a printer between three hundred and five hundred dinars",
            300_000,
            500_000,
        ),
        ("Find a printer under two thousand five hundred dinars", None, 2_500_000),
        ("Find a printer under 2k DT", None, 2_000_000),
    ],
)
def test_price_constraints_survive_an_incorrect_model_budget(message, low, high):
    class Model:
        def interpret(self, message, context):
            return Intent(action="search", query="imprimante", max_price_millimes=1500)

    for model in (None, Model()):
        with open_bridge(":memory:", language=model) as bridge:
            req = start(bridge, message)["case"]["requirements"]
            assert req["query"] == "imprimante"
            assert req["min_price_millimes"] == low
            assert req["max_price_millimes"] == high


def test_ambiguous_amount_asks_instead_of_using_a_partial_number():
    with open_bridge(":memory:") as bridge:
        reply = start(bridge, "Find a phone under 2 million")
        assert "budget" in reply["reply"] and reply["pending"] is None


def test_held_out_product_and_each_budget_reach_the_same_turn_answer():
    umbrella = page(803, "jardin", "Parasol de jardin Atlas", "100 DT")
    helmet = page(804, "cyclisme", "Casque vélo City", "75 DT")
    with open_bridge(":memory:") as bridge:
        first = start(
            bridge,
            "Find a parasol de jardin under 180 DT and a casque vélo under 90 DT",
        )
        assert first["case"]["requirements"]["max_price_millimes"] == 180_000
        next_turn = finish(bridge, first, [umbrella])
        assert next_turn["turn_id"] == first["turn_id"]
        assert next_turn["case"]["requirements"]["max_price_millimes"] == 90_000
        assert (
            resume(bridge, first, "case", case_id=first["case"]["case_id"]) == next_turn
        )
        final = finish(bridge, next_turn, [helmet])
        assert [card["title"] for card in final["answer"]["cards"]] == [
            umbrella[0][2],
            helmet[0][2],
        ]
        assert all(card["title"] in final["reply"] for card in final["answer"]["cards"])
        _, trace = bridge.dispatch("GET", f"/v1/turns/{first['turn_id']}/trace", {})
        assert trace["catalog_runs"] == [
            first["case"]["case_id"],
            next_turn["case"]["case_id"],
        ]


def test_cheapest_search_checks_the_later_candidate_and_uses_the_same_card():
    products = [
        page(811, "maison", "Bouilloire Alto", "40 DT"),
        page(812, "maison", "Bouilloire Nord", "80 DT"),
        page(813, "maison", "Bouilloire Est", "20 DT"),
    ]
    with open_bridge(":memory:") as bridge:
        turn = start(bridge, "Find the cheapest bouilloire under 100 DT")
        answer = finish(bridge, turn, products)
        assert answer["answer"]["cards"][0]["title"] == "Bouilloire Est"
        assert "lowest price I verified" in answer["reply"]


def test_listing_identity_cannot_come_from_the_category_and_reference_can():
    display = page(821, "pc-portable", 'Afficheur LED 15.6"', "115 DT")
    laptop = page(
        822, "pc-portable", "PC Portable Atlas", "1 450 DT", "Référence", "AB123"
    )
    with open_bridge(":memory:") as bridge:
        turn = start(bridge, "Find a laptop under 2,000 DT")
        response = finish(bridge, turn, [display, laptop])
        assert [card["title"] for card in response["answer"]["cards"]] == [laptop[0][2]]
        turn = start(bridge, "Find AB123 under 2,000 DT")
        response = finish(bridge, turn, [laptop])
        assert response["answer"]["cards"][0]["title"] == laptop[0][2]


def test_current_stock_inspection_and_budget_refine_keep_the_parent_search():
    kettle = page(831, "maison", "Bouilloire Alto", "60 DT")
    with open_bridge(":memory:") as bridge:
        root = start(bridge, "Find a bouilloire under 100 DT")
        finish(bridge, root, [kettle])
        checked = start(
            bridge,
            "Is that one still in stock?",
            prior_turn_id=root["turn_id"],
            case_id=root["case"]["case_id"],
        )
        assert checked["case"]["pending"]["reason"] == "inspect_fresh_listing"
        stock = kettle[1].replace(
            '<link itemprop="availability" href="https://schema.org/InStock">',
            '<span id="product-availability">Sur commande</span>',
        )
        response = finish(bridge, checked, [(kettle[0], stock)])
        assert "available on order" in response["reply"]
        refined = start(
            bridge,
            "Make it 90 DT",
            prior_turn_id=checked["turn_id"],
            case_id=checked["case"]["case_id"],
        )
        assert refined["case"]["pending"]["operation"] == "browse"
        assert refined["case"]["requirements"]["query"] == "bouilloire"
        assert refined["case"]["requirements"]["max_price_millimes"] == 90_000


def test_related_products_cannot_supply_primary_stock():
    kettle, markup = page(841, "maison", "Bouilloire Alto", "60 DT")
    markup = markup.replace(
        '<link itemprop="availability" href="https://schema.org/InStock">', ""
    ).replace(
        "</main>",
        '<div itemtype="https://schema.org/Product"><link itemprop="availability" '
        'href="https://schema.org/InStock"></div></main>',
    )
    with open_bridge(":memory:") as bridge:
        turn = start(bridge, f"Is this in stock? {kettle[1]}")
        answer = finish(bridge, turn, [(kettle, markup)])
        assert "couldn't verify the current availability" in answer["reply"]
        assert not any(
            fact["field"] in {"in_stock", "availability"}
            for card in answer["answer"]["cards"]
            for fact in card["facts"]
        )


def test_comparison_uses_the_requested_field_without_reusing_stale_price(monkeypatch):
    from specialist_agent import shopping_answer

    products = [
        page(851, "maison", "Bouilloire Alto", "60 DT"),
        page(852, "maison", "Bouilloire Nord", "80 DT"),
    ]
    with open_bridge(":memory:") as bridge:
        turn = start(bridge, "Find a bouilloire under 100 DT")
        finish(bridge, turn, products)

        class Later(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime.now(tz) + timedelta(minutes=20)

        monkeypatch.setattr(shopping_answer, "datetime", Later)
        response = start(
            bridge,
            "Compare those by price",
            prior_turn_id=turn["turn_id"],
            case_id=turn["case"]["case_id"],
        )
        assert "unverified" in response["reply"]
        assert all(
            fact["field"] != "price_millimes"
            for card in response["answer"]["cards"]
            for fact in card["facts"]
        )


def test_general_cart_complements_clarify_and_mutation_stays_at_retailer():
    with open_bridge(":memory:") as bridge:
        mutation = start(bridge, "Add the first one to my cart")
        assert "Add to cart button" in mutation["reply"]
        turn = start(bridge, "What accessories go with the item in my cart?")
        answer = resume(
            bridge, turn, "cart", html=live_shape(name="Robot de cuisine Atlas")
        )
        assert "What kind of accessory" in answer["reply"]
        assert "Robot de cuisine Atlas" in answer["reply"]


def test_an_early_case_response_cannot_consume_a_pending_turn():
    with open_bridge(":memory:") as bridge:
        turn = start(bridge, "Find a bouilloire under 100 DT")
        with pytest.raises(ValueError, match="still running"):
            resume(bridge, turn, "case", case_id=turn["case"]["case_id"])
        answer = finish(bridge, turn, [page(861, "maison", "Bouilloire Alto", "60 DT")])
        assert answer["answer"]["cards"]


def test_near_budget_uses_verified_price_and_distinguishes_stock_from_on_order():
    products = [
        page(871, "maison", "Bouilloire Alto", "100 DT"),
        page(872, "maison", "Bouilloire Nord", "90 DT"),
        page(873, "maison", "Bouilloire Est", "20 DT"),
    ]
    ordered, markup = products[0]
    products[0] = ordered, markup.replace("schema.org/InStock", "schema.org/PreOrder")
    with open_bridge(":memory:") as bridge:
        turn = start(bridge, "Find a bouilloire around 100 DT")
        answer = finish(bridge, turn, products)
        assert answer["answer"]["cards"][0]["title"] == "Bouilloire Nord"
        alto = next(
            card
            for card in answer["answer"]["cards"]
            if card["title"] == "Bouilloire Alto"
        )
        assert any(
            fact["field"] == "availability" and fact["value"] == "on_order"
            for fact in alto["facts"]
        )


def test_local_model_outage_keeps_the_graph_working_and_is_visible_in_trace(
    monkeypatch,
):
    from specialist_agent.language import LocalLanguage

    language = LocalLanguage()

    def unavailable(*args, **kwargs):
        raise TimeoutError

    monkeypatch.setattr(language, "_chat", unavailable)
    with open_bridge(":memory:", language=language) as bridge:
        turn = start(bridge, "Find a bouilloire under 100 DT")
        assert turn["pending"] == "case"
        _, trace = bridge.dispatch("GET", f"/v1/turns/{turn['turn_id']}/trace", {})
        assert any(
            "local model timed out" in event["reason"] for event in trace["timeline"]
        )
        answer = finish(bridge, turn, [page(881, "maison", "Bouilloire Alto", "60 DT")])
        assert answer["answer"]["cards"]
