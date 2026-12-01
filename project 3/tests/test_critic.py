"""The Critic: code checks against the optimizer and the pages, one model check, one fix."""

from specialist_agent.critic import evidence, needs_model, pick_problems, unverified_specs
from specialist_agent.local_api import open_bridge
from specialist_agent.optimizer import optimize
from specialist_agent.tunisianet import BASE_URL

from test_assistant import LAPTOPS, Script, call, drive, listing_page
from test_conversation import start

PRODUCTS = {
    "817": {"title": "PC Portable Gamer Dell G15 i5 16Go RTX 3050", "listed_price": "3 199 DT"},
    "818": {"title": "PC Portable Gamer MSI Thin GF63 i5 16Go RTX 3050", "listed_price": "2 799 DT"},
    "813": {"title": "PC Portable Gamer MSI Katana 15 i7 32Go RTX 4070", "listed_price": "5 999 DT"},
}
ROWS = [{"id": k, "title": v["title"], "price": v["listed_price"]} for k, v in PRODUCTS.items()]


def _state(**extra):
    return {"products": PRODUCTS, "turn_seen": list(PRODUCTS), "tools": [{"name": "search_products", "result": {"results": [
        {"id": k, "title": v["title"], "listed_price": v["listed_price"], "summary": "Écran 15.6 pouces 144 Hz"} for k, v in PRODUCTS.items()
    ]}}]} | extra


def _plan(must, budget=None, kind="find"):
    part = {"id": "o1", "need": "gaming laptop", "must": must, "kind": kind}
    if budget:
        part["max_price_tnd"] = budget
    return {"parts": [part]}


def test_a_reply_without_the_closest_match_is_sent_back_with_it():
    plan = _plan(["32 Go", "RTX 3050"])
    result = optimize(plan["parts"], {"o1": ROWS})
    # The Katana keeps 32 GB but swaps the card: it is not among the closest.
    problems = pick_problems(_state(), plan, result, "None has both; the MSI Katana 15 has 32 GB with an RTX 4070.")
    assert len(problems) == 1 and "name the closest, PC Portable Gamer MSI Thin GF63" in problems[0] and "lacks 32 go" in problems[0]
    assert pick_problems(_state(), plan, result, "None has both; the MSI Thin GF63 has an RTX 3050 but 16 GB.") == []


def test_any_full_match_may_be_named_and_other_objectives_are_not_judged():
    plan = _plan(["RTX 3050"])
    result = optimize(plan["parts"], {"o1": ROWS})
    assert pick_problems(_state(), plan, result, "The Dell G15 at 3 199 DT has an RTX 3050.") == []
    assert "no product that meets every requirement" in pick_problems(_state(), plan, result, "The MSI Katana 15 is fast.")[0]
    cart = _plan(["RTX 3050"], kind="cart")
    assert pick_problems(_state(), cart, optimize(cart["parts"], {"o1": ROWS}), "Added to your cart.") == []


def test_picks_over_a_total_budget_are_sent_back_when_a_set_fits():
    plan = {"parts": [{"id": "o1", "need": "laptop", "must": ["RTX 3050"], "kind": "find"},
                      {"id": "o2", "need": "second laptop", "must": ["RTX 4070"], "kind": "find"}], "total_budget_tnd": 9000}
    result = optimize(plan["parts"], {"o1": ROWS, "o2": ROWS}, 9000)
    assert result["feasible"]
    problems = pick_problems(_state(), plan, result, "The Dell G15 and the MSI Katana 15.")
    assert len(problems) == 1 and "over the 9000 DT budget" in problems[0]
    assert pick_problems(_state(), plan, result, "The MSI Thin GF63 and the MSI Katana 15.") == []


def test_a_stated_spec_that_no_page_shows_is_found_in_code():
    state = _state()
    assert unverified_specs(state, "The MSI Thin GF63 has 16 GB and a 144 Hz screen for 2 799 DT.") == []
    found = unverified_specs(state, "The MSI Thin GF63 has 32 GB of RAM.")
    assert len(found) == 1 and found[0].startswith("32 go")
    assert evidence(state)["818"]["summary"] == "Écran 15.6 pouces 144 Hz"


