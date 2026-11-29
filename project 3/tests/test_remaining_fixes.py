"""Release journeys pinned through the public turn and case observation APIs."""

import pytest

from specialist_agent.contracts import AttributeConstraint
from specialist_agent.language import Intent
from specialist_agent.local_api import open_bridge
from test_conversation import start, resume
from test_extension_bridge import live_shape
from test_shopping_journeys import page, finish

STOCK = '<link itemprop="availability" href="https://schema.org/InStock">'


@pytest.mark.parametrize(
    "phrase,subject,cap",
    [
        ("Find a laptop under 2 499,900 DT", "PC portable Atlas", 2499900),
        (
            "Cherche une bouilloire moins de 1\u202f249,950 DT",
            "Bouilloire Atlas",
            1249950,
        ),
        ("Find a bouilloire up to 1.25k TND", "Bouilloire Atlas", 1250000),
    ],
)
def test_atomic_budget(phrase, subject, cap):
    def row(i, price):
        return page(
            i, "catalogue", subject + f" {i}", f"{price // 1000},{price % 1000:03} DT"
        )

    products = [row(901, cap - 1), row(902, cap), row(903, cap + 1)]
    with open_bridge(":memory:") as bridge:
        turn = start(bridge, phrase)
        req = turn["case"]["requirements"]
        assert req["max_price_millimes"] == cap
        result = finish(bridge, turn, products)
        assert [card["url"] for card in result["answer"]["cards"]] == [
            value[0][1] for value in products[: 1 if req["max_price_exclusive"] else 2]
        ]


@pytest.mark.parametrize(
    "phrase",
    [
        "Find a kettle under 2 49,900 DT",
        "Find a kettle under -300 DT",
        "Find two lamps, 160 DT total",
    ],
)
def test_unsupported_money_never_searches(phrase):
    with open_bridge(":memory:") as bridge:
        assert start(bridge, phrase)["pending"] is None


def test_request_keeps_hard_stock_and_purpose_offline():
    with open_bridge(":memory:") as bridge:
        turn = start(
            bridge,
            "I need a dehumidifier for a nursery. It must be in-stock; low noise would be nice.",
        )
        req = turn["case"]["requirements"]
        assert req["require_in_stock"] is True
        assert req["subject"] == "dehumidifier"
        assert "nursery" in req["use_case"]


def test_foreign_unmarked_offer_cannot_supply_stock():
    product, markup = page(911, "maison", "Bouilloire Atlas", "51 DT")
    markup = markup.replace(STOCK, "").replace(
        "</main>",
        f'<aside class="unknown-wrapper"><h2>Filtre vendu séparément</h2>{STOCK}</aside></main>',
    )
    with open_bridge(":memory:") as bridge:
        turn = start(bridge, f"Is this in stock? {product[1]}")
        answer = finish(bridge, turn, [(product, markup)])
        assert "couldn't verify" in answer["reply"]
        assert not any(
            fact["field"] in {"availability", "in_stock"}
            for card in answer["answer"]["cards"]
            for fact in card["facts"]
        )


@pytest.mark.parametrize(
    "query,part,valid",
    [
        ("laptop", "Charnière PC portable Atlas", "PC portable Atlas"),
        ("bouilloire", "Socle bouilloire Atlas", "Bouilloire Atlas"),
        ("tondeuse", "Lame tondeuse Atlas", "Tondeuse Atlas"),
    ],
)
def test_unseen_primary_part_does_not_become_the_target(query, part, valid):
    products = [
        page(921, "inconnu", part, "40 DT"),
        page(922, "inconnu", valid, "60 DT"),
    ]
    with open_bridge(":memory:") as bridge:
        result = finish(bridge, start(bridge, f"Find a {query} under 100 DT"), products)
        assert [card["title"] for card in result["answer"]["cards"]] == [valid]


