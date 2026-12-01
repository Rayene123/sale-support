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
        self.plans = []
        self.critics = []

    def ready(self):
        return True

    def status(self):
        return {"model": self.model, "ok": True, "status": "ready", "last_step_seconds": 0.1}

    def chat(self, messages, tools):
        names = [t["function"]["name"] for t in tools or ()]
        if any(str(m.get("content", "")).startswith("(Critic step") for m in messages):
            # Scripts that do not test the critic have it find nothing wrong.
            self.critics.append(messages)
            step = self.steps[0] if self.steps else None
            if isinstance(step, list) and step and step[0][0] == "verdict":
                self.steps.pop(0)
                return {"content": "", "tool_calls": [{"name": "verdict", "arguments": dict(step[0][1])}]}
            return {"content": "", "tool_calls": [{"name": "verdict", "arguments": {"ok": True}}]}
        if any(str(m.get("content", "")).startswith("(Planner step") for m in messages):
            return self._plan(messages)
        self.seen.append((messages, names))
        step = self.steps.pop(0)
        if isinstance(step, Exception):
            raise step
        if callable(step):
            step = step(messages)
        if isinstance(step, str):
            return {"content": step, "tool_calls": []}
        calls = [{"name": n, "arguments": dict(a)} for n, a in step]
        return {"content": "", "tool_calls": calls}

    def _plan(self, messages):
        """The planner's call: the plan the script's next step carries (a plan
        call, or a plan argument on a research call), else one part for the
        shopper's message. Planner calls are kept apart from `seen`."""
        self.plans.append(messages)
        step = self.steps[0] if self.steps else None
        if isinstance(step, Exception):
            self.steps.pop(0)
            raise step
        plan = None
        if isinstance(step, list):
            for index, (name, args) in enumerate(step):
                if name == "plan":
                    plan = dict(args)
                    step.pop(index)
                    break
                if "plan" in args:
                    args = dict(args)
                    plan = args.pop("plan")
                    step[index] = (name, args)
                    break
            if not step:
                self.steps.pop(0)
        if isinstance(plan, str):
            plan = json.loads(plan)
        if isinstance(plan, list):
            plan = {"parts": plan}
        if plan is None:
            plan = {"parts": [{"need": messages[-2]["content"]}]}
        return {"content": "", "tool_calls": [{"name": "plan", "arguments": plan}]}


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


def test_a_search_for_a_planned_part_requires_that_parts_specs():
    url = f"{BASE_URL}/recherche?s=pc+portable+gamer"
    page2 = f"{BASE_URL}/recherche?s=pc+portable+gamer&page=2"
    pages = {url: paged([GAMING[0][0], GAMING[1][0]], page2), page2: paged([GAMING[2][0]])}
    plan = {"language": "en", "parts": [
        {"need": "gaming laptop", "must": ["RTX 3050", "64 GB RAM"]},
        {"need": "monitor", "must": ["144 Hz"]},
    ]}
    model = Script(
        [call("search_products", query="pc portable gamer", part=1, plan=plan)],
        [call("answer", message="No laptop has both an RTX 3050 and 64 GB.")],
        [call("answer", message="No monitor was searched.")],
        [call("answer", message="No laptop has both an RTX 3050 and 64 GB, and no monitor was searched.")],
    )
    with open_bridge(":memory:", agent=model) as bridge:
        drive(bridge, start(bridge, "laptop rtx 3050 64gb and a monitor"), pages, [])
    result = tool_results(model.seen[1][0])[-1]
    assert result["require"] == ["rtx 3050", "64 go"] and result["require_from"] == "must of plan part 1"
    assert result["matches"] == [] and result["pages_read"] == 2


def test_a_search_without_a_part_keeps_its_own_terms():
    from specialist_agent.assistant import Assistant

    two = {"plan": {"parts": [{"need": "gaming laptop", "must": ["RTX 3050"]}, {"need": "monitor"}]}}
    # Two parts and no part named: nothing is assumed.
    assert Assistant._plan_part(two, {"query": "pc portable gamer"}) is None
    assert Assistant._plan_part(two, {"query": "pc portable gamer", "part": 1}) == 1
    one = {"plan": {"parts": [{"need": "gaming laptop", "must": ["RTX 3050"]}]}}
    assert Assistant._plan_part(one, {"query": "pc portable gamer"}) == 1

