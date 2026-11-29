from datetime import datetime, timedelta, timezone

import pytest

from specialist_agent.contracts import (
    Attempt,
    Finding,
    PageObservation,
    PageRequest,
    ResearchContext,
)
from specialist_agent.fixture_demo import (
    DEMO_REQUIREMENTS,
    FIXTURES,
    PIONEER,
    SEARCH,
    ZENITH,
    run_demo,
)
from specialist_agent.relevance import ranked_categories
from specialist_agent.researcher import DEFAULT_CATALOG, TunisianetResearcher
from specialist_agent.tunisianet import BASE_URL, page_target, parse_page

AT = datetime(2026, 11, 26, 12, tzinfo=timezone.utc)


def fixture(name):
    return (FIXTURES / name).read_text(encoding="utf-8")


def observation(url, html=None, *, error=None, at=AT):
    return PageObservation(
        case_id="demo",
        action_id="action",
        revision=1,
        url=url,
        html=html,
        error=error,
        captured_at=at,
    )


def test_listing_extracts_field_sources_and_deduplicates():
    result = parse_page(observation(DEFAULT_CATALOG, fixture("category.html")))
    assert result.outcome == "parsed"
    (offer,) = result.offers
    assert (offer.listing_id, offer.url) == ("71001", PIONEER)
    assert {item.field: item.value for item in offer.evidence} == {
        "availability": "in_stock",
        "capacity_gb": 1000,
        "form_factor": "M.2 2280",
        "in_stock": True,
        "price_millimes": 179_900,
    }
    assert all(
        item.url == DEFAULT_CATALOG and item.captured_at == AT
        for item in offer.evidence
    )
    assert result.next_pages == (DEFAULT_CATALOG + "&page=2",)
    assert len({item.id for item in offer.evidence}) == len(offer.evidence)


def test_detail_checks_explicit_interface_without_requiring_ssd_in_heading():
    result = parse_page(observation(PIONEER, fixture("pioneer.html")))
    assert result.outcome == "parsed"
    facts = {item.field: item for item in result.offers[0].evidence}
    assert facts["interface"].value == "SATA"
    assert facts["interface"].excerpt == "Interface SATA III"
    assert facts["form_factor"].value == "M.2 2280"
    assert facts["price_millimes"].value == 179_900
    assert facts["in_stock"].value is True
    assert all(
        item.source == "detail" and item.url == PIONEER for item in facts.values()
    )


def test_missing_spec_and_stock_remain_unobserved():
    html = fixture("pioneer.html").replace("Interface SATA III", "Interface PCIe x4")
    html = html.replace("En stock", "Livraison à confirmer")
    result = parse_page(observation(PIONEER, html))
    assert {item.field for item in result.offers[0].evidence}.isdisjoint(
        {"interface", "in_stock"}
    )


def test_recheck_returns_changed_price_and_stock_with_new_evidence_ids():
    researcher = TunisianetResearcher()
    original = parse_page(observation(ZENITH, fixture("zenith.html"))).offers[0]
    context = ResearchContext(
        requirements=DEMO_REQUIREMENTS,
        offers=(original,),
        findings=(
            Finding(
                field="in_stock",
                listing_id=original.listing_id,
                verdict="unknown",
                reason="needs_fresh_offer",
                next_check="recheck",
            ),
        ),
        attempts=(
            Attempt(
                request=PageRequest(
                    case_id="demo",
                    revision=1,
                    action_id="prior",
                    operation="inspect",
                    url=ZENITH,
                    reason="initial",
                    listing_id=original.listing_id,
                ),
                outcome="parsed",
            ),
        ),
    )
    intent = researcher.choose(context)
    assert intent.operation == "recheck"
    request = PageRequest(
        case_id="demo", revision=1, action_id="action", **intent.model_dump()
    )
    changed_html = (
        fixture("zenith.html")
        .replace("229,500 DT", "235,750 DT")
        .replace("En stock", "Rupture de stock")
    )
    newer = AT + timedelta(minutes=5)
    changed = researcher.read(
        request, observation(ZENITH, changed_html, at=newer)
    ).offers[0]
    facts = {item.field: item for item in changed.evidence}
    assert facts["price_millimes"].value == 235_750
    assert facts["in_stock"].value is False
    assert all(item.captured_at == newer for item in changed.evidence)
    assert {item.id for item in changed.evidence}.isdisjoint(
        {item.id for item in original.evidence}
    )


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        ('<main id="products">Aucun produit trouvé</main>', "empty"),
        (
            '<main id="products"><div id="js-product-list"><section>Renamed cards</section></div></main>',
            "unsupported_page",
        ),
        ('<main><form id="challenge-form">Verification</form></main>', "blocked"),
    ],
)
def test_catalog_parse_statuses_are_distinct(html, expected):
    assert parse_page(observation(DEFAULT_CATALOG, html)).outcome == expected