def test_generic_compatibility_does_not_become_model_fit():
    class Model:
        def interpret(self, message, context):
            return Intent(
                action="complements",
                query="filtre",
                attributes=(
                    AttributeConstraint(
                        key="compatibility", operator="contains", value="USB-C"
                    ),
                ),
            )

        def write(self, language, facts, fallback):
            return fallback, "plain"

    with open_bridge(":memory:", language=Model()) as bridge:
        turn = start(bridge, "Find a USB-C filtre for the item in my cart")
        case = resume(
            bridge, turn, "cart", html=live_shape(name="Purificateur Atlas AL-70")
        )
        result = finish(
            bridge,
            case,
            [page(931, "maison", "Filtre Atlas", "40 DT", "Compatibilité", "USB-C")],
        )
        assert result["answer"]["cards"]
        assert "listing confirms compatibility with" not in result["reply"]


def test_selection_resumes_original_field_and_order():
    with open_bridge(":memory:") as bridge:
        products = [
            page(i, "maison", f"Bouilloire Atlas {i}", "25 DT", "Warranty", "1 year")
            for i in (941, 942, 943)
        ]
        root = start(bridge, "Find a bouilloire")
        finish(bridge, root, products)
        question = start(
            bridge,
            "Which one has the warranty?",
            prior_turn_id=root["turn_id"],
            case_id=root["case"]["case_id"],
        )
        assert question["pending"] is None
        bound = start(bridge, "number three", prior_turn_id=question["turn_id"])
        assert bound["case"]["pending"]["url"] == products[2][0][1]
        assert bound["case"]["requirements"]["requested_field"] == "spec_warranty"


def test_cheapest_without_comparable_price_has_no_winner():
    product, markup = page(951, "bureau", "Destructeur Atlas", "60 DT")
    markup = markup.replace("60 DT", "")
    with open_bridge(":memory:") as bridge:
        answer = finish(
            bridge, start(bridge, "Find the cheapest destructeur"), [(product, markup)]
        )
        assert not answer["answer"]["cards"]
        assert "cheapest" in answer["reply"]


def test_french_answer_retains_primary_facts():
    with open_bridge(":memory:") as bridge:
        answer = finish(
            bridge,
            start(bridge, "Cherche une bouilloire"),
            [page(961, "maison", "Bouilloire Atlas", "60 DT")],
        )
        assert "Bouilloire Atlas" in answer["reply"]
        assert "en stock" in answer["reply"]
        assert answer["answer"]["cards"]


def test_legacy_route_has_same_explicit_request_bounds():
    with open_bridge(":memory:") as bridge:
        phrase = "Find a bouilloire under two thousand dinars"
        turn = start(bridge, phrase)
        _, legacy = bridge.dispatch("POST", "/v1/chat", {"message": phrase})
        assert legacy["case"]["requirements"] == turn["case"]["requirements"]


def test_brand_prefixed_identity_needs_an_owned_independent_brand():
    product, _ = page(
        971, "inconnu", "Velora Tondeuse Atlas", "60 DT", "Marque", "Velora"
    )
    with open_bridge(":memory:") as bridge:
        positive = finish(
            bridge,
            start(bridge, "Find a tondeuse"),
            [
                page(
                    971, "inconnu", "Velora Tondeuse Atlas", "60 DT", "Marque", "Velora"
                )
            ],
        )
        assert [card["url"] for card in positive["answer"]["cards"]] == [product[1]]
        unknown = finish(
            bridge,
            start(bridge, "Find a tondeuse"),
            [page(971, "inconnu", "Velora Tondeuse Atlas", "60 DT")],
        )
        assert not unknown["answer"]["cards"]
        inverse = finish(
            bridge,
            start(bridge, "Find a lame tondeuse"),
            [page(972, "inconnu", "Lame tondeuse Atlas", "40 DT")],
        )
        assert inverse["answer"]["cards"][0]["title"] == "Lame tondeuse Atlas"


