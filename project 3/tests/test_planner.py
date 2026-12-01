"""The Planner: one model call that writes the objectives and picks the path."""

from specialist_agent.assistant import clean_plan, plan_summary
from specialist_agent.local_api import open_bridge
from specialist_agent.planner import _products, folded_items, plan_request, planner_note

from test_assistant import Script, call
from test_conversation import start


class Stub:
    """A model that answers the planner with a fixed reply."""

    model = "stub"
    last_seconds = 0.2
    last_usage = {"prompt_tokens": 900, "reply_tokens": 40, "prompt_s": 0.1, "reply_s": 0.1}

    def __init__(self, reply):
        self.reply, self.seen = reply, []

    def chat(self, messages, tools):
        self.seen.append((messages, tools))
        return self.reply


def _state(message, **extra):
    return {
        "request": {"message": message},
        "messages": [{"role": "user", "content": message}],
        "events": [],
        "started_at": 0,
        "context": "",
    } | extra


def _assistant(model):
    with open_bridge(":memory:", agent=model) as bridge:
        return bridge.conversation.assistant


def test_objectives_are_cleaned_with_ids_budgets_and_lists():
    plan = clean_plan({
        "language": "fr",
        "objectives": [
            {"need": " pc  portable ", "category": "pc portable", "budget_tnd": "3 000", "must": "Core i7, 16 Go", "nice": ["léger"]},
            {"need": "souris", "max_price_tnd": 50},
            {"category": "no need, dropped"},
            "un sac",
        ],
        "total_budget_tnd": 3100,
        "question": "Which brand?",
    })
    assert [p["id"] for p in plan["parts"]] == ["o1", "o2", "o3"]
    first = plan["parts"][0]
    assert first == {"id": "o1", "need": "pc portable", "category": "pc portable", "max_price_tnd": 3000, "must": ["Core i7", "16 Go"], "nice": ["léger"]}
    assert plan["parts"][1]["max_price_tnd"] == 50 and plan["parts"][2]["need"] == "un sac"
    assert plan["total_budget_tnd"] == 3100
    # A question stands only when there is nothing to search.
    assert "question" not in plan
    assert clean_plan({"objectives": [], "question": "What are you looking for?"})["question"] == "What are you looking for?"
    assert plan_summary(plan).startswith("Part 1: pc portable (must: Core i7, 16 Go) (nice: léger) (budget 3000 DT)")


def test_older_parts_are_still_read():
    plan = clean_plan({"parts": [{"need": "laptop", "must": ["RTX 3050"], "max_price_tnd": 3000}]})
    assert plan["parts"] == [{"id": "o1", "need": "laptop", "must": ["RTX 3050"], "max_price_tnd": 3000}]


def test_the_note_offers_the_store_categories_this_chat_has_seen():
    assert "store categories" not in planner_note({})
    note = planner_note({"categories": {"c1": {"name": "PC Portable", "url": "u"}, "c2": {"name": "Écran", "url": "v"}}})
    assert "c1 (PC Portable); c2 (Écran)" in note


def test_one_objective_takes_the_fast_path_and_several_the_full_path():
    for objectives, path in (([{"need": "fridge"}], "fast"), ([{"need": "laptop"}, {"need": "monitor"}], "full")):
        stub = Stub({"content": "", "tool_calls": [{"name": "plan", "arguments": {"objectives": objectives}}]})
        update = plan_request(_assistant(stub), _state("I want a fridge and more"))
        assert update["path"] == path and len(update["objectives"]) == len(objectives)
        event = update["events"][-1]
        assert event["name"] == "model_planned" and event["agent"] == "planner"
        assert event["detail"]["plan"]["parts"] == update["plan"]["parts"]
        # The planner asks with the research prompt and tools, plus its own note last.
        messages, tools = stub.seen[0]
        assert messages[-1]["content"].startswith("(Planner step") and "plan" in [t["function"]["name"] for t in tools]


