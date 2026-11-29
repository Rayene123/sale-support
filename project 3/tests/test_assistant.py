"""The model drives each step through tools; rules only guard pages and prices."""

import json
from html import escape

from specialist_agent.agent_model import ModelUnavailable
from specialist_agent.assistant import amounts_in, claims_supported
from specialist_agent.local_api import open_bridge
from specialist_agent.tunisianet import BASE_URL

from test_catalog import detail, observe
from test_conversation import resume, start

PHONE = f"{BASE_URL}/smartphone-tunisie/77001-lesia-young-1.html"


def card(ident, title, price, summary=""):
    url = f"{BASE_URL}/pc-portable/{ident}-fixture.html"
    return (
        f'<article data-id-product="{ident}"><h2 class="product-title">'
        f'<a href="{url}">{escape(title)}</a></h2>'
        f'<div class="product-price-and-shipping"><span class="price">{price}</span></div>'
        f'<div class="listds">{escape(summary)}</div></article>'
    ), url


def listing_page(cards, *, slider=True, categories=()):
    nav = (
        '<nav data-specialist-price data-label="Prix" data-unit="DT" data-min="0" data-max="20000"></nav>'
        if slider
        else ""
    )
    links = "".join(f'<a href="{BASE_URL}{path}">{label}</a>' for path, label in categories)
    menu = f"<nav data-specialist-categories>{links}</nav>" if links else ""
    return f'<main><div id="js-product-list">{"".join(cards)}</div></main>{nav}{menu}'


def cart_html(name, url, price):
    return f"""
    <section class="cart-grid"><div class="cart-overview js-cart"><ul class="cart-items"><li class="cart-item">
      <div class="product-line-info"><a class="label" href="{url}">{name}</a></div>
      <div class="product-line-info product-price"><div class="current-price"><span class="price">{price}</span></div></div>
      <div class="product-line-actions"><input class="js-cart-line-product-quantity" value="1">
      <span class="product-price"><strong>{price}</strong></span></div></li></ul></div>
      <div class="cart-summary-totals"><div class="cart-total"><span class="value">{price}</span></div></div>
    </section>"""


class Script:
    """A stand-in for the local model that follows a fixed plan."""

    model = "fixture-model"
    last_seconds = 0.1

    def __init__(self, *steps):
        self.steps = list(steps)
        self.seen = []

    def ready(self):
        return True

    def status(self):
        return {"model": self.model, "ok": True, "status": "ready", "last_step_seconds": 0.1}

    def chat(self, messages, tools):
        names = [t["function"]["name"] for t in tools or ()]
        first = not any(m.get("role") == "assistant" for m in messages[2:])
        self.seen.append((messages, names))
        step = self.steps.pop(0)
        if isinstance(step, Exception):
            raise step
        if callable(step):
            step = step(messages)
        if isinstance(step, str):
            return {"content": step, "tool_calls": []}
        calls = [{"name": n, "arguments": dict(a)} for n, a in step]
        research = [c for c in calls if c["name"] != "answer"]
        if first and research and not _is_plan(step):
            # Scripts that do not test planning plan one part on their first call.
            research[0]["arguments"].setdefault("plan", {"parts": [{"need": messages[-1]["content"]}]})
        return {"content": "", "tool_calls": calls}


def _is_plan(step):
    return isinstance(step, list) and any(name == "plan" or "plan" in args for name, args in step)


def call(name, **arguments):
    return (name, arguments)


def tool_results(messages):
    return [json.loads(m["content"]) for m in messages if m["role"] == "tool" and m.get("tool_name") != "plan"]


def drive(bridge, turn, pages, reads):
    """Serve each page read from `pages` until the turn answers."""
    while turn.get("pending"):
        if turn["pending"] == "cart":
            turn = resume(bridge, turn, "cart", html=pages["cart"])
            continue
        case = bridge.coordinator.get(turn["case"]["case_id"])
        while case.pending:
            reads.append(case.pending.url)
            case = observe(bridge.coordinator, case.pending, pages[case.pending.url])
        turn = resume(bridge, turn, "case", case_id=case.case_id)
    return turn


LAPTOPS = [
    card(901, "PC Portable Lenovo IdeaPad Slim 5 i7 13è Gén 16Go 512Go SSD", "2 899,000 DT", "Intel Core i7-13620H, 16 Go, 512 Go SSD, 15.6 FHD"),
    card(902, "PC Portable HP 250 G9 i5 12è Gén 8Go 512Go", "1 699,000 DT", "Intel Core i5-1235U, 8 Go"),
    card(903, "PC Portable Asus Vivobook Go Celeron 4Go", "1 099,000 DT", "Celeron N4500, 4 Go"),
]


def test_the_model_drives_a_near_budget_laptop_search_with_the_site_price_filter():
    model = Script(
        [call("search_products", query="pc portable", max_price_tnd=3000, sort="price_high_to_low")],
        [call("open_product", product="901"), call("open_product", product="902")],
        [call("answer", message="Je vous conseille le Lenovo IdeaPad Slim 5 à 2 899 DT : i7 13e génération et 16 Go de RAM, bien plus puissant que le HP 250 G9 à 1 699 DT.", product_ids=["901", "902"])],
    )
    unfiltered = f"{BASE_URL}/recherche?s=pc+portable&order=product.price.desc"
    filtered = f"{BASE_URL}/recherche?s=pc+portable&order=product.price.desc&q=Prix-DT-0-3000"
    pages = {
        unfiltered: listing_page([card(990, "PC Portable Gamer MSI 32Go", "7 499,000 DT")[0]]),
        filtered: listing_page([c for c, _ in LAPTOPS]),
        LAPTOPS[0][1]: detail(LAPTOPS[0][1], "PC Portable Lenovo IdeaPad Slim 5", "Processeur", "Intel Core i7-13620H", "2 899,000 DT"),
        LAPTOPS[1][1]: detail(LAPTOPS[1][1], "PC Portable HP 250 G9", "Processeur", "Intel Core i5-1235U", "1 699,000 DT"),
    }
    reads = []
    with open_bridge(":memory:", agent=model) as bridge:
        turn = start(bridge, "je cherche un pc portable à moins de trois mille dinars")
        answer = drive(bridge, turn, pages, reads)
    # The site exposed its price slider, so the filtered page was read next.
    assert reads[:2] == [unfiltered, filtered]
    assert reads[2:] == [LAPTOPS[0][1], LAPTOPS[1][1]]
    listing = tool_results(model.seen[1][0])[0]
    assert listing["price_filter"] == "applied by Tunisianet"
    assert [r["id"] for r in listing["results"]] == ["901", "902", "903"]
    assert "i7-13620H" in listing["results"][0]["summary"]
    product = tool_results(model.seen[2][0])[-1]
    assert product["price"] == "1 699 DT" and product["availability"] == "in stock"
    assert any("i5-1235U" in spec for spec in product["specs"])
    assert answer["reply"].startswith("Je vous conseille le Lenovo")
    cards = answer["answer"]["cards"]
    assert [c["title"] for c in cards] == ["PC Portable Lenovo IdeaPad Slim 5", "PC Portable HP 250 G9"]
    assert cards[0]["facts"][0]["field"] == "price_millimes" and cards[0]["facts"][0]["value"] == 2_899_000


def test_an_empty_search_goes_back_to_the_model_instead_of_ending_the_turn():
    fridge = card(950, "Réfrigérateur Samsung No Frost 385L Inox", "2 499,000 DT")

    def retry(messages):
        assert "No products" in tool_results(messages)[-1]["note"]
        return [call("search_products", query="réfrigérateur", max_price_tnd=10000, sort="price_high_to_low")]

    model = Script(
        [call("search_products", query="refrigirator", max_price_tnd=10000)],
        retry,
        [call("answer", message="The best choice under 10 000 DT is the Réfrigérateur Samsung No Frost 385L at 2 499 DT (listed price).")],
    )
    empty = '<main><div id="products"><p>Aucun produit ne correspond à votre recherche</p></div></main>'
    pages = {
        f"{BASE_URL}/recherche?s=refrigirator": empty,
        f"{BASE_URL}/recherche?s=r%C3%A9frig%C3%A9rateur&order=product.price.desc": listing_page([fridge[0]], slider=False),
    }
    reads = []
    with open_bridge(":memory:", agent=model) as bridge:
        answer = drive(bridge, start(bridge, "ok now i want a refrigirator under 10000DT"), pages, reads)
    assert len(reads) == 2
    assert tool_results(model.seen[2][0])[-1]["price_filter"].startswith("not applied")
    assert "2 499 DT" in answer["reply"]