def test_explicit_primary_stock_and_price_are_invariant_under_nested_offers():
    product, markup = page(
        981, "inconnu", "Bouilloire Atlas", "120 DT", "Warranty", "1 year"
    )
    markup = markup.replace("schema.org/InStock", "schema.org/OutOfStock")
    foreign = """<div class="unknown-wrapper"><h2>Autre article</h2>
        <div class="current-price"><span itemprop="price">5 DT</span></div>
        <link itemprop="availability" href="https://schema.org/InStock">
        <meta itemprop="sku" content="OTHER99">
        <div class="product-features"><dl><dt>Warranty</dt><dd>50 years</dd></dl></div>
        </div>"""
    for detail in (markup, markup.replace("</main>", foreign + "</main>")):
        with open_bridge(":memory:") as bridge:
            result = finish(
                bridge,
                start(bridge, f"Is this in stock? {product[1]}"),
                [(product, detail)],
            )
            evidence = result["answer"]["cards"][0]["facts"]
            assert {fact["field"]: fact["value"] for fact in evidence} == {
                "availability": "unavailable",
                "in_stock": False,
                "price_millimes": 120000,
                "spec_warranty": "1 year",
            }
            assert all(
                fact["owner_listing_id"] == "981" and fact["owner_region"]
                for fact in evidence
            )


class FitModel:
    def interpret(self, message, context):
        return Intent(action="complements", query="filtre")

    def write(self, language, facts, fallback):
        return fallback, "plain"


@pytest.mark.parametrize(
    "catalog_reference,shopper_reference,eligible",
    [
        ("AL-700", "AL-70", False),
        ("Fits AL-70 except the Plus version", "AL-70 Plus", False),
        ("Fits AL-70", "AL-70", True),
    ],
)
def test_model_fit_requires_exact_current_positive_relation(
    catalog_reference, shopper_reference, eligible
):
    product = page(
        985, "inconnu", "Filtre Atlas", "45 DT", "Compatibilité", catalog_reference
    )
    cart = live_shape(name="Purificateur Atlas AL-70")
    with open_bridge(":memory:", language=FitModel()) as bridge:
        turn = start(bridge, "Find a filtre that fits my cart item under 60 DT")
        question = resume(bridge, turn, "cart", html=cart)
        assert "exact model number" in question["reply"]
        continuation = start(
            bridge, shopper_reference, prior_turn_id=question["turn_id"]
        )
        assert continuation["pending"] == "cart"
        accessory = resume(bridge, continuation, "cart", html=cart)
        target = accessory["case"]["requirements"]["compatibility_target"]
        assert (
            target["reference"] == shopper_reference
            and target["source"] == "shopper_reference"
        )
        assert accessory["case"]["requirements"]["max_price_millimes"] == 60_000
        result = finish(bridge, accessory, [product])
        assert bool(result["answer"]["cards"]) == eligible
        stored = bridge.coordinator.get(accessory["case"]["case_id"])
        proof = [finding for finding in stored.findings if finding.compatibility_target]
        assert bool(proof) == eligible
        if eligible:
            assert (
                proof[0].listing_id == product[0][0]
                and proof[0].compatibility_target.reference == shopper_reference
            )
            assert "lists Filtre Atlas as compatible" in result["reply"]
        else:
            assert "couldn't verify compatibility" in result["reply"]


def test_frozen_cart_option_survives_reorder():
    source = live_shape(name="Purificateur Nord")
    from re import search

    line = search(r'<li class="cart-item">.*?</li>', source, flags=16)[0]
    another = line.replace("Purificateur Nord", "Purificateur Sud").replace(
        "71003-ssd-zenith", "71004-alt"
    )
    with open_bridge(":memory:", language=FitModel()) as bridge:
        initial = start(bridge, "Find a filtre that fits my cart item under 60 DT")
        question = resume(
            bridge, initial, "cart", html=source.replace(line, line + another)
        )
        selected = start(bridge, "the second one", prior_turn_id=question["turn_id"])
        model_question = resume(
            bridge, selected, "cart", html=source.replace(line, another + line)
        )
        model = start(bridge, "AL-70", prior_turn_id=model_question["turn_id"])
        result = resume(
            bridge, model, "cart", html=source.replace(line, line + another)
        )
        assert (
            result["case"]["requirements"]["compatibility_target"]["listing_id"]
            == "71004"
        )


