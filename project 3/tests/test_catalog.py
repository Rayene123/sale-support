"""Drive the same LangGraph catalog flow across different retailer departments."""

from datetime import datetime, timezone
from html import escape

import pytest

from specialist_agent.chat import parse_turn
from specialist_agent.contracts import PageObservation, Requirements
from specialist_agent.coordinator import open_coordinator
from specialist_agent.researcher import TunisianetResearcher
from specialist_agent.tunisianet import BASE_URL, page_target, parse_page
from specialist_agent.verifier import CatalogVerifier


def detail(url, title, label, value, price="249,900 DT"):
    return f"""
    <link rel="canonical" href="{url}">
    <main>
      <h1 itemprop="name">{escape(title)}</h1>
      <div class="current-price"><span itemprop="price">{price}</span></div>
      <link itemprop="availability" href="https://schema.org/InStock">
      <dl class="product-features"><dt>{escape(label)}</dt><dd>{escape(value)}</dd></dl>
    </main>
    """


def observe(coordinator, pending, html):
    return coordinator.observe(
        PageObservation(
            case_id=pending.case_id,
            revision=pending.revision,
            action_id=pending.action_id,
            url=pending.url,
            html=html,
            captured_at=datetime.now(timezone.utc),
        )
    )


@pytest.mark.parametrize(
    "request_text,path,title,label,value,field",
    [
        (
            "Find a monitor with refresh rate >= 144 Hz under 850 TND",
            "ecran-pc/101-aero.html",
            "Écran AERO",
            "Taux de rafraîchissement",
            "165 Hz",
            "spec_refresh_rate",
        ),
        (
            "Find a coffee machine with pressure >= 15 bar",
            "cafetiere-tunisie/102-coffee.html",
            "Machine à café BEKO",
            "Pression de la pompe",
            "15 bar",
            "spec_pressure",
        ),
        (
            "Find a laptop with memory >= 16 GB",
            "pc-portable/103-laptop.html",
            "PC portable Lenovo",
            "Mémoire RAM",
            "16 Go DDR5",
            "spec_memory",
        ),
        (
            "Find a printer with vitesse d'impression >= 20 ppm",
            "imprimante/104-laser.html",
            "Imprimante laser",
            "Vitesse d’impression",
            "22 ppm",
            "spec_vitesse_d_impression",
        ),
        (
            "Find a toy with âge recommandé: 6 ans",
            "jeux/jouets/105-puzzle.html",
            "Jouet Puzzle",
            "Âge recommandé",
            "À partir de 6 ans",
            "spec_age_recommande",
        ),
        (
            "Panier de rangement",
            "maison/106-rangement.html",
            "Panier de rangement pliable",
            "Matière",
            "Polyester",
            "spec_matiere",
        ),
        (
            "Find a bicycle with nombre de vitesses >= 7",
            "velo/107-city.html",
            "Bicycle City",
            "Nombre de vitesses",
            "8",
            "spec_nombre_de_vitesses",
        ),
    ],
)
def test_catalog_search_runs_listing_to_verified_detail(
    request_text, path, title, label, value, field
):
    url = f"{BASE_URL}/{path}"
    product_id = path.rsplit("/", 1)[1].split("-", 1)[0]
    requirements = parse_turn(request_text, None)["requirements"]
    with open_coordinator(
        ":memory:", TunisianetResearcher(), CatalogVerifier()
    ) as coordinator:
        case = coordinator.start(requirements)
        assert case.pending.operation == "browse"
        assert case.pending.url.startswith(f"{BASE_URL}/recherche?s=")
        case = observe(
            coordinator,
            case.pending,
            f"""
          <main><div id="js-product-list">
            <article data-id-product="{product_id}">
              <h2 class="product-title"><a href="{url}">{escape(title)}</a></h2>
            </article>
          </div></main>
        """,
        )
        assert case.pending.url == url and not case.match_ids
        case = observe(coordinator, case.pending, detail(url, title, label, value))
        assert case.match_ids == (product_id,)
        verified = {
            finding.field for finding in case.findings if finding.verdict == "pass"
        }
        assert {field, "product_title", "price_millimes", "in_stock"} <= verified
        assert all(
            finding.evidence_ids
            for finding in case.findings
            if finding.verdict == "pass"
        )


def test_explicit_listing_keeps_unverified_requirement_and_does_not_search_elsewhere():
    url = f"{BASE_URL}/refrigerateur-tunisie/75979-refrigerateur-biolux.html"
    turn = parse_turn(f"{url} with volume >= 350 L", None)
    with open_coordinator(
        ":memory:", TunisianetResearcher(), CatalogVerifier()
    ) as coordinator:
        case = coordinator.start(turn["requirements"], start_url=turn["start_url"])
        case = observe(
            coordinator,
            case.pending,
            detail(url, "Réfrigérateur", "Volume net", "sans précision"),
        )
        assert case.status == "inconclusive" and not case.match_ids
        assert case.pages_scheduled == 1
        assert any(
            f.field == "spec_volume" and f.verdict == "unknown" for f in case.findings
        )


def test_category_and_brand_routes_and_scoped_pagination():
    page = f"{BASE_URL}/255_krups?order=product.price.desc&q=Couleur-Noir"
    assert page_target(page) == page
    assert page_target(f"{BASE_URL}/328-accessoires-maison") is not None
    assert page_target(f"{BASE_URL}/commande") is None
    assert page_target(f"{BASE_URL}/foo%2fbar/109-product.html") is None
    result = parse_page(
        PageObservation(
            case_id="example",
            revision=1,
            action_id="browse",
            url=page,
            captured_at=datetime.now(timezone.utc),
            html=f"""
        <main><div id="js-product-list">
            <article data-id-product="109"><h2 class="product-title">
              <a href="/maison/109-balai.html">Balai</a></h2></article>
        </div><nav class="pagination">
          <a class="next" href="{page}&amp;page=2">Suivant</a>
          <a rel="next" href="/255_krups?page=3">Wrong facet</a>
        </nav></main>
        """,
        )
    )
    assert result.next_pages == (f"{page}&page=2",)


def test_category_discovery_uses_shopping_subject_even_with_broad_retrieval_query():
    menu = """<nav data-specialist-categories>
      <a href="/9100-phones">Téléphone Portable</a>
      <a href="/9102-catalogue">Smartphones</a>
    </nav>"""
    with open_coordinator(
        ":memory:", TunisianetResearcher(), CatalogVerifier()
    ) as coordinator:
        case = coordinator.start(
            Requirements(
                query="téléphone portable",
                subject="smartphone",
                max_price_millimes=1_000_000,
            )
        )
        case = observe(
            coordinator,
            case.pending,
            '<div id="product-search-no-matches"></div>' + menu,
        )
        assert case.pending.url == f"{BASE_URL}/9102-catalogue?order=product.price.asc"


def test_catalog_can_try_another_discovered_category_after_empty_results():
    menu = """<nav data-specialist-categories>
      <a href="/9200-jardin">Tondeuses électriques</a>
      <a href="/9201-gazon">Tondeuses</a>
    </nav>"""
    empty = '<div id="product-search-no-matches"></div>'
    with open_coordinator(
        ":memory:", TunisianetResearcher(), CatalogVerifier()
    ) as coordinator:
        case = coordinator.start(Requirements(query="tondeuse"))
        case = observe(coordinator, case.pending, empty + menu)
        assert case.pending.url == f"{BASE_URL}/9201-gazon"
        case = observe(coordinator, case.pending, empty)
        assert case.pending.url == f"{BASE_URL}/9200-jardin"