def test_a_reply_that_still_means_to_search_is_sent_back():
    url = f"{BASE_URL}/recherche?s=pc+portable"

    def second_try(messages):
        assert "but the answer ends your turn" in messages[-1]["content"]
        return [call("answer", message="The Lenovo IdeaPad Slim 5 is listed at 2 899 DT.")]

    model = Script(
        [call("search_products", query="pc portable")],
        [call("answer", message="The Lenovo IdeaPad Slim 5 is listed at 2 899 DT. I'll search the bags separately now.")],
        second_try,
    )
    with open_bridge(":memory:", agent=model) as bridge:
        answer = drive(bridge, start(bridge, "a laptop"), {url: listing_page([c for c, _ in LAPTOPS], slider=False)}, [])
    assert answer["reply"] == "The Lenovo IdeaPad Slim 5 is listed at 2 899 DT."


def test_a_retried_search_never_requires_a_bare_number_from_a_model_name():
    first = f"{BASE_URL}/recherche?s=chargeur+lesia+young+1"
    plain = f"{BASE_URL}/recherche?s=chargeur+lesia+young"
    shorter = f"{BASE_URL}/recherche?s=chargeur+lesia"
    simplest = f"{BASE_URL}/recherche?s=chargeur"
    chargers = listing_page([card(661, "Chargeur Secteur USB Type-C 20W", "29,000 DT")[0]], slider=False)
    empty = '<main><div id="products"><p>Aucun produit</p></div></main>'
    model = Script(
        [call("search_products", query="chargeur lesia young 1", plan={"parts": [{"need": "charger", "goes_with": "phone"}]})],
        [call("answer", message="The charger is listed at 29 DT.")],
    )
    with open_bridge(":memory:", agent=model) as bridge:
        drive(bridge, start(bridge, "a charger"), {first: empty, plain: empty, shorter: empty, simplest: chargers}, [])
    result = tool_results(model.seen[1][0])[-1]
    assert "require" not in result and [r["id"] for r in result["results"]] == ["661"]


def test_a_model_that_repeats_a_call_may_only_answer_after_the_second_repeat():
    url = f"{BASE_URL}/recherche?s=pc+portable"
    same = [call("search_products", query="pc portable")]
    model = Script(same, same, same, [call("answer", message="The Lenovo IdeaPad Slim 5 is listed at 2 899 DT.")])
    with open_bridge(":memory:", agent=model) as bridge:
        answer = drive(bridge, start(bridge, "a laptop"), {url: listing_page([c for c, _ in LAPTOPS], slider=False)}, [])
    assert model.seen[-1][1] == ["answer"] and "you repeated a call" in model.seen[-1][0][-1]["content"]
    assert answer["reply"] == "The Lenovo IdeaPad Slim 5 is listed at 2 899 DT."


def test_guesses_and_ruled_out_lines_are_recognised_however_phrased():
    from specialist_agent.assistant import _GUESS, _PROMISE, _UNFIT

    assert _GUESS.search("It uses Micro USB (based on its Android system and typical budget specs).")
    assert _GUESS.search("Your phone likely doesn't use Type-C.")
    assert not _GUESS.search("Based on the page you read, it has 16 GB.")
    assert _UNFIT.search("The Lightning one won't work with your phone.")
    assert _PROMISE.search("For a monitor, I need to search separately.")
    assert not _PROMISE.search("Let me know which one you prefer.")


def test_only_checkable_specs_of_a_plan_part_become_requirements():
    from specialist_agent.assistant import checkable_specs

    assert checkable_specs(["RTX 3050", "32 GB RAM", "144Hz", "i7"]) == ["rtx 3050", "32 go", "144 hz", "i 7"]
    # Prices, bounds and words without a number are not listing specs.
    assert checkable_specs(["max 3000 DT", "up to 3000", "No Frost", "compatible with Lesia Young 1", "USB-C"]) == []