def test_the_language_follows_the_message_when_it_is_clear():
    stub = Stub({"content": "", "tool_calls": [{"name": "plan", "arguments": {"language": "en", "objectives": [{"need": "frigo"}]}}]})
    update = plan_request(_assistant(stub), _state("je cherche un frigo pour la cuisine"))
    assert update["plan"]["language"] == "fr" and update["locale"] == "fr"


def test_a_planner_that_calls_another_tool_leaves_no_plan():
    stub = Stub({"content": "", "tool_calls": [{"name": "search_products", "arguments": {"query": "frigo"}}]})
    update = plan_request(_assistant(stub), _state("a fridge"))
    assert update["plan"] is None and update["path"] == "fast"
    assert update["events"][-1]["name"] == "plan_skipped" and update["events"][-1]["agent"] == "planner"


def test_a_planner_question_is_the_reply_and_nothing_is_searched():
    model = Script([call("plan", objectives=[], question="What would you like me to find?")])
    with open_bridge(":memory:", agent=model) as bridge:
        turn = start(bridge, "help me")
        state = bridge.conversation.graph.get_state(bridge.conversation.config(turn["turn_id"])).values
    assert turn["pending"] is None and turn["reply"] == "What would you like me to find?"
    assert model.seen == [] and turn["answer"]["cards"] == []
    assert state["memory"][-2:] == [{"role": "user", "content": "help me"}, {"role": "assistant", "content": "What would you like me to find?"}]


def test_several_objectives_are_all_given_to_the_research():
    model = Script(
        [call("plan", language="en", objectives=[{"need": "laptop", "must": ["16 Go"]}, {"need": "mouse"}], total_budget_tnd=3000)],
        [call("answer", message="No laptop or mouse was searched yet; I need the store first.")],
    )
    with open_bridge(":memory:", agent=model) as bridge:
        turn = start(bridge, "a laptop and a mouse under 3000 DT")
        state = bridge.conversation.graph.get_state(bridge.conversation.config(turn["turn_id"])).values
    assert state["path"] == "full" and [o["need"] for o in state["objectives"]] == ["laptop", "mouse"]
    # Objectives with no category to search from go to one research run with the whole plan.
    note = model.seen[0][0][-1]["content"]
    assert "Part 1: laptop (must: 16 Go); Part 2: mouse; total budget 3000 DT" in note
    assert turn["reply"] == "No laptop or mouse was searched yet; I need the store first."


def test_budgets_the_shopper_never_gave_are_dropped():
    from specialist_agent.planner import ground_budgets, shopper_amounts

    amounts = shopper_amounts(_state("je cherche un pc portable à moins de trois mille dinars"))
    assert 3000 in amounts
    plan = ground_budgets(clean_plan({"objectives": [{"need": "pc", "budget_tnd": 2999}], "total_budget_tnd": 5000}), amounts)
    # 2 999 for "under three thousand" is read as 3 000; an invented total is dropped.
    assert plan["parts"][0]["max_price_tnd"] == 3000 and "total_budget_tnd" not in plan
    shares = ground_budgets(clean_plan({"objectives": [{"need": "a", "budget_tnd": 2500}, {"need": "b", "budget_tnd": 2500}], "total_budget_tnd": 5000}), {5000.0})
    assert [p["max_price_tnd"] for p in shares["parts"]] == [2500, 2500] and shares["total_budget_tnd"] == 5000
    # A split that leaves part of the total unused is the model's guess: only the total stays.
    guessed = ground_budgets(clean_plan({"objectives": [{"need": "a", "budget_tnd": 1300}, {"need": "b", "budget_tnd": 900}], "total_budget_tnd": 2600}), {2600.0})
    assert [p.get("max_price_tnd") for p in guessed["parts"]] == [None, None] and guessed["total_budget_tnd"] == 2600
    loose = ground_budgets(clean_plan({"objectives": [{"need": "a", "budget_tnd": 150}, {"need": "b"}]}), {600.0})
    assert "max_price_tnd" not in loose["parts"][0]