def test_invented_prices_are_sent_back_once_then_replaced_by_a_summary():
    laptops = listing_page([c for c, _ in LAPTOPS], slider=False)
    url = f"{BASE_URL}/recherche?s=pc+portable"
    for second, expected in (
        ("The Lenovo IdeaPad Slim 5 is listed at 2 899 DT.", "The Lenovo IdeaPad Slim 5 is listed at 2 899 DT."),
        ("The Lenovo costs 2 100 DT.", "Here is what I read on Tunisianet:"),
    ):
        model = Script(
            [call("search_products", query="pc portable")],
            [call("answer", message="The Lenovo costs only 2 500 DT today.")],
            [call("answer", message=second)],
        )
        with open_bridge(":memory:", agent=model) as bridge:
            answer = drive(bridge, start(bridge, "find a laptop"), {url: laptops}, [])
        assert "2 500 DT" in model.seen[2][0][-1]["content"]
        assert answer["reply"].startswith(expected)


def test_the_model_can_only_open_pages_the_site_linked():
    model = Script(
        [call("open_product", product="123456")],
        lambda messages: [call("answer", message="Je dois d'abord chercher ce produit.")] if "Unknown product" in tool_results(messages)[-1]["error"] else "?",
    )
    with open_bridge(":memory:", agent=model) as bridge:
        answer = start(bridge, "ouvre le produit 123456")
    assert answer["pending"] is None
    assert answer["reply"] == "Je dois d'abord chercher ce produit."


def test_a_charger_question_reads_the_cart_then_judges_compatibility_from_pages():
    charger = (
        f'<article data-id-product="66001"><h2 class="product-title"><a href="{BASE_URL}/chargeur/66001-chargeur-usb-c.html">'
        "Chargeur Secteur USB Type-C 20W</a></h2>"
        '<div class="product-price-and-shipping"><span class="price">29,000 DT</span></div></article>'
    )
    charger_url = f"{BASE_URL}/chargeur/66001-chargeur-usb-c.html"

    def search(messages):
        cart = tool_results(messages)[-1]
        assert cart["items"][0]["name"].startswith("Smartphone Lesia Young 1")
        return [call("open_product", product="77001"), call("search_products", query="chargeur type-c")]

    model = Script(
        [call("read_cart")],
        search,
        [call("open_product", product="66001")],
        [call("answer", message="Le Chargeur USB Type-C 20W (29 DT) est probablement compatible : votre Lesia Young 1 se charge en USB Type-C. Vérifiez que le câble fourni est bien Type-C.", product_ids=["66001"])],
    )
    pages = {
        "cart": cart_html("Smartphone Lesia Young 1 | 2Go / 16Go | Violet", PHONE, "176,500 DT"),
        PHONE: detail(PHONE, "Smartphone Lesia Young 1", "Connectique", "USB Type-C", "176,500 DT"),
        f"{BASE_URL}/recherche?s=chargeur+type-c": listing_page([charger], slider=False),
        charger_url: detail(charger_url, "Chargeur Secteur USB Type-C 20W", "Connecteur", "USB Type-C", "29,000 DT"),
    }
    reads = []
    with open_bridge(":memory:", agent=model) as bridge:
        answer = drive(bridge, start(bridge, "trouve-moi un chargeur compatible pour mon téléphone"), pages, reads)
    assert reads == [PHONE, f"{BASE_URL}/recherche?s=chargeur+type-c", charger_url]
    phone = tool_results(model.seen[2][0])[1]
    assert any("USB Type-C" in spec for spec in phone["specs"])
    assert "probablement compatible" in answer["reply"]
    assert answer["answer"]["cards"][0]["url"] == charger_url


def test_a_follow_up_turn_remembers_products_and_the_cart():
    laptops = listing_page([c for c, _ in LAPTOPS], slider=False)
    url = f"{BASE_URL}/recherche?s=pc+portable"
    first = Script([call("search_products", query="pc portable")], [call("answer", message="Three laptops are listed.")])
    with open_bridge(":memory:", agent=first) as bridge:
        answer = drive(bridge, start(bridge, "show me laptops"), {url: laptops}, [])
        bridge.conversation.model = Script([call("answer", message="The HP 250 G9 is listed at 1 699 DT.")])
        follow = start(bridge, "how much is the HP one?", prior_turn_id=answer["turn_id"])
        messages = bridge.conversation.model.seen[0][0]
    # The instructions never change; earlier turns travel in the context message after them.
    from specialist_agent.assistant import SYSTEM

    assert messages[0]["content"] == SYSTEM
    assert "902: PC Portable HP 250 G9" in messages[1]["content"]
    assert "- Shopper: show me laptops\n- You: Three laptops are listed." in messages[1]["content"]
    assert messages[2]["content"] == "how much is the HP one?"
    assert follow["reply"] == "The HP 250 G9 is listed at 1 699 DT."


def test_without_a_running_model_the_rule_pipeline_answers():
    model = Script(ModelUnavailable("Ollama is not running"))
    with open_bridge(":memory:", agent=model) as bridge:
        turn = start(bridge, "Find a printer under 500 DT")
        assert turn["pending"] == "case"
        assert turn["case"]["requirements"]["max_price_millimes"] == 500_000
        status, health = bridge.dispatch("GET", "/v1/health", {})
    assert health["mode"] == "assistant"


def test_price_claims_accept_every_written_format():
    assert {2_899_000} <= amounts_in("2 899,000 DT") & amounts_in("2,899.000 DT") & amounts_in("2899 DT")
    assert 3_000_000 in amounts_in("3k DT")
    assert claims_supported("Il coûte 2 899 DT, soit 101 DT sous votre budget de 3 000 DT.", {2_899_000, 3_000_000}) == []
    assert claims_supported("Only 1 999 DT!", {2_899_000}) == ["1 999 DT"]


def test_tool_calls_written_as_text_are_recovered():
    from specialist_agent.agent_model import _calls_in_text

    calls, rest = _calls_in_text('<tool_call>{"name": "search_products", "arguments": {"query": "chargeur"}}</tool_call>')
    assert calls == [{"name": "search_products", "arguments": {"query": "chargeur"}}] and rest == ""
    assert _calls_in_text('{"name": "read_cart", "arguments": {}}')[0] == [{"name": "read_cart", "arguments": {}}]
    assert _calls_in_text("Bonjour !") == ([], "Bonjour !")


def test_the_offline_model_check_serves_readable_sample_pages():
    from specialist_agent import agent_check

    model = Script(
        [call("read_cart")],
        [call("search_products", query="chargeur")],
        lambda messages: [call("open_product", product=tool_results(messages)[-1]["results"][0]["id"])],
        [call("answer", message="The USB Type-C 20W charger at 29 DT is likely compatible with your phone.", product_ids=["661"])],
    )
    with open_bridge(":memory:", agent=model) as bridge:
        turn = agent_check.run(bridge, "find me a charger for the phone in my cart")
    assert tool_results(model.seen[1][0])[0]["items"][0]["name"].startswith("Smartphone Lesia")
    assert len(tool_results(model.seen[2][0])[-1]["results"]) == 3
    assert turn["answer"]["cards"][0]["facts"][0]["value"] == 29_000