def test_the_model_check_runs_only_when_the_code_checks_flag_something():
    single = {"parts": [{"id": "o1", "need": "laptop"}]}
    assert not needs_model(single, ["818"], [])
    assert needs_model(single, ["818"], ["32 go (…)"])
    assert needs_model(single, ["818"], [], ["laptop: name the best match"])
    # A product for something it must fit is checked; several parts alone are not a reason.
    assert needs_model({"parts": [{"id": "o1", "need": "charger", "goes_with": "the phone"}]}, ["661"], [])
    assert not needs_model({"parts": [{"id": "o1", "need": "a"}, {"id": "o2", "need": "b"}]}, ["818"], [])
    assert not needs_model(single, [], ["32 go (…)"])

URL = f"{BASE_URL}/recherche?s=chargeur"
CHARGER = f'<article data-id-product="661"><h2 class="product-title"><a href="{BASE_URL}/chargeur/661-c.html">Chargeur Micro USB 10W</a></h2><div class="product-price-and-shipping"><span class="price">15,000 DT</span></div></article>'


def test_a_claim_the_model_check_rejects_goes_back_once_and_the_fix_is_accepted():
    from test_assistant import PHONE, cart_html, detail, resume, observe

    def fix(messages):
        assert "Critic check before sending" in messages[-1]["content"] and "port not on the page" in messages[-1]["content"]
        return [call("answer", message="The Lesia Young 1 page does not list its port; the Chargeur Micro USB 10W is 15 DT if it uses Micro USB.")]

    model = Script(
        [call("plan", objectives=[{"need": "charger", "kind": "find", "category": "chargeur", "from_cart": True, "goes_with": "the phone in the cart"}])],
        [call("answer", message="Your Lesia Young 1 charges over Micro USB, so the Chargeur Micro USB 10W at 15 DT fits.")],
        [call("verdict", ok=False, problems=[{"product": "Lesia Young 1", "claim": "charges over Micro USB", "kind": "unsupported", "problem": "port not on the page"}])],
        fix,
    )
    pages = {"cart": cart_html("Smartphone Lesia Young 1", PHONE, "176,500 DT"),
             PHONE: detail(PHONE, "Smartphone Lesia Young 1", "Batterie", "3000 mAh", "176,500 DT"),
             URL: listing_page([CHARGER], slider=False)}
    with open_bridge(":memory:", agent=model) as bridge:
        turn = start(bridge, "a charger for the phone in my cart")
        while turn.get("pending"):
            if turn["pending"] == "cart":
                turn = resume(bridge, turn, "cart", html=pages["cart"])
                continue
            case = bridge.coordinator.get(turn["case"]["case_id"])
            while case.pending:
                case = observe(bridge.coordinator, case.pending, pages[case.pending.url])
            turn = resume(bridge, turn, "case", case_id=case.case_id)
        state = bridge.conversation.graph.get_state(bridge.conversation.config(turn["turn_id"])).values
        trace = bridge.conversation.trace(turn["turn_id"])
    assert turn["reply"].startswith("The Lesia Young 1 page does not list its port")
    # The code saw "micro usb" beside the phone, whose page lacks it: one model check, one fix, then code only.
    assert len(model.critics) == 1 and not model.steps
    assert [v["fixed"] for v in state["verdicts"]] == [True, False] and state["verdicts"][1]["model"] is False
    assert any(e["name"] == "critic_checked" and e["agent"] == "critic" for e in trace["timeline"])
    assert state["bundle"]["parts"]["o1"]["pick"]["id"] == "661"

def test_a_reply_the_critic_finds_fine_is_sent_as_written():
    model = Script(
        [call("plan", objectives=[{"need": "laptop", "kind": "find", "category": "pc portable"}])],
        [call("answer", message="The Asus Vivobook Go is the cheapest at 1 099 DT.")],
    )
    url = f"{BASE_URL}/recherche?s=pc+portable"
    with open_bridge(":memory:", agent=model) as bridge:
        turn = drive(bridge, start(bridge, "a laptop"), {url: listing_page([c for c, _ in LAPTOPS], slider=False)}, [])
        state = bridge.conversation.graph.get_state(bridge.conversation.config(turn["turn_id"])).values
    assert turn["reply"] == "The Asus Vivobook Go is the cheapest at 1 099 DT."
    # A single objective with nothing code cannot check: no model call.
    assert model.critics == [] and state["verdicts"] == [{"problems": [], "model": False, "fixed": False}]