def test_saved_question_invalid_then_valid_and_topic_switch(tmp_path):
    saved = str(tmp_path / "turns.sqlite3")
    products = [
        page(i, "maison", f"Bouilloire Atlas {i}", "25 DT", "Warranty", "1 year")
        for i in (991, 992, 993)
    ]
    with open_bridge(saved) as bridge:
        root = start(bridge, "Find a bouilloire")
        finish(bridge, root, products)
        ask = start(
            bridge, "Which one has the warranty?", prior_turn_id=root["turn_id"]
        )
        invalid = start(bridge, "number nine", prior_turn_id=ask["turn_id"])
        assert invalid["reply"] == ask["reply"]
        question = bridge.conversation.graph.get_state(
            bridge.conversation.config(invalid["turn_id"])
        ).values["question"]
        assert (
            question["field"] == "spec_warranty"
            and question["source_case"] == root["case"]["case_id"]
        )
    with open_bridge(saved) as bridge:
        answered = start(bridge, "number three", prior_turn_id=invalid["turn_id"])
        retry = start(bridge, "the third one", prior_turn_id=ask["turn_id"])
        assert retry["case"]["case_id"] == answered["case"]["case_id"]
        assert answered["case"]["pending"]["url"] == products[2][0][1]
        switched = start(bridge, "Find a printer", prior_turn_id=ask["turn_id"])
        assert switched["case"]["requirements"]["subject"] == "imprimante"


def test_price_objective_ignores_installments_and_is_order_independent():
    nominal, markup = page(1001, "bureau", "Destructeur Abal", "20 DT")
    markup = markup.replace(
        '<div class="current-price">', '<div class="current-price installment-price">'
    )
    a = page(1002, "bureau", "Destructeur Baia", "60 DT")
    b = page(1003, "bureau", "Destructeur Cava", "60 DT")
    for items in ([(nominal, markup), b, a], [a, b, (nominal, markup)]):
        with open_bridge(":memory:") as bridge:
            result = finish(
                bridge, start(bridge, "Find the cheapest destructeur"), items
            )
            assert [card["url"] for card in result["answer"]["cards"]] == [
                a[0][1],
                b[0][1],
            ]
            assert (
                "lowest price I verified" in result["reply"]
                and "other listings" in result["reply"]
            )


@pytest.mark.parametrize(
    "phrase,locale,availability",
    [
        ("Find a bouilloire under 100 DT", "en", "available on order"),
        ("Cherche une bouilloire moins de 100 DT", "fr", "sur commande"),
        ("أبحث عن غلاية تحت 100 د.ت", "ar", "حسب الطلب"),
        ("نحب غلاية تحت 100 د.ت", "ar", "حسب الطلب"),
    ],
)
def test_localized_wording_preserves_stock_state_and_price(
    phrase, locale, availability
):
    product, markup = page(1011, "maison", "Bouilloire Atlas", "70 DT")
    markup = markup.replace("schema.org/InStock", "schema.org/PreOrder")
    with open_bridge(":memory:") as bridge:
        turn = start(bridge, phrase)
        assert turn["case"]["requirements"]["max_price_millimes"] == 100000
        answer = finish(bridge, turn, [(product, markup)])
        assert (
            answer["answer"]["language"] == locale and availability in answer["reply"]
        )
        (card,) = answer["answer"]["cards"]
        assert card["url"] == product[1]
        assert {fact["field"]: fact["value"] for fact in card["facts"]}[
            "price_millimes"
        ] == 70000


def test_old_checkpoint_cannot_supply_current_affirmative_evidence(monkeypatch):
    product = page(1021, "maison", "Bouilloire Atlas", "70 DT")
    with open_bridge(":memory:") as bridge:
        turn = start(bridge, "Find a bouilloire under 100 DT")
        finish(bridge, turn, [product])
        case_id = turn["case"]["case_id"]
        actual = bridge.coordinator.get(case_id)
        old = actual.model_copy(
            update={
                "offers": tuple(
                    offer.model_copy(
                        update={
                            "evidence": tuple(
                                fact.model_copy(
                                    update={
                                        "owner_listing_id": None,
                                        "owner_region": None,
                                    }
                                )
                                for fact in offer.evidence
                            )
                        }
                    )
                    for offer in actual.offers
                )
            }
        )
        monkeypatch.setattr(bridge.coordinator, "get", lambda key: old)
        response = start(bridge, "Why?", case_id=case_id)
        assert not response["answer"]["cards"] and "fresh" in response["reply"]
        _, raw = bridge.dispatch("GET", f"/v1/cases/{case_id}/response", {})
        assert not raw["answer"]["cards"] and product[0][2] not in raw["text"]


