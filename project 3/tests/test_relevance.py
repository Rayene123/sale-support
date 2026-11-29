"""Regression coverage for mixed Tunisianet searches and product identity."""

from html import escape

import pytest

from specialist_agent.language import Intent
from specialist_agent.local_api import open_bridge
from specialist_agent.relevance import product_matches
from specialist_agent.tunisianet import BASE_URL
from test_catalog import detail, observe
from test_conversation import resume, start


@pytest.mark.parametrize(
    "query,title,category,expected",
    [
        (
            "pc portable",
            "Câble alimentation Trèfle PC Portable",
            "cables-alimentation",
            False,
        ),
        (
            "laptop",
            'Boîtier Disque Dur CADDY 2.5" Pour PC Portable',
            "composant-informatique",
            False,
        ),
        ("pc portable", "LENOVO PC Portable IdeaPad", "pc-portable", True),
        (
            "frigo",
            "Fontaine d’eau Westpoint avec Frigo bar",
            "fontaine-eau-tunisie",
            False,
        ),
        (
            "réfrigérateur",
            "FRIGO BAR Encastrable Focus F585",
            "congelateur-tunisie",
            True,
        ),
        ("fridge", "Samsung Réfrigérateur combiné", "refrigerateur-tunisie", True),
        ("fridge", "Kit de joints pour réfrigérateur", "pieces", False),
        ("frigo bar", "Réfrigérateur Samsung combiné", "refrigerateur-tunisie", False),
        (
            "mini fridge",
            "FRIGO BAR Encastrable Focus F585",
            "congelateur-tunisie",
            True,
        ),
        ("imprimante", "Cartouche HP 305 pour imprimante", "consommables", False),
        (
            "cartouche imprimante hp",
            "Cartouche HP 305 pour imprimante",
            "consommables",
            True,
        ),
        ("washing machine", "Tuyau pour machine à laver", "pieces", False),
        ("machine à laver", "Lave-linge Samsung 8 kg", "lave-linge", True),
        ("téléphone", "Support Téléphone magnétique", "accessoires", False),
        ("téléphone", "Smartphone Samsung Galaxy", "smartphone", True),
        ("coffee maker", "Filtre pour machine à café", "accessoires", False),
        ("coffee maker", "Cafetière Philips HD7461", "petit-electromenager", True),
        ("casque", "Etui de transport pour casque", "audio-accessoires", False),
        ("casque", "Sony Casque Bluetooth", "audio", True),
        ("stéthoscope", "Stéthoscope professionnel", "materiel-medical", True),
        (
            "stéthoscope",
            "Embout de remplacement pour stéthoscope",
            "materiel-medical",
            False,
        ),
        ("bicycle", "Sacoche vélo étanche", "sport", False),
        ("cahier dessin", "Cahier de dessin Oxford", "papeterie", True),
        (
            "cahier dessin",
            "Pochette protectrice pour cahier de dessin",
            "papeterie",
            False,
        ),
    ],
)
def test_matches_primary_product_not_compatibility_or_bundle_feature(
    query, title, category, expected
):
    assert (
        product_matches(
            query,
            title,
            f"{BASE_URL}/{category}/123-product.html",
            brands=(title.split()[0],)
            if title.startswith(("LENOVO", "Samsung", "Sony"))
            else (),
        )
        is expected
    )


def test_exact_reference_matches_without_using_compatibility_suffix():
    assert product_matches("F.585", "Mini fridge", "/frigo/123-f585.html", ["F585"])
    assert not product_matches(
        "F.585", "Charnière pour F585", "/accessoires/123-product.html"
    )


def listing(*products, next_url=None):
    cards = "".join(
        f'<article data-id-product="{sku}"><h2 class="product-title">'
        f'<a href="{url}">{escape(title)}</a></h2></article>'
        for sku, url, title in products
    )
    next_link = (
        f'<a class="next" href="{escape(next_url)}">Next</a>' if next_url else ""
    )
    return f'<main><div id="js-product-list">{cards}</div>{next_link}</main>'


def verify(bridge, case, products, reads):
    while case.pending and case.pending.operation == "inspect":
        url = case.pending.url
        reads.append(url)
        title, price = products[url]
        case = observe(
            bridge.coordinator,
            case.pending,
            detail(url, title, "Couleur", "Noir", price),
        )
    return case