def test_words_said_about_a_product_that_only_other_products_have_are_flagged_for_the_model():
    from specialist_agent.critic import unverified_words

    state = _state(tools=[{"name": "search_products", "result": {"results": [
        {"id": "818", "title": PRODUCTS["818"]["title"], "listed_price": "2 799 DT", "summary": "Écran 144 Hz"},
        {"id": "813", "title": PRODUCTS["813"]["title"], "listed_price": "5 999 DT", "summary": "Clavier rétroéclairé RGB"},
    ]}}])
    assert unverified_words(state, "The MSI Thin GF63 has a backlit RGB keyboard.") == [f"rgb ({PRODUCTS['818']['title']})"]
    # Two products in one sentence, joined by "and": each clause is its own.
    assert unverified_words(state, "The MSI Thin GF63 at 2 799 DT and the MSI Katana 15 with RGB.") == []


def test_a_problem_the_model_itself_calls_correct_is_dropped():
    from specialist_agent.critic import _SELF_CLEARED

    assert _SELF_CLEARED.search("The claim is correct that no product matches.")
    assert not _SELF_CLEARED.search("The page does not list the charging port.")


def test_a_claim_the_model_flags_is_kept_only_when_the_pages_do_not_show_it():
    from specialist_agent.critic import _supported, evidence

    state = _state()
    found = evidence(state)
    reply = "The MSI Thin GF63 at 2 799 DT has a 144 Hz screen and Thunderbolt 4."
    # On the page: price and refresh rate. Not on it: Thunderbolt.
    assert _supported(state, found, reply, {"product": "MSI Thin GF63", "claim": "2 799 DT", "kind": "unsupported"})
    assert _supported(state, found, reply, {"product": "MSI Thin GF63", "claim": "144 Hz", "kind": "unsupported"})
    # Any word beyond prices and specs is left to the model.
    assert not _supported(state, found, reply, {"product": "MSI Thin GF63", "claim": "a 144 Hz screen", "kind": "unsupported"})
    assert not _supported(state, found, reply, {"product": "MSI Thin GF63", "claim": "Thunderbolt 4", "kind": "unsupported"})
    # A claim the draft never makes is not a problem with the draft.
    assert _supported(state, found, reply, {"product": "MSI Thin GF63", "claim": "OLED display", "kind": "unsupported"})


def test_code_confirms_a_flag_only_when_the_pages_show_it_is_wrong():
    from specialist_agent.critic import confirm, evidence
    from specialist_agent.critic_check import CASES, build_state
    from specialist_agent.assistant import Assistant

    assistant = Assistant(None, None, None)

    def check(case, item):
        name, message, objectives, shown, read, cart, draft, _ = next(c for c in CASES if c[0] == case)
        state, plan = build_state(message, objectives, shown, read, cart)
        return confirm(assistant, state, evidence(state), draft, item, {"parts": {}})

    # A port the phone's own page never lists, said next to a charger that has it.
    assert check("port not on the page", {"product": "Lesia Young 1", "claim": "charges over USB Type-C", "kind": "unsupported"})
    # A feeling, or a claim the draft does not make, is only logged.
    assert not check("real: comfortable", {"product": "Chaise de Bureau Ergonomique Mesh Noir", "claim": "comfortable for long work days", "kind": "unsupported"})
    assert not check("real: none exists", {"claim": "no RTX 4090 laptops exist anywhere", "kind": "unsupported"})
    # A cart total the cart showed is read.
    assert not check("real: cart total", {"product": "MSI Thin GF63", "claim": "new total is 2 982,500 DT", "kind": "unsupported"})
    # Fit: a charger made for iPhone for an Android phone is confirmed; a controller for the console it names is not.
    assert check("wrong use: iPhone charger for an Android phone", {"product": "Chargeur Apple Lightning 20W pour iPhone", "claim": "take the Chargeur Apple Lightning", "kind": "unsuitable"})
    assert not check("real: controller fits", {"claim": "compatible with the PlayStation 5", "kind": "unsupported"})