def test_each_part_is_searched_from_the_plan_and_one_reply_names_the_optimizers_picks():
    plain = f"{BASE_URL}/recherche?s=pc+portable+gamer"
    screens = f"{BASE_URL}/recherche?s=%C3%A9cran+gamer"
    pages = {plain: paged([GAMING[3][0]]), screens: paged([m for m, _ in MONITORS])}
    plan = {"language": "en", "objectives": [
        {"need": "gaming laptop", "kind": "find", "category": "pc portable gamer", "must": ["RTX 3050", "32 GB RAM"]},
        {"need": "144 Hz monitor", "kind": "find", "category": "écran gamer", "must": ["144 Hz"], "goes_with": "the laptop"},
    ]}

    def second_try(messages):
        assert "part 1 (gaming laptop)" in messages[-1]["content"]
        return [call("answer", message="The Lenovo LOQ (3 199 DT) has an RTX 3050 and 32 GB. For the monitor, the MSI MAG 275F (439 DT) runs at 180 Hz.",
                     picks=[{"part": 1, "product_ids": ["804"]}, {"part": 2, "product_ids": ["701", "702"]}])]

    model = Script(
        [call("plan", **plan)],
        [call("answer", message="For the monitor, the MSI MAG 275F (ID 701) at 439 DT runs at 180 Hz.", picks=[{"part": 2, "product_ids": ["701"]}])],
        second_try,
    )
    prefetched = []
    with open_bridge(":memory:", agent=model) as bridge:
        turn = start(bridge, "find me a gaming laptop with 32 GB and an RTX 3050, and a 144Hz monitor that goes with it")
        reads = []
        while turn.get("pending"):
            case = bridge.coordinator.get(turn["case"]["case_id"])
            prefetched.append(list(case.prefetch_urls))
            while case.pending:
                reads.append(case.pending.url)
                case = observe(bridge.coordinator, case.pending, pages[case.pending.url])
            turn = resume(bridge, turn, "case", case_id=case.case_id)
        trace = bridge.conversation.trace(turn["turn_id"])
        state = bridge.conversation.graph.get_state(bridge.conversation.config(turn["turn_id"])).values
    # Both searches ran in code from the plan, the monitor's loaded ahead: no model step before the reply.
    assert reads == [plain, screens] and screens in prefetched[0]
    note = model.seen[0][0][-1]["content"]
    assert "Part 1: gaming laptop (must: RTX 3050, 32 GB RAM): pick 804: PC Portable Gamer Lenovo LOQ" in note
    assert "Part 2: 144 Hz monitor (must: 144 Hz) (goes with the laptop): pick 701" in note and "702: Écran ASUS ProArt PA278QV 27\" 75Hz, 1099 DT, lacks 144 hz" in note
    # The answer check still sends back a reply that leaves a part out.
    assert len(model.seen) == 2 and turn["reply"].startswith("The Lenovo LOQ (3 199 DT)")
    assert {f["id"] for f in state["findings"]["o1"]["products"]} == {"804"}
    assert {f["id"] for f in state["findings"]["o2"]["products"]} == {"701", "702"}
    # The ProArt was picked but the reply never names it, so it gets no card.
    assert [c["url"] for c in turn["answer"]["cards"]] == [GAMING[3][1], MONITORS[0][1]]
    # Search events name their objective; the trace walks the two searches, and the writer wrote the reply.
    objectives = {e.get("objective") for e in trace["timeline"] if e.get("agent") == "researcher"}
    assert {"o1", "o2"} <= objectives
    assert sum(1 for s in trace["steps"] if s["agent"] == "researcher" and s["nodes"] == ["finish"]) == 2
    assert {e["name"] for e in trace["timeline"] if e.get("agent") == "writer"} >= {"model_answered", "answer_check_failed", "replied"}
    assert trace["plan"]["parts"][1]["goes_with"] == "the laptop" and trace["build"]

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