def test_laptop_search_uses_category_instead_of_recommending_accessories():
    caddy = (
        "97436",
        f"{BASE_URL}/composant-informatique/97436-caddy.html",
        "Boîtier Disque Dur CADDY Pour PC Portable",
    )
    cable = (
        "4207",
        f"{BASE_URL}/cables-alimentation/4207-cable.html",
        "Câble alimentation Trèfle PC Portable",
    )
    laptop = ("8881", f"{BASE_URL}/pc-portable/8881-lenovo.html", "PC Portable Lenovo")
    premium = ("8882", f"{BASE_URL}/pc-portable/8882-asus.html", "PC Portable Asus")
    with open_bridge(":memory:") as bridge:
        turn = start(bridge, "Find me a laptop under 2000 DT")
        case = bridge.coordinator.get(turn["case"]["case_id"])
        next_url = case.pending.url + "&page=2"
        menu = '<nav data-specialist-categories><a href="/991-portables">Ordinateurs portables</a></nav>'
        case = observe(
            bridge.coordinator,
            case.pending,
            listing(caddy, cable, next_url=next_url) + menu,
        )
        assert case.pending.reason == "browse_retailer_category"
        assert case.pending.url == f"{BASE_URL}/991-portables?order=product.price.asc"
        case = observe(bridge.coordinator, case.pending, listing(laptop, premium))
        reads = []
        case = verify(
            bridge,
            case,
            {
                laptop[1]: (laptop[2], "1 599,000 DT"),
                premium[1]: (premium[2], "2 001,000 DT"),
            },
            reads,
        )
        if case.pending:
            assert case.pending.url == next_url
            case = observe(bridge.coordinator, case.pending, listing(caddy, cable))
        assert case.match_ids == (laptop[0],)
        assert set(reads) == {laptop[1], premium[1]}
        assert "PC Portable Lenovo" in resume(bridge, turn, "case")["reply"]


def test_fridge_search_keeps_both_sizes_and_excludes_dispenser():
    dispenser = (
        "77351",
        f"{BASE_URL}/fontaine-eau-tunisie/77351-westpoint.html",
        "Fontaine d’eau Westpoint avec Frigo bar",
    )
    compact = (
        "32446",
        f"{BASE_URL}/congelateur-tunisie/32446-focus.html",
        "FRIGO BAR Encastrable Focus F585",
    )
    full = (
        "7771",
        f"{BASE_URL}/refrigerateur-tunisie/7771-samsung.html",
        "Réfrigérateur Samsung double porte",
    )
    with open_bridge(":memory:") as bridge:
        turn = start(bridge, "find me a refrigerator under 10000dt")
        case = bridge.coordinator.get(turn["case"]["case_id"])
        case = observe(
            bridge.coordinator, case.pending, listing(dispenser, compact, full)
        )
        reads = []
        case = verify(
            bridge,
            case,
            {
                full[1]: (full[2], "2 499,000 DT"),
                compact[1]: (compact[2], "1 399,000 DT"),
            },
            reads,
        )
        assert set(reads) == {full[1], compact[1]}
        assert case.match_ids == (full[0], compact[0])
        assert full[2] in resume(bridge, turn, "case")["reply"]


class WrongKindLanguage:
    def interpret(self, message, context):
        return Intent(action="search", query="câble pour pc portable")


def test_detectable_type_drift_in_model_translation_is_corrected():
    with open_bridge(":memory:", language=WrongKindLanguage()) as bridge:
        turn = start(bridge, "Find me a laptop under 2000 DT")
        assert turn["case"]["requirements"]["query"] == "pc portable"


def test_detail_page_cannot_sell_something_different_from_its_result_card():
    pc = ("711", f"{BASE_URL}/pc-portable/711-pc.html", "PC Portable Dell")
    with open_bridge(":memory:") as bridge:
        turn = start(bridge, "Find a laptop under 2000 DT")
        case = bridge.coordinator.get(turn["case"]["case_id"])
        case = observe(bridge.coordinator, case.pending, listing(pc))
        case = observe(
            bridge.coordinator,
            case.pending,
            detail(
                pc[1],
                "Chargeur Dell compatible avec PC portable Dell",
                "Voltage",
                "19V",
                "65 DT",
            ),
        )
        assert not case.match_ids
        assert any(
            finding.reason == "product_query_mismatch" for finding in case.findings
        )


def test_search_with_only_related_items_clearly_reports_no_match():
    accessory = (
        "301",
        f"{BASE_URL}/accessoires/301-couverture.html",
        "Housse pour lave-linge Samsung",
    )
    with open_bridge(":memory:") as bridge:
        turn = start(bridge, "Je veux une machine à laver")
        case = bridge.coordinator.get(turn["case"]["case_id"])
        case = observe(bridge.coordinator, case.pending, listing(accessory))
        assert not case.match_ids and not case.pending
        assert "aucune ne vend le produit" in resume(bridge, turn, "case")["reply"]