def test_sanitizer_native_frames_and_turn_cards_share_fresh_primary_evidence():
    from datetime import datetime, timezone
    from io import BytesIO
    import json
    from pathlib import Path
    import shutil
    import struct
    import subprocess

    from specialist_agent.native_host import serve

    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required to replay the extension capture function")
    captured = json.loads(
        subprocess.check_output(
            [node, str(Path(__file__).with_name("capture_journey.mjs"))],
            text=True,
            encoding="utf-8",
        )
    )
    assert captured["historical"]["historical"] is True
    assert "18 DT" in captured["historical"]["html"]
    assert "drop-this" not in captured["current"]["html"]
    assert 'data-id-product="1041"' in captured["current"]["html"]
    assert "80 DT" in captured["current"]["html"]

    def frame_call(bridge, method, path, body):
        frame = json.dumps(
            {"id": 1, "method": method, "path": path, "body": body}
        ).encode("utf-8")
        output = BytesIO()
        serve(bridge, BytesIO(struct.pack("<I", len(frame)) + frame), output, 500000)
        response = json.loads(output.getvalue()[4:])
        assert response["status"] == 200 and response["id"] == 1
        return response["value"]

    with open_bridge(":memory:") as bridge:
        for key in ("historical", "current"):
            turn = frame_call(
                bridge,
                "POST",
                "/v1/turn",
                {"message": f"Is this in stock? {captured['url']}"},
            )
            case = turn["case"]
            observation = (
                dict(
                    case_id=case["case_id"],
                    revision=case["revision"],
                    action_id=case["pending"]["action_id"],
                    url=captured["url"],
                    captured_at=datetime.now(timezone.utc).isoformat(),
                )
                | captured[key]
            )
            frame_call(
                bridge, "POST", f"/v1/cases/{case['case_id']}/observe", observation
            )
            result = frame_call(
                bridge,
                "POST",
                f"/v1/turns/{turn['turn_id']}/resume",
                {"kind": "case", "case_id": case["case_id"]},
            )
            (card,) = result["answer"]["cards"]
            assert card["url"] == captured["url"]
            assert "Bouilloire Lirio" in result["reply"]
            if key == "historical":
                assert not card["facts"]
                assert "couldn't verify" in result["reply"]
            else:
                assert "available on order" in result["reply"]
                price = next(
                    fact for fact in card["facts"] if fact["field"] == "price_millimes"
                )
                assert (
                    price["value"],
                    price["owner_listing_id"],
                    price["excerpt"],
                ) == (80000, "1041", "80 DT")


def test_valid_model_and_malformed_output_preserve_the_same_hard_constraint(
    monkeypatch,
):
    from specialist_agent.language import LocalLanguage

    phrase = "I need a dehumidifier for a nursery. It must be in-stock; low noise would be nice."
    cases = [None]
    valid = LocalLanguage()
    monkeypatch.setattr(
        valid,
        "_chat",
        lambda *args, **kwargs: Intent(
            action="search",
            subject="dehumidifier",
            query="deshumidificateur",
            use_case="nursery",
        ),
    )
    cases.append(valid)
    malformed = LocalLanguage()
    monkeypatch.setattr(
        malformed, "_chat", lambda *args, **kwargs: Intent.model_validate({"query": []})
    )
    cases.append(malformed)
    for model in cases:
        with open_bridge(":memory:", language=model) as bridge:
            turn = start(bridge, phrase)
            req = turn["case"]["requirements"]
            assert req["require_in_stock"] and "nursery" in req["use_case"]
            assert any("low noise" in note for note in req["unresolved"])
            if model is malformed:
                _, trace = bridge.dispatch(
                    "GET", f"/v1/turns/{turn['turn_id']}/trace", {}
                )
                assert any(
                    "invalid intent" in event["reason"] for event in trace["timeline"]
                )