def test_the_planner_writes_the_plan_in_one_call_before_any_research():
    url = f"{BASE_URL}/recherche?s=pc+portable"
    model = Script(
        [call("plan", language="en", objectives=[{"need": "laptop", "category": "pc portable", "nice": ["light"]}])],
        [call("search_products", query="pc portable")],
        [call("answer", message="The Lenovo IdeaPad Slim 5 is listed at 2 899 DT.")],
    )
    reads = []
    with open_bridge(":memory:", agent=model) as bridge:
        answer = drive(bridge, start(bridge, "a laptop"), {url: listing_page([c for c, _ in LAPTOPS], slider=False)}, reads)
        trace = bridge.conversation.trace(answer["turn_id"])
    from specialist_agent.assistant import SYSTEM, TOOLS

    # One planner call, with the research steps' own prompt and tools, then two research steps.
    assert len(model.plans) == 1 and len(model.seen) == 2 and reads == [url]
    planner = model.plans[0]
    assert planner[0]["content"] == SYSTEM and planner[-1]["content"].startswith("(Planner step")
    assert planner[:-1] == model.seen[0][0][: len(planner) - 1] and model.seen[0][1] == [t["function"]["name"] for t in TOOLS]
    # The research steps see the plan as if they had written it, with its summary.
    roles = [(m["role"], m.get("tool_name")) for m in model.seen[0][0][1:] if not m["content"].startswith("(Context")]
    assert roles == [("user", None), ("assistant", None), ("tool", "plan")]
    assert model.seen[0][0][-1]["content"].startswith("Plan saved. Part 1: laptop (nice: light)")
    assert trace["plan"]["parts"] == [{"id": "o1", "need": "laptop", "must": [], "nice": ["light"], "category": "pc portable"}]
    assert answer["reply"] == "The Lenovo IdeaPad Slim 5 is listed at 2 899 DT."


def test_plan_is_the_planners_own_tool_and_no_research_tool_carries_it():
    from specialist_agent.assistant import TOOLS

    fields = {t["function"]["name"]: t["function"]["parameters"]["properties"] for t in TOOLS}
    assert "plan" in fields and "objectives" in fields["plan"]
    assert not any("plan" in props for name, props in fields.items())


def test_a_plan_sent_as_text_or_a_bare_list_is_still_read():
    from specialist_agent.assistant import Assistant

    plan, calls, shown = Assistant._split_plan([
        {"name": "search_products", "arguments": {"query": "frigo", "plan": json.dumps({"parts": [{"need": "fridge"}]})}},
        {"name": "search_products", "arguments": {"query": "congélateur", "plan": [{"need": "freezer"}]}},
    ])
    assert plan == {"parts": [{"need": "fridge"}]}
    assert [c["arguments"] for c in calls] == [{"query": "frigo"}, {"query": "congélateur"}]
    assert shown[0]["arguments"]["plan"] == plan and "plan" not in shown[1]["arguments"]


def test_a_planner_that_does_not_plan_leaves_the_researcher_the_message():
    url = f"{BASE_URL}/recherche?s=pc+portable"

    class NoPlan(Script):
        def _plan(self, messages):
            self.plans.append(messages)
            return {"content": "I will look for laptops.", "tool_calls": []}

    model = NoPlan(
        [call("search_products", query="pc portable")],
        [call("answer", message="The Lenovo IdeaPad Slim 5 is listed at 2 899 DT.")],
    )
    with open_bridge(":memory:", agent=model) as bridge:
        answer = drive(bridge, start(bridge, "a laptop"), {url: listing_page([c for c, _ in LAPTOPS], slider=False)}, [])
        trace = bridge.conversation.trace(answer["turn_id"])
    events = [e["name"] for e in trace["timeline"]]
    # No plan, no reminder: the research works from the message alone.
    assert "plan_skipped" in events and trace["plan"] is None
    assert [m["role"] for m in model.seen[0][0][1:] if not m["content"].startswith("(Context")] == ["user"]
    assert answer["reply"].startswith("The Lenovo")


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

    state = {"plan": {"parts": [{"need": "gaming laptop"}, {"need": "144Hz monitor for gaming laptop"}]}, "products": {
        "817": {"title": "PC Portable Gamer Dell G15 i5 13è Gén 16Go RTX 3050"},
        "701": {"title": "Écran Gamer MSI MAG 275F 27\" Full HD 180Hz"},
    }}
    reply = "The closest gaming laptop is the Dell G15 at 3 199 DT."
    assert Assistant._missing_parts(state, reply, []) == ["part 2 (144Hz monitor for gaming laptop)"]
    assert Assistant._missing_parts(state, reply + " For the monitor, the MSI MAG 275F.", []) == []
    assert Assistant._missing_parts(state, reply + "\nFor the monitor:\n- MSI MAG 275F at 439 DT", []) == []
    # Naming a part without a product or a "none" does not answer it.
    assert Assistant._missing_parts(state, reply + " For a monitor, I need to search separately.", []) == ["part 2 (144Hz monitor for gaming laptop)"]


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
    from specialist_agent.assistant import ANSWER_TOOL, TOOLS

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
    assert agent.chat([], [ANSWER_TOOL]) is answer and picker.calls == 4