def test_objectives_sent_as_json_text_are_read_even_with_a_stray_bracket():
    plan = clean_plan({"objectives": '[{"need": "écran 27 pouces", "must": ["27 pouces", "165 Hz"]}]}'})
    assert plan["parts"] == [{"id": "o1", "need": "écran 27 pouces", "must": ["27 pouces", "165 Hz"]}]


def test_research_calls_at_the_planner_step_run_first_after_the_plan():
    from test_assistant import cart_html, PHONE, drive

    class CartFirst(Script):
        def _plan(self, messages):
            self.plans.append(messages)
            if len(self.plans) == 1:
                return {"content": "", "tool_calls": [{"name": "read_cart", "arguments": {}}]}
            assert "Your read_cart call will run right after it" in messages[-1]["content"]
            return {"content": "", "tool_calls": [{"name": "plan", "arguments": {"objectives": [{"need": "show the cart"}]}}]}

    model = CartFirst([call("answer", message="Your cart holds the Lesia Young 1 at 176,500 DT.")])
    pages = {"cart": cart_html("Smartphone Lesia Young 1", PHONE, "176,500 DT")}
    with open_bridge(":memory:", agent=model) as bridge:
        answer = drive(bridge, start(bridge, "what's in my cart?"), pages, [])
        events = bridge.conversation.trace(answer["turn_id"])["timeline"]
    # Two planner calls, then the cart read the model chose, then one research step: the answer.
    assert len(model.plans) == 2 and len(model.seen) == 1
    chose = next(e for e in events if e["name"] == "model_chose")
    assert chose["reason"] == "read_cart (chosen at the planner step)" and chose["agent"] == "researcher"
    assert answer["reply"].startswith("Your cart holds the Lesia Young 1")


def test_research_calls_sent_with_the_plan_are_the_first_research_step():
    from test_assistant import LAPTOPS, drive, listing_page
    from specialist_agent.tunisianet import BASE_URL

    url = f"{BASE_URL}/recherche?s=pc+portable"

    class PlanAndSearch(Script):
        def _plan(self, messages):
            self.plans.append(messages)
            return {"content": "", "tool_calls": [
                {"name": "plan", "arguments": {"objectives": [{"need": "laptop"}]}},
                {"name": "search_products", "arguments": {"query": "pc portable", "part": 1}},
            ]}

    model = PlanAndSearch([call("answer", message="The Lenovo IdeaPad Slim 5 is listed at 2 899 DT.")])
    reads = []
    with open_bridge(":memory:", agent=model) as bridge:
        answer = drive(bridge, start(bridge, "a laptop"), {url: listing_page([c for c, _ in LAPTOPS], slider=False)}, reads)
    # One planner call and one research call: the search needed no model step of its own.
    assert len(model.plans) == 1 and len(model.seen) == 1 and reads == [url]
    assert answer["reply"] == "The Lenovo IdeaPad Slim 5 is listed at 2 899 DT."


def test_shares_that_add_up_to_the_shoppers_budget_make_the_total():
    from specialist_agent.planner import ground_budgets

    plan = ground_budgets(clean_plan({"objectives": [{"need": "a", "budget_tnd": 2500}, {"need": "b", "budget_tnd": 2500}]}), {5000.0})
    assert plan["total_budget_tnd"] == 5000 and [p["max_price_tnd"] for p in plan["parts"]] == [2500, 2500]