def test_free_gift_does_not_hide_phone_or_become_the_product():
    title = "Smartphone Infinix HOT 70 / Silver + Ecouteurs Bluetooth Infinix Offerts"
    assert product_matches("smartphone", title)
    assert not product_matches("ecouteurs", title)
    assert not product_matches("smartphone", "Smartphone + Montre connectée")
    assert not product_matches(
        "smartphone", "Mini Trépied Multifonction Pour Smartphone"
    )


def _live_offer_detail(product, price):
    _, url, title = product
    return f"""
    <link rel="canonical" href="{escape(url)}">
    <main><section id="main" itemtype="https://schema.org/Product">
      <div class="pro-img-page"><div class="pro-det">
        <h1 class="product-head1">{escape(title)}</h1>
        <div class="act">
          <div id="stock_availability">Disponibilté : <span>En stock</span></div>
          <div class="product-prices">
            <div class="product-price" itemprop="offers" itemtype="https://schema.org/Offer">
              <link href="https://schema.org/InStock" itemprop="availability">
              <meta content="TND" itemprop="priceCurrency">
              <div class="current-price"><span itemprop="price">{price}</span> TTC</div>
            </div>
          </div>
          <aside class="other-offer">
            <div id="stock_availability">Sur commande</div>
            <div class="product-prices">
              <span itemprop="price">1,000 DT</span>
            </div>
          </aside>
        </div>
      </div></div>
    </section></main>"""


@pytest.mark.parametrize(
    "message, query, title, route, price, budget",
    [
        (
            "find me a smartphone under 1000dt",
            "smartphone",
            "Smartphone Infinix HOT 70 4G / Silver + Ecouteurs Bluetooth Infinix Offerts",
            "596-smartphone-tunisie",
            "989,000 DT",
            989_000,
        ),
        (
            "fidn me a refrigerator under 10000dt",
            "réfrigérateur",
            "Réfrigérateur Montblanc",
            "525-refrigerateur-tunisie",
            "1 829,000 DT",
            1_829_000,
        ),
        (
            "find a tondeuse under 500 dt",
            "tondeuse",
            "Tondeuse Atlas",
            "998-tondeuses",
            "350,000 DT",
            350_000,
        ),
    ],
)
def test_category_discovery_verifies_live_shaped_purchase_panel(
    message, query, title, route, price, budget
):
    accessory = (
        "973",
        f"{BASE_URL}/accessoires/973-housse.html",
        f"Housse pour {query}",
    )
    product = ("974", f"{BASE_URL}/catalogue/974-produit.html", title)
    with open_bridge(":memory:") as bridge:
        turn = start(bridge, message)
        assert turn["case"]["requirements"]["query"] == query
        case = bridge.coordinator.get(turn["case"]["case_id"])
        catalog_link = (
            f'<nav data-specialist-categories=""><a href="/{route}">{query}</a></nav>'
        )
        case = observe(
            bridge.coordinator, case.pending, listing(accessory) + catalog_link
        )
        assert case.pending.reason == "browse_retailer_category"
        assert case.pending.url == f"{BASE_URL}/{route}?order=product.price.asc"
        case = observe(bridge.coordinator, case.pending, listing(product))
        case = observe(
            bridge.coordinator, case.pending, _live_offer_detail(product, price)
        )
        assert case.match_ids == (product[0],)
        answer = resume(bridge, turn, "case")
        (card,) = answer["answer"]["cards"]
        assert card["title"] == title
        facts = {fact["field"]: fact["value"] for fact in card["facts"]}
        assert facts["price_millimes"] == budget
        assert facts["availability"] == "in_stock"


def test_catalog_follows_observed_pagination_when_category_navigation_is_absent():
    with open_bridge(":memory:") as bridge:
        turn = start(bridge, "Find a smartphone under 1000 DT")
        case = bridge.coordinator.get(turn["case"]["case_id"])
        next_url = case.pending.url + "&page=2"
        accessory = (
            "973",
            f"{BASE_URL}/accessoires/973-housse.html",
            "Housse pour smartphone",
        )
        case = observe(
            bridge.coordinator, case.pending, listing(accessory, next_url=next_url)
        )
        assert case.pending.url == next_url
        assert case.pending.reason == "explore_next_catalog_page"