def test_a_stated_plan_without_a_tool_call_is_sent_back_for_the_next_step():
    fridge = card(950, "Réfrigérateur Samsung No Frost 385L Inox", "2 499,000 DT")
    url = f"{BASE_URL}/recherche?s=r%C3%A9frig%C3%A9rateur"
    model = Script(
        "Je vais maintenant chercher un réfrigérateur.",
        lambda messages: [call("search_products", query="réfrigérateur")] if any("without calling a tool" in m["content"] for m in messages[-2:]) else "?",
        [call("answer", message="Le Samsung No Frost 385L est affiché à 2 499 DT.")],
    )
    with open_bridge(":memory:", agent=model) as bridge:
        answer = drive(bridge, start(bridge, "un frigo"), {url: listing_page([fridge[0]], slider=False)}, [])
    assert answer["reply"] == "Le Samsung No Frost 385L est affiché à 2 499 DT."


def test_an_invented_category_id_is_refused_with_the_real_list():
    url = f"{BASE_URL}/recherche?s=pc+portable"
    page = listing_page([c for c, _ in LAPTOPS], slider=False, categories=[("/301-pc-portable", "PC Portable")])
    model = Script(
        [call("search_products", query="pc portable")],
        [call("open_category", category="c9")],
        lambda messages: [call("answer", message=tool_results(messages)[-1]["error"])],
    )
    with open_bridge(":memory:", agent=model) as bridge:
        answer = drive(bridge, start(bridge, "laptops"), {url: page}, [])
    assert "Categories listed so far: c1 (PC Portable)" in answer["reply"]


def test_cards_follow_the_products_a_reply_names_without_ids():
    laptops = listing_page([c for c, _ in LAPTOPS], slider=False)
    url = f"{BASE_URL}/recherche?s=pc+portable"
    model = Script(
        [call("search_products", query="pc portable")],
        [call("open_product", product="901")],
        [call("answer", message="Le Lenovo IdeaPad Slim 5 à 2 899 DT est le meilleur choix ; le HP 250 G9 coûte moins cher.")],
    )
    pages = {url: laptops, LAPTOPS[0][1]: detail(LAPTOPS[0][1], "PC Portable Lenovo IdeaPad Slim 5", "Processeur", "i7", "2 899,000 DT")}
    with open_bridge(":memory:", agent=model) as bridge:
        answer = drive(bridge, start(bridge, "pc portable"), pages, [])
    titles = [c["title"] for c in answer["answer"]["cards"]]
    assert titles[0] == "PC Portable Lenovo IdeaPad Slim 5"
    assert titles[1].startswith("PC Portable HP 250 G9")


# ---- 0.8.0: plan, search mechanics, answer gate ------------------------------

from specialist_agent.assistant import language_of, search_variants, spec_text, split_specs, term_met  # noqa: E402


def paged(cards, next_url=None):
    link = f'<nav class="pagination"><a rel="next" href="{next_url}">Suivant</a></nav>' if next_url else ""
    return f'<main><div id="js-product-list">{"".join(cards)}</div>{link}</main>'


GAMING = [
    card(801, "PC Portable Gamer MSI Katana 15 i7 13è Gén 32Go RTX 4070", "5 999,000 DT", "Écran 15.6 FHD 144Hz, 32 Go, NVIDIA GeForce RTX 4070 8 Go"),
    card(802, "PC Portable Gamer ASUS TUF A15 Ryzen 7 16Go RTX 4060", "4 299,000 DT", "Écran 15.6 FHD 144Hz, 16 Go, NVIDIA GeForce RTX 4060"),
    card(803, "PC Portable Gamer MSI Thin GF63 i5 12è Gén 16Go RTX3050", "2 799,000 DT", "Écran 15.6 FHD 144Hz, 16 Go, NVIDIA GeForce RTX 3050 4 Go"),
    card(804, "PC Portable Gamer Lenovo LOQ i5 13è Gén 32Go RTX 3050", "3 199,000 DT", "Écran 15.6 FHD 144Hz, 32 Go, NVIDIA GeForce RTX 3050 6 Go"),
]
MONITORS = [
    card(701, "Écran Gamer MSI MAG 275F 27\" Full HD 180Hz", "439,000 DT", "27 pouces, IPS, 180 Hz, 0.5 ms"),
    card(702, "Écran ASUS ProArt PA278QV 27\" 75Hz", "1 099,000 DT", "27 pouces, IPS, 75 Hz"),
]


def test_spec_words_match_however_the_store_writes_them():
    assert spec_text("PC Portable RTX3050 16Go") == "pc portable rtx 3050 16 go"
    assert term_met("RTX 3050", "NVIDIA GeForce RTX3050 4 Go")
    assert term_met("32 GB", "Mémoire 32 Go DDR5") and not term_met("32 GB", "16Go 512Go SSD")
    assert term_met("144 Hz|165 Hz", "Écran 15.6 FHD 165Hz")
    assert split_specs("pc portable gamer rtx3050 ram 32go") == ("pc portable gamer ram", ["rtx 3050", "32 go"])
    assert search_variants("pc portable gamer rtx3050") == [
        "pc portable gamer rtx 3050", "pc portable gamer", "pc portable", "pc",
    ]
    assert language_of("The MSI is the best pick for you, and it has 32 GB.") == "en"
    assert language_of("Le MSI est le meilleur choix pour vous, avec 32 Go.") == "fr"
    assert language_of("MSI Katana 15") is None


def test_an_empty_spec_search_is_retried_in_code_and_the_spec_becomes_a_filter():
    first = f"{BASE_URL}/recherche?s=pc+portable+gamer+rtx3050"
    spaced = f"{BASE_URL}/recherche?s=pc+portable+gamer+rtx+3050"
    plain = f"{BASE_URL}/recherche?s=pc+portable+gamer"
    page2 = f"{BASE_URL}/recherche?s=pc+portable+gamer&page=2"
    empty = '<main><div id="products"><p>Aucun produit</p></div></main>'
    pages = {
        first: empty,
        spaced: empty,
        plain: paged([GAMING[0][0], GAMING[1][0]], page2),
        page2: paged([GAMING[2][0], GAMING[3][0]]),
    }
    model = Script(
        [call("search_products", query="pc portable gamer rtx3050")],
        [call("answer", message="The Lenovo LOQ (3 199 DT) and the MSI Thin GF63 (2 799 DT) both have an RTX 3050.", picks=[{"part": 1, "product_ids": ["804", "803"]}])],
    )
    reads = []
    with open_bridge(":memory:", agent=model) as bridge:
        answer = drive(bridge, start(bridge, "find a gaming laptop with an RTX 3050"), pages, reads)
    assert reads == [first, spaced, plain, page2]
    result = tool_results(model.seen[1][0])[-1]
    assert result["tried"] == ["pc portable gamer rtx3050 → 0 results", "pc portable gamer rtx 3050 → 0 results"]
    assert result["require"] == ["rtx 3050"] and result["pages_read"] == 2
    assert [m["id"] for m in result["matches"]] == ["803", "804"]
    assert [c["title"] for c in answer["answer"]["cards"]] == [GAMING[3][0].split(">")[3].split("<")[0], GAMING[2][0].split(">")[3].split("<")[0]]


def test_require_reads_every_page_and_returns_the_closest_with_what_they_miss():
    url = f"{BASE_URL}/recherche?s=pc+portable+gamer"
    page2 = f"{BASE_URL}/recherche?s=pc+portable+gamer&page=2"
    pages = {url: paged([GAMING[0][0], GAMING[1][0]], page2), page2: paged([GAMING[2][0]])}
    model = Script(
        [call("search_products", query="pc portable gamer", require=["RTX 3050", "64 Go"])],
        [call("answer", message="No laptop has both an RTX 3050 and 64 GB; the closest is the MSI Thin GF63 at 2 799 DT, with 16 GB.")],
    )
    with open_bridge(":memory:", agent=model) as bridge:
        drive(bridge, start(bridge, "laptop rtx 3050 64gb"), pages, [])
    result = tool_results(model.seen[1][0])[-1]
    assert result["matches"] == [] and result["pages_read"] == 2 and result["products_checked"] == 3
    assert result["closest"][0]["id"] == "803" and result["closest"][0]["misses"] == ["64 Go"]
    assert "No product matched" in result["note"]