def test_find_objectives_open_with_a_search_built_from_the_plan():
    from specialist_agent.planner import opening_calls

    plan = clean_plan({"objectives": [
        {"need": "laptop", "kind": "find", "category": "pc portable|ordinateur", "budget_tnd": 3000},
        {"need": "monitor", "kind": "find", "category": "c2"},
        {"need": "show the cart", "kind": "cart", "category": "panier"},
        {"need": "mouse", "kind": "find"},
    ]})
    calls = opening_calls(plan, {"categories": {"c2": {"name": "Écran", "url": "u"}}})
    assert calls == [
        {"name": "search_products", "arguments": {"part": 1, "query": "pc portable", "max_price_tnd": 3000, "sort": "price_high_to_low"}},
        {"name": "open_category", "arguments": {"part": 2, "category": "c2"}},
    ]


def test_a_planned_search_runs_before_the_first_research_model_call():
    from test_assistant import LAPTOPS, drive, listing_page
    from specialist_agent.tunisianet import BASE_URL

    url = f"{BASE_URL}/recherche?s=pc+portable"
    model = Script(
        [call("plan", objectives=[{"need": "laptop", "kind": "find", "category": "pc portable"}])],
        [call("answer", message="The Lenovo IdeaPad Slim 5 is listed at 2 899 DT.")],
    )
    reads = []
    with open_bridge(":memory:", agent=model) as bridge:
        answer = drive(bridge, start(bridge, "a laptop"), {url: listing_page([c for c, _ in LAPTOPS], slider=False)}, reads)
        events = bridge.conversation.trace(answer["turn_id"])["timeline"]
    assert reads == [url] and len(model.seen) == 1
    assert any(e["reason"] == "search_products (searched from the plan)" for e in events)
    # The reply's model call sees what the search found, ranked by the optimizer, before it writes.
    note = model.seen[0][0][-1]["content"]
    assert "What the store showed for each part" in note and "Part 1: laptop: pick 903: PC Portable Asus Vivobook Go" in note


def test_a_plan_with_nothing_to_search_is_asked_for_a_question():
    class Empty(Script):
        def _plan(self, messages):
            self.plans.append(messages)
            if len(self.plans) == 1:
                return {"content": "", "tool_calls": [{"name": "plan", "arguments": {"objectives": []}}]}
            assert "no objective and no question" in messages[-1]["content"]
            return {"content": "", "tool_calls": [{"name": "plan", "arguments": {"objectives": [], "question": "What are you shopping for?"}}]}

    model = Empty()
    with open_bridge(":memory:", agent=model) as bridge:
        turn = start(bridge, "help me")
    assert len(model.plans) == 2 and model.seen == []
    assert turn["reply"] == "What are you shopping for?" and turn["answer"]["cards"] == []


def test_a_product_that_depends_on_the_cart_keeps_both_the_cart_read_and_its_search():
    from specialist_agent.planner import opening_calls

    plan = clean_plan({"objectives": [{"need": "charger for my phone", "kind": "find", "category": "chargeur", "from_cart": True}]})
    assert opening_calls(plan, {}) == [
        {"name": "read_cart", "arguments": {}},
        {"name": "search_products", "arguments": {"part": 1, "query": "chargeur"}},
    ]