@pytest.mark.parametrize(
    "query, title, expected",
    [
        ("smartphone", "Téléphone Portable à touches", False),
        ("smartphone", "Téléphone fixe avec répondeur", False),
        ("téléphone mobile", "Smartphone avec Bluetooth", True),
        ("téléphone portable", "Téléphone fixe avec répondeur", False),
        ("téléphone", "Smartphone avec Bluetooth", True),
    ],
)
def test_broad_type_is_not_evidence_of_its_specific_subtype(query, title, expected):
    assert product_matches(query, title) is expected


def _priced_results(rows, next_url=None):
    cards = "".join(
        f'<article data-id-product="{item[0]}">'
        f'<h2 class="product-title"><a href="{item[1]}">{escape(item[2])}</a></h2>'
        f'<div class="product-price-and-shipping"><span class="price">{price}</span></div></article>'
        for item, price in rows
    )
    next_link = (
        f'<a class="next" href="{escape(next_url)}">Next</a>' if next_url else ""
    )
    return f'<main><div id="js-product-list">{cards}</div>{next_link}</main>'


@pytest.mark.parametrize("product_type", ["tondeuse", "microphone"])
def test_budget_ceiling_checks_later_prices_and_keeps_a_cheaper_alternative(
    product_type,
):
    def product(code, model, price):
        return (
            code,
            f"{BASE_URL}/jardin/{code}-{model.lower()}.html",
            f"{product_type} {model}",
        ), price

    cheap = product("971", "Basic", "159,000 DT")
    middle = product("972", "Standard", "590,000 DT")
    near = product("973", "Pro", "980,000 DT")
    over = product("974", "Ultra", "1 020,000 DT")
    with open_bridge(":memory:") as bridge:
        turn = start(bridge, f"Find a {product_type} under 1000 DT")
        case = bridge.coordinator.get(turn["case"]["case_id"])
        menu = f'<nav data-specialist-categories><a href="/998-catalogue">{product_type}</a></nav>'
        case = observe(
            bridge.coordinator, case.pending, _priced_results([cheap]) + menu
        )
        scoped = f"{BASE_URL}/998-catalogue?order=product.price.asc"
        assert case.pending.url == scoped
        page2 = scoped + "&page=2"
        case = observe(
            bridge.coordinator, case.pending, _priced_results([cheap], page2)
        )
        assert case.pending.url == page2
        assert case.pending.reason == "scout_budget_price_range"
        page3 = scoped + "&page=3"
        case = observe(
            bridge.coordinator, case.pending, _priced_results([middle], page3)
        )
        assert case.pending.url == page3
        case = observe(bridge.coordinator, case.pending, _priced_results([near, over]))
        assert case.pending.url == near[0][1]

        reads = []
        case = verify(
            bridge,
            case,
            {item[1]: (item[2], price) for item, price in (cheap, middle, near, over)},
            reads,
        )
        assert case.match_ids[:2] == (near[0][0], cheap[0][0])
        assert over[0][0] not in case.match_ids
        assert reads[:2] == [near[0][1], cheap[0][1]]
        reply = resume(bridge, turn, "case")
        assert "980.000 DT" in reply["reply"]
        assert [card["title"] for card in reply["answer"]["cards"]][:2] == [
            near[0][2],
            cheap[0][2],
        ]


def test_explicit_cheapest_skips_price_range_scouting_and_uses_cheapest_distinct_offer():
    with open_bridge(":memory:") as bridge:
        turn = start(bridge, "Find the cheapest microphone under 1000 DT")
        case = bridge.coordinator.get(turn["case"]["case_id"])
        first = ("980", f"{BASE_URL}/audio/980-base.html", "Microphone Studio Bleu")
        duplicate = (
            "981",
            f"{BASE_URL}/audio/981-duplicate.html",
            "Microphone Studio Bleu",
        )
        better = ("982", f"{BASE_URL}/audio/982-pro.html", "Microphone Studio Pro")
        page2 = case.pending.url + "&page=2"
        case = observe(
            bridge.coordinator,
            case.pending,
            _priced_results(
                [
                    (first, "150 DT"),
                    (duplicate, "160 DT"),
                    (better, "820 DT"),
                ],
                page2,
            ),
        )
        assert case.pending.url == first[1]
        case = verify(
            bridge,
            case,
            {
                first[1]: (first[2], "150 DT"),
                duplicate[1]: (duplicate[2], "160 DT"),
                better[1]: (better[2], "820 DT"),
            },
            [],
        )
        assert case.pending.url == page2
        case = observe(
            bridge.coordinator, case.pending, _priced_results([(duplicate, "160 DT")])
        )
        assert case.match_ids == (first[0], better[0])
        assert len(resume(bridge, turn, "case")["answer"]["cards"]) == 2
