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


def test_laptop_search_uses_next_page_instead_of_recommending_accessories():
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
        case = observe(
            bridge.coordinator, case.pending, listing(caddy, cable, next_url=next_url)
        )
        assert case.pending.operation == "browse" and case.pending.url.endswith(
            "page=2"
        )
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
        assert case.match_ids == (compact[0], full[0])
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