def test_a_cart_read_chosen_at_the_planner_step_comes_before_the_planned_search():
    from test_assistant import PHONE, cart_html, detail, drive, listing_page
    from specialist_agent.tunisianet import BASE_URL

    class CartThenPlan(Script):
        def _plan(self, messages):
            self.plans.append(messages)
            if len(self.plans) == 1:
                return {"content": "", "tool_calls": [{"name": "read_cart", "arguments": {}}]}
            return {"content": "", "tool_calls": [{"name": "plan", "arguments": {"objectives": [
                {"need": "charger for the phone", "kind": "find", "category": "chargeur", "from_cart": True, "goes_with": "the phone in the cart"}]}}]}

    search = f"{BASE_URL}/recherche?s=chargeur"
    charger = f"{BASE_URL}/chargeur/66001-chargeur-usb-c.html"
    listing = listing_page([f'<article data-id-product="66001"><h2 class="product-title"><a href="{charger}">Chargeur USB Type-C 20W</a></h2>'
                            '<div class="product-price-and-shipping"><span class="price">29,000 DT</span></div></article>'], slider=False)
    pages = {
        "cart": cart_html("Smartphone Lesia Young 1", PHONE, "176,500 DT"),
        PHONE: detail(PHONE, "Smartphone Lesia Young 1", "Batterie", "3000 mAh", "176,500 DT"),
        search: listing,
    }
    model = CartThenPlan([call("answer", message="The Lesia Young 1 page does not list its charging port; the Chargeur USB Type-C 20W is 29 DT.")])
    reads = []
    with open_bridge(":memory:", agent=model) as bridge:
        answer = drive(bridge, start(bridge, "a charger for the phone in my cart"), pages, reads)
        state = bridge.conversation.graph.get_state(bridge.conversation.config(answer["turn_id"])).values
    # The plan keeps the product; the cart is read, then the phone page, then the search.
    assert [o["need"] for o in state["objectives"]] == ["charger for the phone"]
    assert reads == [PHONE, search] and len(model.seen) == 1


def test_measured_specs_written_only_in_need_become_must_haves():
    from specialist_agent.planner import lift_specs

    plan = lift_specs(clean_plan({"objectives": [
        {"need": "144 Hz monitor"},
        {"need": "2 TB storage for the PS5", "must": ["2 To"]},
        {"need": "gift under 200 DT"},
    ]}))
    assert plan["parts"][0]["must"] == ["144 hz"]
    assert plan["parts"][1]["must"] == ["2 To"]
    assert plan["parts"][2]["must"] == []


def test_an_empty_plan_has_the_researcher_ask_what_the_shopper_wants():
    class StillEmpty(Script):
        def _plan(self, messages):
            self.plans.append(messages)
            return {"content": "", "tool_calls": [{"name": "plan", "arguments": {"objectives": []}}]}

    def ask(messages):
        assert "Ask the shopper, through answer, one short question" in messages[-1]["content"]
        return [call("answer", message="What would you like me to find?")]

    model = StillEmpty(ask)
    with open_bridge(":memory:", agent=model) as bridge:
        turn = start(bridge, "help")
    assert len(model.plans) == 2 and len(model.seen) == 1
    assert turn["reply"] == "What would you like me to find?" and turn["answer"]["cards"] == []


def test_common_units_in_words_are_specs():
    from specialist_agent.assistant import checkable_specs, term_met

    assert checkable_specs(["climatiseurs 9000 BTU", "frigo 400 litres", "TV 55 inch"]) == ["9000 btu", "400 l", "55 pouces"]
    assert term_met("400 L", "Capacité 400 litres") and term_met("8 kg", "Capacité 9 kg") and not term_met("8 kg", "Capacité 7 kg")


def test_a_reply_that_reports_a_cart_change_that_never_ran_is_sent_back():
    from test_assistant import PHONE, cart_html, drive

    def honest(messages):
        assert "no add_to_cart or remove_from_cart ran" in messages[-1]["content"]
        return [call("remove_from_cart", products=["77001"])]

    model = Script(
        [call("plan", objectives=[{"need": "remove the phone from the cart", "kind": "cart"}])],
        [call("read_cart")],
        [call("answer", message="I've removed the Lesia Young 1 from your cart.")],
        honest,
        [call("answer", message="I've removed the Lesia Young 1 from your cart; it is now empty.")],
    )
    pages = {"cart": cart_html("Smartphone Lesia Young 1", PHONE, "176,500 DT")}
    with open_bridge(":memory:", agent=model) as bridge:
        turn = start(bridge, "remove the phone from my cart")
        from test_conversation import resume

        while turn.get("pending"):
            if turn["pending"] == "cart_change":
                turn = resume(bridge, turn, "cart_change", html=pages["cart"].replace("176,500 DT", "0,000 DT"), changes=[{"id": "77001", "ok": True}])
            else:
                turn = resume(bridge, turn, "cart", html=pages["cart"])
    assert turn["reply"].startswith("I've removed the Lesia Young 1")
    assert not model.steps