def test_the_plan_splits_parts_and_the_gate_sends_back_a_reply_that_drops_one():
    plain = f"{BASE_URL}/recherche?s=pc+portable+gamer"
    screens = f"{BASE_URL}/recherche?s=%C3%A9cran+gamer"
    pages = {plain: paged([GAMING[3][0]]), screens: paged([m for m, _ in MONITORS])}
    plan = {"language": "en", "parts": [
        {"need": "gaming laptop", "must": ["RTX 3050", "32 GB RAM"]},
        {"need": "144 Hz monitor", "must": ["144 Hz or more"], "goes_with": "the laptop"},
    ]}

    def second_try(messages):
        assert "part 1 (gaming laptop)" in messages[-1]["content"]
        # Ids in the text are removed in code and never cost a rewrite.
        assert "product ids" not in messages[-1]["content"]
        return [call("answer", message="For the laptop, the Lenovo LOQ (3 199 DT) has an RTX 3050 and 32 GB. For the monitor, the MSI MAG 275F (439 DT) runs at 180 Hz.",
                     picks=[{"part": 1, "product_ids": ["804"]}, {"part": 2, "product_ids": ["701", "702"]}])]

    model = Script(
        [call("search_products", query="pc portable gamer", require=["RTX 3050", "32 Go"], plan=plan), call("search_products", query="écran gamer", require=["144 Hz|165 Hz|180 Hz"])],
        [call("answer", message="For the monitor, the MSI MAG 275F (ID 701) at 439 DT runs at 180 Hz.", picks=[{"part": 2, "product_ids": ["701"]}])],
        second_try,
    )
    with open_bridge(":memory:", agent=model) as bridge:
        answer = drive(bridge, start(bridge, "find me a gaming laptop with 32 GB and an RTX 3050, and a 144Hz monitor that goes with it"), pages, [])
        trace = bridge.conversation.trace(answer["turn_id"])
    assert "Plan saved. Part 1: gaming laptop (must: RTX 3050, 32 GB RAM); Part 2: 144 Hz monitor" in model.seen[1][0][4]["content"]
    # Two model steps before the gate: the plan cost none of its own.
    assert len(model.seen) == 3
    assert trace["plan"]["parts"][1]["goes_with"] == "the laptop" and trace["build"]
    assert answer["reply"].startswith("For the laptop, the Lenovo LOQ")
    # The ProArt was picked but the reply never names it, so it gets no card.
    assert [c["url"] for c in answer["answer"]["cards"]] == [GAMING[3][1], MONITORS[0][1]]


def test_a_reply_in_the_wrong_language_goes_back_once():
    url = f"{BASE_URL}/recherche?s=pc+portable"
    # A model that still calls a separate plan tool is served too.
    model = Script(
        [call("plan", language="en", parts=[{"need": "laptop"}])],
        [call("search_products", query="pc portable")],
        [call("answer", message="Le Lenovo IdeaPad Slim 5 est le meilleur choix pour vous, avec 16 Go.")],
        lambda messages: [call("answer", message="The Lenovo IdeaPad Slim 5 is the best pick for you, with 16 GB.")] if "write the whole reply in English" in messages[-1]["content"] else "?",
    )
    with open_bridge(":memory:", agent=model) as bridge:
        answer = drive(bridge, start(bridge, "find me a laptop"), {url: listing_page([c for c, _ in LAPTOPS], slider=False)}, [])
    assert answer["reply"].startswith("The Lenovo IdeaPad Slim 5 is the best pick")


def test_a_cut_off_reply_is_rewritten_and_never_sent_half_written():
    class Cut(Script):
        def chat(self, messages, tools):
            result = super().chat(messages, tools)
            if result["content"].startswith("cut:"):
                return {"content": result["content"][4:], "tool_calls": [], "stopped": "length"}
            return result

    url = f"{BASE_URL}/recherche?s=pc+portable"
    model = Cut(
        [call("search_products", query="pc portable")],
        "cut:The Lenovo IdeaPad Slim 5 is the best pick and regarding the",
        lambda messages: [call("answer", message="The Lenovo IdeaPad Slim 5 is the best pick.")] if "cut off" in messages[-1]["content"] else "?",
    )
    with open_bridge(":memory:", agent=model) as bridge:
        answer = drive(bridge, start(bridge, "laptop"), {url: listing_page([c for c, _ in LAPTOPS], slider=False)}, [])
    assert answer["reply"] == "The Lenovo IdeaPad Slim 5 is the best pick."


def test_an_accessory_search_reads_the_phone_first_and_gets_no_card_for_it():
    charger_url = f"{BASE_URL}/chargeur/66001-chargeur-usb-c.html"
    charger = (
        f'<article data-id-product="66001"><h2 class="product-title"><a href="{charger_url}">'
        "Chargeur Secteur USB Type-C 20W</a></h2>"
        '<div class="product-price-and-shipping"><span class="price">29,000 DT</span></div></article>'
    )
    model = Script(
        [call("read_cart")],
        [call("search_products", query="chargeur")],
        [call("answer", message="The Lesia Young 1 page does not list its charging port. The Chargeur Secteur USB Type-C 20W (ID: 66001) at 29 DT suits a USB-C phone; check the port before you buy.", product_ids=["77001", "66001"])],
    )
    search = f"{BASE_URL}/recherche?s=chargeur"
    pages = {
        "cart": cart_html("Smartphone Lesia Young 1 | 2Go / 16Go | Violet", PHONE, "176,500 DT"),
        PHONE: detail(PHONE, "Smartphone Lesia Young 1", "Batterie", "3000 mAh", "176,500 DT"),
        search: listing_page([charger], slider=False),
    }
    reads = []
    with open_bridge(":memory:", agent=model) as bridge:
        answer = drive(bridge, start(bridge, "find me a charger for the phone in my cart"), pages, reads)
    # The model searched straight away; the phone page was read before the search ran.
    assert reads == [PHONE, search]
    assert [c["url"] for c in answer["answer"]["cards"]] == [charger_url]
    # The id came out of the text in code, with no extra model step.
    assert "ID" not in answer["reply"] and not model.steps


def test_queued_product_pages_are_loaded_ahead_and_a_repeated_call_reads_nothing():
    url = f"{BASE_URL}/recherche?s=pc+portable"
    pages = {
        url: listing_page([c for c, _ in LAPTOPS], slider=False),
        LAPTOPS[0][1]: detail(LAPTOPS[0][1], "PC Portable Lenovo IdeaPad Slim 5", "Processeur", "i7", "2 899,000 DT"),
        LAPTOPS[1][1]: detail(LAPTOPS[1][1], "PC Portable HP 250 G9", "Processeur", "i5", "1 699,000 DT"),
    }
    prefetched = []

    class Watch(Script):
        def chat(self, messages, tools):
            return super().chat(messages, tools)

    model = Watch(
        [call("search_products", query="pc portable")],
        [call("open_product", product="901"), call("open_product", product="902")],
        [call("search_products", query="pc portable")],
        lambda messages: [call("answer", message="The Lenovo IdeaPad Slim 5 at 2 899 DT.")] if "already made this exact call" in messages[-1]["content"] else "?",
    )
    reads = []
    with open_bridge(":memory:", agent=model) as bridge:
        turn = start(bridge, "laptop")
        while turn.get("pending"):
            case = bridge.coordinator.get(turn["case"]["case_id"])
            prefetched.append(list(case.prefetch_urls))
            while case.pending:
                reads.append(case.pending.url)
                case = observe(bridge.coordinator, case.pending, pages[case.pending.url])
            turn = resume(bridge, turn, "case", case_id=case.case_id)
    assert reads == [url, LAPTOPS[0][1], LAPTOPS[1][1]]
    assert prefetched[1] == [LAPTOPS[1][1]]
    assert turn["reply"] == "The Lenovo IdeaPad Slim 5 at 2 899 DT."