def test_price_bounds_intersect_and_a_followup_clears_only_upper_exclusivity():
    with open_bridge(":memory:") as bridge:
        root = start(bridge, "Find a bouilloire over 30 DT and under 100 DT")
        req = root["case"]["requirements"]
        assert (req["min_price_millimes"], req["min_price_exclusive"]) == (30000, True)
        edit = start(bridge, "At most 100 DT", case_id=root["case"]["case_id"])
        req = edit["case"]["requirements"]
        assert req["min_price_exclusive"] and not req["max_price_exclusive"]
        clarify = start(bridge, "At most 30 DT", case_id=edit["case"]["case_id"])
        assert clarify["pending"] is None


def test_cart_fit_offline_uses_retailer_reference_and_preserves_budget():
    cart = live_shape(name="Purificateur Atlas").replace(
        "</a></div>", '</a><meta itemprop="sku" content="AL-70"></div>', 1
    )
    with open_bridge(":memory:") as bridge:
        initial = start(bridge, "Find a filtre that fits my cart item under 60 DT")
        search = resume(bridge, initial, "cart", html=cart)
        req = search["case"]["requirements"]
        assert req["compatibility_target"]["source"] == "cart_reference"
        assert req["max_price_millimes"] == 60000 and req["subject"] == "filtre"


def test_multi_item_relative_budget_changes_selected_item_only():
    with open_bridge(":memory:") as bridge:
        goods = [
            page(1051, "maison", "Bouilloire Atlas", "20 DT"),
            page(1052, "bureau", "Imprimante Alto", "300 DT"),
        ]
        turn = start(
            bridge, "Find a bouilloire under 100 DT and a printer under 400 DT"
        )
        next_case = finish(bridge, turn, [goods[0]])
        finish(bridge, next_case, [goods[1]])
        question = start(
            bridge, "Increase my budget by 25 DT", prior_turn_id=turn["turn_id"]
        )
        assert "Which item" in question["reply"]
        change = start(bridge, "number two", prior_turn_id=question["turn_id"])
        assert change["case"]["requirements"]["subject"] == "imprimante"
        assert change["case"]["requirements"]["max_price_millimes"] == 425000
        again = start(bridge, "the second one", prior_turn_id=question["turn_id"])
        assert again["case"]["case_id"] == change["case"]["case_id"]
        checkpoint = bridge.conversation.graph.get_state(
            bridge.conversation.config(change["turn_id"])
        ).values
        assert (
            bridge.coordinator.get(
                checkpoint["search_cases"][0]
            ).requirements.max_price_millimes
            == 100000
        )


def test_clear_color_keeps_stock_price_and_other_hard_attribute():
    with open_bridge(":memory:") as bridge:
        first = start(
            bridge,
            "Find a bouilloire in stock under 100 DT, color: black; power >= 900 W",
        )
        edited = start(
            bridge, "Colour doesn't matter anymore", case_id=first["case"]["case_id"]
        )
        req = edited["case"]["requirements"]
        assert req["require_in_stock"] and req["max_price_millimes"] == 100000
        assert [attr["key"] for attr in req["attributes"]] == ["power"]


def test_bundle_is_unresolved_for_a_single_product_and_clear_when_requested():
    bundle = page(1061, "jardin", "Tondeuse + Souffleur Atlas", "90 DT")
    standalone = page(1062, "jardin", "Tondeuse Atlas", "80 DT")
    with open_bridge(":memory:") as bridge:
        result = finish(bridge, start(bridge, "Find a tondeuse"), [bundle, standalone])
        assert [card["url"] for card in result["answer"]["cards"]] == [standalone[0][1]]
        offer = page(1063, "jardin", "Pack tondeuse Atlas", "90 DT")
        result = finish(bridge, start(bridge, "Find a pack tondeuse"), [offer])
        assert [card["url"] for card in result["answer"]["cards"]] == [offer[0][1]]