def test_restricts_catalog_paths_and_pagination_links():
    assert page_target(f"{BASE_URL}/panier?controller=cart") is None
    assert (
        page_target(f"{BASE_URL}/disques-ssd/71001-ssd-pioneer.html?tracking=abc#title")
        == PIONEER
    )
    html = fixture("category.html").replace(
        "&amp;page=2", "&amp;s=unrelated&amp;page=2"
    )
    html = html.replace("order=product.price.asc", "order=product.price.desc")
    assert parse_page(observation(DEFAULT_CATALOG, html)).next_pages == ()


def test_policy_retries_transient_failure_once_and_stops_on_block():
    researcher = TunisianetResearcher()
    context = ResearchContext(requirements=DEMO_REQUIREMENTS)
    intent = researcher.choose(context)
    request = PageRequest(
        case_id="demo", revision=1, action_id="action", **intent.model_dump()
    )
    timeout = Attempt(request=request, outcome="timeout")
    once = context.model_copy(update={"attempts": (timeout,)})
    retry = researcher.choose(once)
    assert retry.url == request.url and retry.reason == "retry_timeout"
    twice = context.model_copy(update={"attempts": (timeout, timeout)})
    assert researcher.choose(twice).url == SEARCH
    block = context.model_copy(
        update={"attempts": (Attempt(request=request, outcome="blocked"),)}
    )
    assert researcher.choose(block) is None


def test_real_parser_and_graph_take_different_routes_on_different_evidence():
    adapted = run_demo()
    direct = run_demo(direct=True)
    assert (adapted.status, adapted.match_ids, adapted.pages_scheduled) == (
        "complete",
        ("71003",),
        4,
    )
    assert (direct.status, direct.match_ids, direct.pages_scheduled) == (
        "complete",
        ("71003",),
        2,
    )
    assert any(
        event.reason == "refine_search_by_requirements" for event in adapted.events
    )
    assert all(
        event.reason != "refine_search_by_requirements" for event in direct.events
    )
    assert any(
        finding.listing_id == "71001"
        and finding.field == "interface"
        and finding.verdict == "fail"
        for finding in adapted.findings
    )


@pytest.mark.parametrize(
    "query, entries, expected",
    [
        (
            "smartphone",
            (
                ("Telephone Portable", "9100-portable"),
                ("Telephone Fixe", "9101-fixe"),
                ("Smartphones", "9102-smartphones"),
            ),
            ("9102-smartphones",),
        ),
        (
            "tondeuse",
            (
                ("Tondeuses thermiques", "9103-thermiques"),
                ("Tondeuses", "9104-catalogue"),
                ("Accessoires pour tondeuses", "9105-pieces"),
            ),
            ("9104-catalogue", "9103-thermiques"),
        ),
        (
            "laptop",
            (
                ("Ordinateurs portables", "9106-ordinateurs"),
                ("Laptops", "9107-catalogue"),
            ),
            ("9107-catalogue", "9106-ordinateurs"),
        ),
    ],
)
def test_discovered_categories_prefer_exact_designations_regardless_of_menu_order(
    query, entries, expected
):
    for links in (entries, tuple(reversed(entries))):
        nav = (
            "<nav data-specialist-categories>"
            + "".join(f'<a href="/{route}">{name}</a>' for name, route in links)
            + "</nav>"
        )
        html = '<div id="product-search-no-matches"></div>' + nav
        parsed = parse_page(observation(f"{BASE_URL}/recherche?s={query}", html))
        assert ranked_categories(query, parsed.category_links) == tuple(
            f"{BASE_URL}/{route}" for route in expected
        )