def test_the_plan_rides_with_the_first_tool_calls_at_no_extra_model_step():
    url = f"{BASE_URL}/recherche?s=pc+portable"
    model = Script(
        [call("search_products", query="pc portable", plan={"language": "en", "parts": [{"need": "laptop"}]})],
        [call("answer", message="The Lenovo IdeaPad Slim 5 is listed at 2 899 DT.")],
    )
    reads = []
    with open_bridge(":memory:", agent=model) as bridge:
        answer = drive(bridge, start(bridge, "a laptop"), {url: listing_page([c for c, _ in LAPTOPS], slider=False)}, reads)
        trace = bridge.conversation.trace(answer["turn_id"])
    assert len(model.seen) == 2 and reads == [url]
    roles = [(m["role"], m.get("tool_name")) for m in model.seen[1][0][2:]]
    assert roles == [("user", None), ("assistant", None), ("tool", "search_products")]
    assert "Include plan in your first tool call" in model.seen[0][0][1]["content"]
    # The model sees its plan where it wrote it, and the plan's summary on the result.
    assert model.seen[1][0][-2]["tool_calls"][0]["function"]["arguments"]["plan"]["parts"] == [{"need": "laptop"}]
    assert json.loads(model.seen[1][0][-1]["content"])["plan"].startswith("Plan saved. Part 1: laptop")
    assert trace["plan"]["parts"] == [{"need": "laptop", "must": []}]
    assert answer["reply"] == "The Lenovo IdeaPad Slim 5 is listed at 2 899 DT."


def test_the_plan_is_a_field_of_each_research_tool_and_not_a_tool_of_its_own():
    from specialist_agent.assistant import TOOLS

    fields = {t["function"]["name"]: t["function"]["parameters"]["properties"] for t in TOOLS}
    assert "plan" not in fields
    assert {name for name, props in fields.items() if "plan" in props} == {
        "search_products", "open_category", "open_product", "read_cart", "add_to_cart", "remove_from_cart"
    }
    assert all("plan" not in t["function"]["parameters"]["required"] for t in TOOLS)


def test_a_plan_sent_as_text_or_a_bare_list_is_still_read():
    from specialist_agent.assistant import Assistant

    plan, calls, shown = Assistant._split_plan([
        {"name": "search_products", "arguments": {"query": "frigo", "plan": json.dumps({"parts": [{"need": "fridge"}]})}},
        {"name": "search_products", "arguments": {"query": "congélateur", "plan": [{"need": "freezer"}]}},
    ])
    assert plan == {"parts": [{"need": "fridge"}]}
    assert [c["arguments"] for c in calls] == [{"query": "frigo"}, {"query": "congélateur"}]
    assert shown[0]["arguments"]["plan"] == plan and "plan" not in shown[1]["arguments"]


def test_a_skipped_plan_is_asked_for_once_with_the_next_tools():
    url = f"{BASE_URL}/recherche?s=pc+portable"

    class NoPlan(Script):
        def chat(self, messages, tools):
            self.seen.append((messages, [t["function"]["name"] for t in tools or ()]))
            step = self.steps.pop(0)
            return {"content": "", "tool_calls": [{"name": n, "arguments": a} for n, a in step]}

    model = NoPlan(
        [call("search_products", query="pc portable")],
        [call("answer", message="The Lenovo IdeaPad Slim 5 is listed at 2 899 DT.")],
    )
    with open_bridge(":memory:", agent=model) as bridge:
        answer = drive(bridge, start(bridge, "a laptop"), {url: listing_page([c for c, _ in LAPTOPS], slider=False)}, [])
        events = [e["name"] for e in bridge.conversation.trace(answer["turn_id"])["timeline"]]
    assert "fill the plan field" in model.seen[1][0][-1]["content"]
    assert "plan_skipped" in events and answer["reply"].startswith("The Lenovo")


# ---- Live-check fixes (build 193415c727 scorecard) ------------------------------


def test_live_1_1_a_budget_search_reads_past_pages_that_are_all_over_budget():
    """Sorted most expensive first, page 1 held only gaming laptops over 3 000 DT."""
    url = f"{BASE_URL}/recherche?s=pc+portable&order=product.price.desc"
    page2 = f"{BASE_URL}/recherche?s=pc+portable&order=product.price.desc&page=2"
    pages = {url: paged([GAMING[0][0], GAMING[1][0]], page2), page2: paged([c for c, _ in LAPTOPS])}
    model = Script(
        [call("search_products", query="pc portable", max_price_tnd=3000, sort="price_high_to_low")],
        [call("answer", message="Je vous conseille le Lenovo IdeaPad Slim 5 à 2 899 DT.", picks=[{"part": 1, "product_ids": ["901"]}])],
    )
    reads = []
    with open_bridge(":memory:", agent=model) as bridge:
        answer = drive(bridge, start(bridge, "je cherche un pc portable à moins de trois mille dinars"), pages, reads)
    assert reads == [url, page2]
    result = tool_results(model.seen[1][0])[-1]
    assert [r["id"] for r in result["results"]] == ["901", "902", "903"]
    assert result["outside_price_range"] == 2 and result["pages_read"] == 2
    assert answer["answer"]["cards"][0]["url"] == LAPTOPS[0][1]


def test_live_1_3_a_refresh_rate_is_a_minimum():
    assert term_met("144 Hz", "Écran Gamer MSI MAG 275F 27 Full HD 180Hz")
    assert term_met("144Hz", "27 pouces, IPS, 165 Hz")
    assert not term_met("144 Hz", "Écran ASUS ProArt PA278QV 27 75Hz")
    # Other quantities match as written, unless the term says it is a minimum.
    # Every spec number is a minimum unless the shopper said exactly; a number
    # many times larger in the same unit is another spec (storage, not RAM).
    assert term_met("32 Go", "64 Go DDR5") and not term_met("exactly 32 Go", "64 Go DDR5")
    assert not term_met("32 Go", "16Go 512Go SSD")
    assert not term_met("GE78", "MSI Raider GE7")


def test_live_1_3_cards_are_only_the_products_the_reply_names():
    """Six cards came back for four named products; two laptops were never mentioned."""
    url = f"{BASE_URL}/recherche?s=pc+portable+gamer"
    model = Script(
        [call("search_products", query="pc portable gamer")],
        [call(
            "answer",
            message="No laptop has 32 GB and an RTX 3050. The closest is the Lenovo LOQ at 3 199 DT; the MSI Katana 15 has 32 GB but an RTX 4070. Both have 512 Go SSD and Full HD screens.",
            picks=[{"part": 1, "product_ids": ["804", "803", "802", "801"]}],
        )],
    )
    with open_bridge(":memory:", agent=model) as bridge:
        answer = drive(bridge, start(bridge, "gaming laptop with 32 GB and an RTX 3050"), {url: paged([c for c, _ in GAMING])}, [])
    assert [c["url"] for c in answer["answer"]["cards"]] == [GAMING[3][1], GAMING[0][1]]


def test_live_1_5_alternatives_never_go_in_the_query():
    """The run searched "chargeur smartphone USB-C 18W|20W|30W" and found nothing."""
    charger = card(661, "Chargeur Secteur USB Type-C 20W Blanc", "29,000 DT", "Sortie USB-C, 20 W")
    url = f"{BASE_URL}/recherche?s=chargeur+smartphone+USB-C"
    model = Script(
        [call("search_products", query="chargeur smartphone USB-C 18W|20W|30W")],
        [call("answer", message="The Chargeur Secteur USB Type-C 20W Blanc is listed at 29 DT.")],
    )
    reads = []
    with open_bridge(":memory:", agent=model) as bridge:
        drive(bridge, start(bridge, "a fast phone charger"), {url: paged([charger[0]])}, reads)
    assert reads == [url]
    assert tool_results(model.seen[1][0])[-1]["require"] == ["18W|20W|30W"]