def test_the_tool_model_is_off_unless_named():
    from specialist_agent.agent_model import OllamaAgent, SplitAgent, make_agent

    assert isinstance(make_agent("qwen3.5:9b", ""), OllamaAgent)
    assert isinstance(make_agent("qwen3.5:9b", "qwen3.5:9b"), OllamaAgent)
    split = make_agent("qwen3.5:9b", "qwen3.5:4b")
    assert isinstance(split, SplitAgent) and split.model == "qwen3.5:9b" and split.picker.model == "qwen3.5:4b"


def test_the_first_plan_of_a_message_stands():
    url = f"{BASE_URL}/recherche?s=pc+portable"
    model = Script(
        [call("plan", language="en", objectives=[{"need": "laptop"}])],
        [call("search_products", query="pc portable", plan={"parts": [{"need": "something else"}, {"need": "a mouse"}]})],
        [call("answer", message="The Lenovo IdeaPad Slim 5 is listed at 2 899 DT.")],
    )
    with open_bridge(":memory:", agent=model) as bridge:
        answer = drive(bridge, start(bridge, "a laptop"), {url: listing_page([c for c, _ in LAPTOPS], slider=False)}, [])
        trace = bridge.conversation.trace(answer["turn_id"])
    assert [p["need"] for p in trace["plan"]["parts"]] == ["laptop"]
    assert answer["reply"].startswith("The Lenovo")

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
        [call("plan", language="en", parts=[{"need": "laptop"}])],
        [call("plan", parts=[{"need": "other"}])],
        [call("search_products", query="pc portable")],
        [call("answer", message="The Lenovo IdeaPad Slim 5 is listed at 2 899 DT.")],
    )
    reads = []
    with open_bridge(":memory:", agent=model) as bridge:
        answer = drive(bridge, start(bridge, "a laptop"), {url: listing_page([c for c, _ in LAPTOPS], slider=False)}, reads)
        trace = bridge.conversation.trace(answer["turn_id"])
        events = [e["name"] for e in trace["timeline"]]
    # A research step that plans again is told the planner's plan stands, and asked for the searches.
    assert "tool_refused" not in events and "plan_only_step" in events and reads == [url]
    assert "Your plan is already saved. Now call the research tools" in model.seen[1][0][-1]["content"]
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
    assert events["model_planned"]["detail"]["plan"]["parts"] == [{"id": "o1", "need": "laptop", "must": []}]
    assert events["model_planned"]["agent"] == "planner"
    assert all("at" in e for e in trace["timeline"])
    changes = [note for step in trace["steps"] for note in step["changes"]]
    assert any(note.startswith("plan saved: laptop") for note in changes)
    assert any(note.startswith("3 products seen") for note in changes)
    assert trace["steps"][-1]["event_count"] == len(trace["timeline"])


def test_picks_cover_a_part_only_when_the_reply_names_them():
    from specialist_agent.assistant import Assistant

    state = {"plan": {"parts": [{"need": "gaming laptop"}, {"need": "monitor"}]}, "products": {
        "817": {"title": "PC Portable Gamer Dell G15 i5 13è Gén 16Go RTX 3050"},
        "701": {"title": "Écran Gamer MSI MAG 275F 27\" Full HD 180Hz"},
    }}
    picks = [{"part": 1, "product_ids": ["817"]}, {"part": 2, "product_ids": ["701"]}]
    reply = "No gaming laptop with exactly 32 GB and an RTX 3050 is available."
    assert Assistant._missing_parts(state, reply, picks) == ["part 2 (monitor)"]
    assert Assistant._missing_parts(state, reply + " For the monitor, the MSI MAG 275F at 439 DT.", picks) == []