def test_planner_guards_language_and_terabytes():
    from specialist_agent.planner import lift_specs

    plan = lift_specs(clean_plan({"objectives": [{"need": "add MSI Thin GF63 i5 to cart"}, {"need": "2 TB storage"}]}))
    assert plan["parts"][0]["must"] == [] and plan["parts"][1]["must"] == ["2 to"]
    stub = Stub({"content": "", "tool_calls": [{"name": "plan", "arguments": {"language": "ar", "objectives": [{"need": "help"}]}}]})
    update = plan_request(_assistant(stub), _state("3aweni brabi"))
    assert update["plan"]["language"] is None


def test_a_reply_that_says_it_will_add_to_the_cart_is_sent_back():
    from specialist_agent.assistant import _PROMISE

    assert _PROMISE.search("I'll add the MSI Thin GF63 i5 to your cart.")
    assert _PROMISE.search("Je vais ajouter le MSI à votre panier.")


def test_an_objective_in_a_script_the_shopper_did_not_use_is_dropped():
    stub = Stub({"content": "", "tool_calls": [{"name": "plan", "arguments": {"objectives": [{"need": "تبريد", "kind": "find"}]}}]})
    update = plan_request(_assistant(stub), _state("3aweni brabi"))
    assert update["plan"]["parts"] == [] and update["path"] == "fast"
    kept = Stub({"content": "", "tool_calls": [{"name": "plan", "arguments": {"objectives": [{"need": "مكيف", "kind": "find"}]}}]})
    assert [p["need"] for p in plan_request(_assistant(kept), _state("أريد مكيف"))["plan"]["parts"]] == ["مكيف"]


def test_a_plan_that_folds_two_products_into_one_is_asked_to_split_them():
    class Folded(Script):
        def _plan(self, messages):
            self.plans.append(messages)
            if len(self.plans) == 1:
                return {"content": "", "tool_calls": [{"name": "plan", "arguments": {"products_to_buy": ["printer", "ink"], "objectives": [
                    {"need": "printer with ink", "kind": "find", "category": "imprimante"}]}}]}
            assert "the shopper also wants ink along with the other product" in messages[-1]["content"]
            return {"content": "", "tool_calls": [{"name": "plan", "arguments": {"products_to_buy": 2, "objectives": [
                {"need": "printer", "kind": "find", "category": "imprimante"},
                {"need": "ink", "kind": "find", "category": "encre", "goes_with": "the printer"}]}}]}

    model = Folded([call("answer", message="No printer or ink was found yet.")])
    with open_bridge(":memory:", agent=model) as bridge:
        state = plan_request(bridge.conversation.assistant, _state("a printer with its ink"))
    assert len(model.plans) == 2 and [p["need"] for p in state["plan"]["parts"]] == ["printer", "ink"]
    # A bare count still works, and a plan with as many objectives as products is not asked again.
    assert _products(3) == ["", "", ""] and _products(["a", "a ", "b"]) == ["a", "b"] and _products(None) == []


def test_what_the_shopper_wants_along_with_an_item_needs_an_objective_of_its_own():
    find = lambda *needs: [{"need": need, "kind": "find"} for need in needs]
    assert folded_items("une imprimante wifi avec son encre, budget 800 DT", find("imprimante wifi avec son")) == ["encre"]
    assert folded_items("a phone with its charger, 800 DT for both", find("phone with charger")) == ["charger"]
    # Its own objective, or a plain feature ("with GPS"), asks nothing.
    assert folded_items("a phone with its charger", find("phone", "charger for the phone")) == []
    assert folded_items("a smartwatch with GPS under 500 DT", find("smartwatch with GPS")) == []
    assert folded_items("nheb pc gamer m3ah souris", find("pc gamer")) == ["souris"]