def test_live_speed_the_system_prompt_never_changes_and_the_context_names_the_language():
    url = f"{BASE_URL}/recherche?s=pc+portable"
    model = Script(
        [call("search_products", query="pc portable", plan={"language": "en", "parts": [{"need": "laptop"}]})],
        [call("open_product", product="901")],
        [call("answer", message="The Lenovo IdeaPad Slim 5 is listed at 2 899 DT.")],
    )
    pages = {
        url: listing_page([c for c, _ in LAPTOPS], slider=False),
        LAPTOPS[0][1]: detail(LAPTOPS[0][1], "PC Portable Lenovo IdeaPad Slim 5", "Processeur", "i7", "2 899,000 DT"),
    }
    with open_bridge(":memory:", agent=model) as bridge:
        drive(bridge, start(bridge, "find me a laptop for the office"), pages, [])
    from specialist_agent.assistant import SYSTEM

    # The system prompt and tools are identical on every call, so Ollama's cache
    # holds across messages; the per-message context is the second message.
    assert {messages[0]["content"] for messages, _ in model.seen} == {SYSTEM}
    assert len({tuple(tools) for _, tools in model.seen}) == 1
    contexts = {messages[1]["content"] for messages, _ in model.seen}
    assert len(contexts) == 1 and "write your answer in English" in contexts.pop()
    # The plan rode with the search: three model calls in all, none for the plan alone.
    assert len(model.seen) == 3


def test_a_product_is_named_only_by_words_no_other_title_has():
    from specialist_agent.assistant import Assistant

    titles = {
        "817": "PC Portable Gamer Dell G15 i5 13è Gén 16Go RTX 3050",
        "818": "PC Portable Gamer MSI Thin GF63 i5 12è Gén 16Go RTX 3050",
        "811": "PC Portable Gamer MSI Raider GE78 i9 14è Gén 32Go RTX 4080",
        "661": "Chargeur Secteur USB Type-C 20W Blanc",
        "663": "Chargeur Apple Lightning 20W pour iPhone",
    }
    state = {"products": {key: {"title": title} for key, title in titles.items()}}
    named = Assistant._mentioned_ids
    assert named(state, "The Dell G15 at 3 199 DT beats the MSI Raider GE78.", 9) == ["817", "811"]
    # Shared words alone ("MSI", "i5", "RTX 3050") name nothing; neither does one unique word.
    assert named(state, "An MSI with an i5 and an RTX 3050 is fine.", 9) == []
    assert named(state, "USB-C, Micro-USB or Lightning: check the port.", 9) == []
    assert named(state, "Take the Apple Lightning model for an iPhone.", 9) == ["663"]


def test_a_budget_search_keeps_reading_until_in_budget_products_show_up():
    url = f"{BASE_URL}/recherche?s=pc+portable&order=product.price.desc"
    page2 = f"{BASE_URL}/recherche?s=pc+portable&order=product.price.desc&page=2"
    page3 = f"{BASE_URL}/recherche?s=pc+portable&order=product.price.desc&page=3"
    pages = {
        url: paged([GAMING[0][0]], page2),
        page2: paged([GAMING[1][0]], page3),
        page3: paged([LAPTOPS[0][0]]),
    }
    model = Script(
        [call("search_products", query="pc portable", max_price_tnd=3000, sort="price_high_to_low")],
        [call("answer", message="The Lenovo IdeaPad Slim 5 is listed at 2 899 DT.")],
    )
    reads = []
    with open_bridge(":memory:", agent=model) as bridge:
        drive(bridge, start(bridge, "a laptop under 3000 DT"), pages, reads)
    assert reads == [url, page2, page3]
    assert [r["id"] for r in tool_results(model.seen[1][0])[-1]["results"]] == ["901"]


def test_the_model_changes_the_cart_only_when_asked_and_never_checks_out():
    from specialist_agent.assistant import SYSTEM

    assert "Use them only when the shopper asks you to change the cart, never on your own and never as an offer" in SYSTEM
    assert "You cannot check out or pay" in SYSTEM


def _add_flow(changes, cart_page):
    """Turn 1 finds and recommends a laptop; turn 2 asks to add it to the cart."""
    url = f"{BASE_URL}/recherche?s=pc+portable"
    model = Script(
        [call("search_products", query="pc portable")],
        [call("answer", message="The Lenovo IdeaPad Slim 5 is listed at 2 899 DT.", picks=[{"part": 1, "product_ids": ["901"]}])],
        lambda messages: [call("add_to_cart", products=["901"])] if "901: PC Portable Lenovo" in messages[1]["content"] else "?",
        lambda messages: [call("answer", message=json.dumps(tool_results(messages)[-1]))],
    )
    with open_bridge(":memory:", agent=model) as bridge:
        first = drive(bridge, start(bridge, "find me a laptop"), {url: listing_page([c for c, _ in LAPTOPS], slider=False)}, [])
        turn = bridge.dispatch("POST", "/v1/turn", {"message": "add the one you suggested to my cart", "prior_turn_id": first["turn_id"]})[1]
        asked = turn
        turn = resume(bridge, turn, "cart_change", html=cart_page, changes=changes)
        events = [e["name"] for e in bridge.conversation.trace(turn["turn_id"])["timeline"]]
    return asked, turn, events


def test_add_the_suggested_product_to_the_cart_and_confirm_the_new_total():
    page = cart_html("PC Portable Lenovo IdeaPad Slim 5", LAPTOPS[0][1], "2 899,000 DT")
    asked, turn, events = _add_flow([{"id": "901", "ok": True}], page)
    # The browser is asked for exactly the product page and quantity, nothing else.
    assert asked["pending"] == "cart_change"
    assert asked["cart_change"] == {"items": [{"action": "add", "id": "901", "url": LAPTOPS[0][1], "quantity": 1}]}
    result = json.loads(turn["reply"])
    assert result["changes"] == [{"id": "901", "title": "PC Portable Lenovo IdeaPad Slim 5 i7 13è Gén 16Go 512Go SSD", "added": True}]
    assert result["cart_now"]["items"][0]["name"] == "PC Portable Lenovo IdeaPad Slim 5"
    assert "cart_changed" in events


def test_a_product_that_cannot_be_added_is_reported_plainly():
    page = cart_html("Smartphone Lesia Young 1", PHONE, "176,500 DT")
    _, turn, _ = _add_flow([{"id": "901", "ok": False, "error": "out of stock"}], page)
    result = json.loads(turn["reply"])
    assert result["changes"][0]["added"] is False and result["changes"][0]["problem"] == "out of stock"


def test_a_cart_change_for_an_unknown_product_is_refused_without_touching_the_cart():
    model = Script(
        [call("add_to_cart", products=["123456"])],
        lambda messages: [call("answer", message=tool_results(messages)[-1]["error"])],
    )
    with open_bridge(":memory:", agent=model) as bridge:
        turn = start(bridge, "add product 123456 to my cart")
    assert turn["reply"].startswith("Unknown product ids: 123456")


def test_a_finished_answer_written_as_text_is_not_sent_back():
    """The live check lost 30 s when a full reply came as text and was asked again."""
    url = f"{BASE_URL}/recherche?s=pc+portable"
    model = Script(
        [call("search_products", query="pc portable")],
        "The Lenovo IdeaPad Slim 5 is listed at 2 899 DT and is the best pick for you.",
    )
    with open_bridge(":memory:", agent=model) as bridge:
        answer = drive(bridge, start(bridge, "find me a laptop"), {url: listing_page([c for c, _ in LAPTOPS], slider=False)}, [])
    assert answer["reply"].startswith("The Lenovo IdeaPad Slim 5") and len(model.seen) == 2