def test_a_bundle_total_of_read_prices_is_supported_and_product_ids_are_stripped():
    from specialist_agent.assistant import Assistant

    products = {"1701": {"title": "SSD", "price": "389 DT"}, "1802": {"title": "RAM", "listed_price": "449 DT"}, "1702": {"title": "SSD 2", "price": "129 DT"}}
    state = {"amounts": [389_000, 449_000, 129_000, 999_000], "products": products, "turn_seen": ["1701", "1802", "1702"],
             "request": {"message": "an SSD and RAM"}, "memory": []}
    assistant = Assistant(None, None, None)
    # True sums of two or three prices read in this message are supported, within rounding.
    assert assistant._unsupported("Together they cost 838 DT.", state) == []
    assert assistant._unsupported("All three cost 967 DT.", state) == []
    assert assistant._unsupported("Together about 838,500 DT.", state) == []
    # A made-up total, or a sum with a price not read in this message, is not.
    assert assistant._unsupported("Together they cost 900 DT.", state) == ["900 DT"]
    assert assistant._unsupported("Together they cost 1 388 DT.", state) == ["1 388 DT"]
    assert assistant._unsupported("Together they cost 838 DT.", state | {"turn_seen": ["1701"]}) == ["838 DT"]
    text = Assistant._strip_ids("I recommend product 1701 (Samsung 970 EVO Plus) for 389 DT.", ["1701"])
    assert text == "I recommend Samsung 970 EVO Plus for 389 DT."
    # An id opening a bracket before the price is an id, not a price with a decimal comma.
    reply = "Alternatives include the JBL Tune 520BT (1702, 129 DT)."
    assert Assistant._shown_ids(state, reply) == ["1702"]
    assert Assistant._strip_ids(reply, ["1702"]) == "Alternatives include the JBL Tune 520BT (129 DT)."


def test_an_empty_search_opens_the_category_closest_to_its_words():
    class Store(dict):
        def __missing__(self, url):
            # Every search is empty; the store's menu lists two categories.
            if "/recherche" not in url:
                return listing_page([], slider=False)
            menu = "".join(f'<a href="{BASE_URL}{path}">{label}</a>' for path, label in [("/800-chaise-bureau", "Chaise de Bureau"), ("/801-bureau", "Bureau")])
            return f'<main><div id="products"><p>Aucun produit</p></div></main><nav data-specialist-categories>{menu}</nav>'

    model = Script(
        [call("search_products", query="meuble de bureau")],
        [call("answer", message="No desk was found.")],
    )
    reads = []
    with open_bridge(":memory:", agent=model) as bridge:
        drive(bridge, start(bridge, "a desk"), Store(), reads)
    # Both names share "bureau"; the one with no other word wins.
    assert reads[-1] == f"{BASE_URL}/801-bureau"
    # The part's need decides between them too: a chair searched as "siège de bureau".
    model = Script(
        [call("search_products", query="siège de bureau", part=1, plan={"language": "fr", "parts": [{"need": "chaise ergonomique"}]})],
        [call("answer", message="Aucune chaise trouvée.")],
    )
    reads = []
    with open_bridge(":memory:", agent=model) as bridge:
        drive(bridge, start(bridge, "une chaise ergonomique"), Store(), reads)
    assert reads[-1] == f"{BASE_URL}/800-chaise-bureau"


def test_the_plans_part_labels_never_reach_the_shopper():
    from specialist_agent.assistant import _INTERNAL_LABEL, without_labels

    reply = "For Part 1: The XIAOMI CW300 Smart is 279 DT. For Part 2: the MSI Cyborg 15 A13U is 4 859 DT."
    assert without_labels(reply) == "The XIAOMI CW300 Smart is 279 DT. The MSI Cyborg 15 A13U is 4 859 DT."
    assert without_labels("Pour la partie 1 : la caméra est à 279 DT.\nPartie 2, le PC (part 2) est à 4 859 DT.") == (
        "La caméra est à 279 DT.\nLe PC est à 4 859 DT."
    )
    # A label left inside a sentence, or an agent's name, is sent back; product words are not.
    assert _INTERNAL_LABEL.search("the laptop, as in part 2, is cheaper")
    assert _INTERNAL_LABEL.search("The researcher found no keyboard.")
    assert not _INTERNAL_LABEL.search("The Seagate One Touch 2 To and a PlayStation 5 Slim, 2 299 DT.")