def test_a_product_the_reply_rules_out_gets_no_card():
    url = f"{BASE_URL}/recherche?s=chargeur"
    chargers = [
        card(661, "Chargeur Secteur USB Type-C 20W Blanc", "29,000 DT", "USB-C"),
        card(663, "Chargeur Apple Lightning 20W pour iPhone", "89,000 DT", "Lightning"),
    ]
    model = Script(
        [call("search_products", query="chargeur")],
        [call(
            "answer",
            message="The Chargeur Secteur USB Type-C 20W Blanc at 29 DT fits a USB-C phone.\nThe Chargeur Apple Lightning 20W pour iPhone (89 DT) is for iPhones only, not compatible with your phone.",
            picks=[{"part": 1, "product_ids": ["661", "663"]}],
        )],
    )
    with open_bridge(":memory:", agent=model) as bridge:
        answer = drive(bridge, start(bridge, "find me a charger"), {url: paged([c for c, _ in chargers])}, [])
    assert [c["url"] for c in answer["answer"]["cards"]] == [chargers[0][1]]


def test_short_english_and_french_messages_are_recognised():
    assert language_of("ok now i want a refrigirator under 10000DT") == "en"
    assert language_of("je veux un frigo pas cher") == "fr"


def test_near_misses_rank_by_fewest_misses_then_closest_price():
    """Nothing has an RTX 3050 and 32 Go: the 2 799 DT RTX 3050 with 16 Go comes
    before the 5 999 DT RTX 4070 with 32 Go, unless the budget is near 6 000 DT."""
    url = f"{BASE_URL}/recherche?s=pc+portable+gamer"
    page = paged([GAMING[0][0], GAMING[1][0], GAMING[2][0]])

    def closest(**budget):
        model = Script(
            [call("search_products", query="pc portable gamer", require=["RTX 3050", "32 Go"], **budget)],
            [call("answer", message="No laptop has both.")],
        )
        with open_bridge(":memory:", agent=model) as bridge:
            drive(bridge, start(bridge, "gaming laptop rtx 3050 32 gb"), {
                url: page,
                f"{BASE_URL}/recherche?s=pc+portable+gamer&order=product.price.desc": page,
            }, [])
        result = tool_results(model.seen[1][0])[-1]
        assert all("_price" not in row for row in result["closest"])
        return [row["id"] for row in result["closest"]]

    # One miss each: the 16 Go RTX 3050 is short by half on a number; the RTX 4070
    # misses a word outright. Two misses come last, whatever the budget.
    assert closest() == ["803", "801", "802"]
    assert closest(max_price_tnd=6000) == ["803", "801", "802"]


def test_near_miss_ties_go_to_the_smaller_shortfall_then_the_nearer_price():
    from specialist_agent.assistant import Assistant

    def row(ident, ram, price):
        return {"id": ident, "title": f"PC Gamer {ram}Go RTX 3050", "_price": price * 1000, "misses": ["32 Go"]}

    rows = [row("8gb", 8, 2499), row("16gb-dear", 16, 3199), row("16gb", 16, 2799)]
    rank = Assistant._rank_near
    assert [r["id"] for r in rank(Assistant, rows, {})] == ["16gb", "16gb-dear", "8gb"]
    assert [r["id"] for r in rank(Assistant, rows, {"max_price_tnd": 3200})] == ["16gb-dear", "16gb", "8gb"]


def test_guessed_specs_go_back_once_and_cart_offers_are_removed():
    url = f"{BASE_URL}/recherche?s=chargeur"
    charger = card(662, "Chargeur Micro USB 10W", "15,000 DT", "Micro USB")
    model = Script(
        [call("search_products", query="chargeur")],
        [call("answer", message="Your phone likely uses Micro USB, so take the Chargeur Micro USB 10W at 15 DT.")],
        lambda messages: [call(
            "answer",
            message="The phone page does not list its port. The Chargeur Micro USB 10W at 15 DT fits a Micro USB phone. Would you like me to add it to your cart?",
        )] if "outside the pages you read" in messages[-1]["content"] else "?",
    )
    with open_bridge(":memory:", agent=model) as bridge:
        answer = drive(bridge, start(bridge, "find me a charger for my phone"), {url: paged([charger[0]])}, [])
    assert answer["reply"] == "The phone page does not list its port. The Chargeur Micro USB 10W at 15 DT fits a Micro USB phone."


def test_a_part_is_answered_only_by_words_no_other_part_shares():
    from specialist_agent.assistant import Assistant

    state = {"plan": {"parts": [{"need": "gaming laptop"}, {"need": "144Hz monitor for gaming laptop"}]}}
    reply = "The closest gaming laptop is the Dell G15 at 3 199 DT."
    assert Assistant._missing_parts(state, reply, []) == ["part 2 (144Hz monitor for gaming laptop)"]
    assert Assistant._missing_parts(state, reply + " For the monitor, the MSI MAG 275F.", []) == []


def test_an_accessory_reply_that_names_only_the_phone_shows_no_card():
    """The live check showed the phone's own card when the reply asked about its port."""
    model = Script(
        [call("read_cart")],
        [call("open_product", product="77001")],
        [call("answer", message="The Smartphone Lesia Young 1 page does not list its charging port. Which port does it have?")],
    )
    pages = {
        "cart": cart_html("Smartphone Lesia Young 1 | 2Go / 16Go | Violet", PHONE, "176,500 DT"),
        PHONE: detail(PHONE, "Smartphone Lesia Young 1", "Batterie", "3000 mAh", "176,500 DT"),
    }
    with open_bridge(":memory:", agent=model) as bridge:
        answer = drive(bridge, start(bridge, "find me a compatible charger for the phone in my cart"), pages, [])
    assert answer["answer"]["cards"] == []


# ---- Panel support: turn status, stop, steps and photos -----------------------


def test_a_running_turn_reports_its_state_and_stop_closes_it():
    model = Script([call("search_products", query="pc portable")])
    with open_bridge(":memory:", agent=model) as bridge:
        turn = start(bridge, "a laptop")
        assert turn["pending"] == "case" and any(e["name"] == "tool" for e in turn["events"])
        status, running = bridge.dispatch("GET", f"/v1/turns/{turn['turn_id']}", {})
        assert status == 200 and running["pending"] == "case"
        status, stopped = bridge.dispatch("POST", f"/v1/turns/{turn['turn_id']}/cancel", {})
        assert stopped["pending"] is None and stopped["reply"] == "Stopped."
        assert stopped["answer"]["source"] == "stopped"
        assert bridge.coordinator.get(turn["case"]["case_id"]).status == "cancelled"
        # Stopping again, or asking later, returns the same closed turn.
        assert bridge.dispatch("POST", f"/v1/turns/{turn['turn_id']}/cancel", {})[1]["reply"] == "Stopped."
        assert bridge.dispatch("GET", f"/v1/turns/{turn['turn_id']}", {})[1]["pending"] is None


def test_an_unknown_turn_is_not_found():
    import pytest

    model = Script()
    with open_bridge(":memory:", agent=model) as bridge:
        with pytest.raises(KeyError):
            bridge.dispatch("GET", "/v1/turns/" + "c" * 32, {})


def test_cards_carry_the_store_photo_and_listed_price():
    photo = f"{BASE_URL}/12345-home_default/lenovo-ideapad.jpg"
    laptop = card(901, "PC Portable Lenovo IdeaPad Slim 5 i7", "2 899,000 DT")[0].replace(
        'data-id-product="901"', f'data-id-product="901" data-specialist-image="{photo}"'
    )
    foreign = card(902, "PC Portable HP 250 G9", "1 699,000 DT")[0].replace(
        'data-id-product="902"', 'data-id-product="902" data-specialist-image="https://evil.example/x.jpg"'
    )
    url = f"{BASE_URL}/recherche?s=pc+portable"
    model = Script(
        [call("search_products", query="pc portable")],
        [call("answer", message="The Lenovo IdeaPad Slim 5 at 2 899 DT, or the HP 250 G9 at 1 699 DT.")],
    )
    with open_bridge(":memory:", agent=model) as bridge:
        answer = drive(bridge, start(bridge, "a laptop"), {url: listing_page([laptop, foreign], slider=False)}, [])
    cards = {c["title"]: c for c in answer["answer"]["cards"]}
    lenovo, hp = cards["PC Portable Lenovo IdeaPad Slim 5 i7"], cards["PC Portable HP 250 G9"]
    assert lenovo["image"] == photo and lenovo["price"] == "2 899 DT"
    # Only an image file on the store itself is kept.
    assert hp["image"] is None