def test_a_written_reply_with_part_labels_is_cleaned_in_code_and_one_left_inside_is_sent_back():
    model = Script(
        [call("search_products", query="pc portable")],
        [call("answer", message="For Part 1: The Lenovo IdeaPad Slim 5 is 2 899 DT, the best of part 1 here.")],
        [call("answer", message="For Part 1: The Lenovo IdeaPad Slim 5 is 2 899 DT.")],
    )
    with open_bridge(":memory:", agent=model) as bridge:
        turn = drive(bridge, start(bridge, "a laptop"), {f"{BASE_URL}/recherche?s=pc+portable": listing_page([c for c, _ in LAPTOPS], slider=False)}, [])
    assert turn["reply"] == "The Lenovo IdeaPad Slim 5 is 2 899 DT."
    assert "the shopper never saw the plan" in model.seen[2][0][-1]["content"]


def test_a_name_several_variants_share_names_the_variant_the_reply_describes():
    from specialist_agent.assistant import Assistant

    products = {
        "1": {"title": "Pc Portable Gamer MSI Cyborg 15 A13U / i7-13620H / RTX 3050 4G / 16 Go DDR5 / 512 Go SSD / Noir"},
        "2": {"title": "Pc Portable Gamer MSI Cyborg 15 A13U / i7-13620H / RTX 3050 4G / 32 Go DDR5 / 512 Go SSD / Noir"},
        "3": {"title": "Pc Portable Gamer MSI Cyborg 15 A13U / i5-13420H / RTX 2050 4G / 16 Go DDR5 / 512 Go SSD / Noir"},
        "4": {"title": "Pc Portable Gamer MSI Thin 15 B13UC / i7-13620H / RTX 3050 4G / 32 Go DDR5 / 512 Go SSD / Gris"},
        "5": {"title": "Caméra de surveillance Externe XIAOMI CW300 Smart"},
    }
    state = {"products": products}
    reply = "The MSI Cyborg 15 A13U gaming laptop with RTX 3050 and 32 GB RAM costs 4 859 DT."
    assert Assistant._mentioned_ids(state, reply, limit=12) == ["2"]
    # With nothing else to tell them apart, the team's pick is the one named; without it, none is.
    bare = "The MSI Cyborg 15 A13U costs 4 859 DT."
    assert Assistant._mentioned_ids(state | {"picks": [{"part": 1, "product_ids": ["3", "1"]}]}, bare, limit=12) == ["3"]
    assert Assistant._mentioned_ids(state, bare, limit=12) == []
    # Brand and kind words alone ("MSI gaming laptop") still name nothing.
    assert Assistant._mentioned_ids(state, "An MSI gaming laptop with RTX 3050.", limit=12) == []


def test_each_pick_the_team_settled_on_gets_its_card():
    from specialist_agent.assistant import Assistant

    products = {"901": {"title": "PC Portable Lenovo IdeaPad Slim 5 i7 16Go", "url": f"{BASE_URL}/pc/901-a.html", "listed_price": "2 899 DT"},
                "66002": {"title": "Souris sans fil Logitech M185", "url": f"{BASE_URL}/souris/66002-s.html", "listed_price": "39 DT"}}
    state = {"products": products, "turn_seen": ["901", "66002"], "request": {"message": "a laptop and a mouse"},
             "plan": {"parts": [{"need": "laptop"}, {"need": "mouse"}]}}
    final = {"message": "The Lenovo IdeaPad Slim 5 is 2 899 DT, and a wireless Logitech mouse is 39 DT.", "picks": []}
    assistant = Assistant(None, None, None)
    assert assistant._card_ids(state, final) == ["901"]
    # The writer's state carries each part's pick: a pick the wording missed still gets its card.
    assert assistant._card_ids(state | {"required_cards": [["901"], ["66002"]]}, final) == ["901", "66002"]