# ---- optional tool model ------------------------------------------------------


class _Fixed:
    def __init__(self, name, *results):
        self.model, self.context = name, 16384
        self.results, self.calls = list(results), 0
        self.last_seconds, self.last_usage = 0.5, {"reply_tokens": 3}

    def chat(self, messages, tools):
        self.calls += 1
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


def _reply(*calls, content="", stopped="done"):
    return {"content": content, "tool_calls": [{"name": n, "arguments": a} for n, a in calls], "stopped": stopped}


def test_the_tool_model_picks_tools_and_the_main_model_writes_replies():
    from specialist_agent.agent_model import ModelUnavailable, SplitAgent
    from specialist_agent.assistant import TOOLS

    search = _reply(("search_products", {"query": "pc portable"}))
    answer = _reply(("answer", {"message": "The Lenovo at 2 899 DT."}))
    picker = _Fixed("small", search, answer, _reply(content="Some text"), ModelUnavailable("down"))
    writer = _Fixed("big", answer, answer, search, answer)
    agent = SplitAgent(writer, picker)
    # A research step is the tool model's.
    assert agent.chat([], TOOLS) is search and writer.calls == 0
    assert agent.last_usage["model"] == "small"
    # An answer, plain text or a failure goes to the main model.
    assert agent.chat([], TOOLS) is answer and agent.last_usage["model"] == "big" and agent.last_seconds == 1.0
    assert agent.chat([], TOOLS) is answer
    assert agent.chat([], TOOLS) is search and writer.calls == 3
    # A step that may only answer never asks the tool model.
    assert agent.chat([], [TOOLS[-1]]) is answer and picker.calls == 4


def test_the_tool_model_is_off_unless_named():
    from specialist_agent.agent_model import OllamaAgent, SplitAgent, make_agent

    assert isinstance(make_agent("qwen3.5:9b", ""), OllamaAgent)
    assert isinstance(make_agent("qwen3.5:9b", "qwen3.5:9b"), OllamaAgent)
    split = make_agent("qwen3.5:9b", "qwen3.5:4b")
    assert isinstance(split, SplitAgent) and split.model == "qwen3.5:9b" and split.picker.model == "qwen3.5:4b"


def test_the_first_plan_of_a_message_stands():
    laptops = f"{BASE_URL}/recherche?s=pc+portable+gamer"
    screens = f"{BASE_URL}/recherche?s=%C3%A9cran+gamer"
    pages = {laptops: paged([GAMING[3][0]]), screens: paged([m for m, _ in MONITORS])}
    two = {"language": "en", "parts": [{"need": "gaming laptop"}, {"need": "144 Hz monitor"}]}
    model = Script(
        [call("search_products", query="pc portable gamer", plan=two)],
        [call("search_products", query="écran gamer", plan={"parts": [{"need": "gaming laptop"}]})],
        [call("answer", message="For the monitor, the MSI MAG 275F at 439 DT runs at 180 Hz.", picks=[{"part": 2, "product_ids": ["701"]}])],
        [call("answer", message="For the laptop, the Lenovo LOQ at 3 199 DT. For the monitor, the MSI MAG 275F at 439 DT runs at 180 Hz.",
              picks=[{"part": 1, "product_ids": ["804"]}, {"part": 2, "product_ids": ["701"]}])],
    )
    with open_bridge(":memory:", agent=model) as bridge:
        answer = drive(bridge, start(bridge, "a gaming laptop and a 144Hz monitor"), pages, [])
        trace = bridge.conversation.trace(answer["turn_id"])
    assert [p["need"] for p in trace["plan"]["parts"]] == ["gaming laptop", "144 Hz monitor"]
    assert "part 1 (gaming laptop)" in model.seen[3][0][-1]["content"]
    assert answer["reply"].startswith("For the laptop")


def test_a_tool_call_ollama_cannot_parse_is_asked_for_once_more():
    from specialist_agent.agent_model import ModelUnavailable, OllamaAgent

    agent = OllamaAgent("qwen3.5:9b")
    answers = [OSError("Ollama returned HTTP 500: XML syntax error"), {"message": {"content": "ok"}, "done_reason": "stop"}]

    def post(path, body, timeout):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    agent._post = post
    assert agent.chat([], None)["content"] == "ok"
    answers[:] = [OSError("Ollama returned HTTP 500: a"), OSError("Ollama returned HTTP 500: b")]
    try:
        agent.chat([], None)
        raise AssertionError("expected ModelUnavailable")
    except ModelUnavailable:
        pass


def test_a_search_sent_with_only_its_plan_is_answered_and_the_searches_follow():
    url = f"{BASE_URL}/recherche?s=pc+portable"
    model = Script(
        [call("search_products", plan={"language": "en", "parts": [{"need": "laptop"}]})],
        [call("search_products", query="pc portable", plan={"parts": [{"need": "other"}]})],
        [call("answer", message="The Lenovo IdeaPad Slim 5 is listed at 2 899 DT.")],
    )
    reads = []
    with open_bridge(":memory:", agent=model) as bridge:
        answer = drive(bridge, start(bridge, "a laptop"), {url: listing_page([c for c, _ in LAPTOPS], slider=False)}, reads)
        trace = bridge.conversation.trace(answer["turn_id"])
        events = [e["name"] for e in trace["timeline"]]
    # No refused search: the plan is answered and the model is asked for the searches.
    assert "tool_refused" not in events and "plan_only_step" in events and reads == [url]
    assert "Now call the research tools" in model.seen[1][0][-1]["content"]
    assert [p["need"] for p in trace["plan"]["parts"]] == ["laptop"]
    assert answer["reply"].startswith("The Lenovo")


def test_cart_offers_are_removed_but_reports_of_a_cart_change_stay():
    from specialist_agent.assistant import Assistant, _without_cart_offers

    assert _without_cart_offers("Le MSI est complet. Souhaitez-vous ajouter l'un de ces PC portables au panier ?") == "Le MSI est complet."
    assert _without_cart_offers("Want me to add it to your cart? The total is 10 DT.") == "The total is 10 DT."
    report = "I added the MSI to your cart. I could not add the Dell to your cart: it is out of stock."
    assert _without_cart_offers(report) == report
    assert Assistant._strip_ids("I added the MSI (product id: 818) to your cart.", ["818"]) == "I added the MSI to your cart."


def test_the_trace_records_tool_arguments_times_and_what_each_checkpoint_changed():
    url = f"{BASE_URL}/recherche?s=pc+portable"
    model = Script(
        [call("search_products", query="pc portable", require=["16 Go"], plan={"language": "en", "parts": [{"need": "laptop"}]})],
        [call("answer", message="The Lenovo IdeaPad Slim 5 is listed at 2 899 DT.")],
    )
    with open_bridge(":memory:", agent=model) as bridge:
        answer = drive(bridge, start(bridge, "a laptop"), {url: listing_page([c for c, _ in LAPTOPS], slider=False)}, [])
        trace = bridge.conversation.trace(answer["turn_id"])
    events = {e["name"]: e for e in trace["timeline"]}
    assert events["model_chose"]["detail"]["calls"] == [{"name": "search_products", "arguments": {"query": "pc portable", "require": ["16 Go"]}}]
    assert events["tool"]["detail"]["call"]["arguments"]["query"] == "pc portable"
    assert events["model_planned"]["detail"]["plan"]["parts"] == [{"need": "laptop", "must": []}]
    assert all("at" in e for e in trace["timeline"])
    changes = [note for step in trace["steps"] for note in step["changes"]]
    assert any(note.startswith("plan saved: laptop") for note in changes)
    assert any(note.startswith("3 products seen") for note in changes)
    assert trace["steps"][-1]["event_count"] == len(trace["timeline"])
