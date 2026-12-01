"""The agent team graph: wiring, pass-through roles and agent tags."""

from specialist_agent.local_api import open_bridge
from specialist_agent.team import AGENTS, Team, tag
from specialist_agent.tunisianet import BASE_URL

from test_assistant import LAPTOPS, Script, call, drive, listing_page
from test_conversation import start

URL = f"{BASE_URL}/recherche?s=pc+portable"


def _laptop_turn(bridge, message="a laptop"):
    return drive(bridge, start(bridge, message), {URL: listing_page([c for c, _ in LAPTOPS], slider=False)}, [])


def _script():
    return Script(
        [call("search_products", query="pc portable", plan={"language": "en", "parts": [{"need": "laptop"}]})],
        [call("answer", message="The Lenovo IdeaPad Slim 5 is listed at 2 899 DT.", picks=[{"part": 1, "product_ids": ["901"]}])],
    )


def test_the_bridge_runs_model_turns_through_the_team():
    with open_bridge(":memory:", agent=_script()) as bridge:
        assert isinstance(bridge.conversation, Team)


def test_the_team_graph_runs_its_roles_in_order():
    with open_bridge(":memory:", agent=_script()) as bridge:
        graph = bridge.conversation.graph.get_graph()
        edges = {(e.source, e.target) for e in graph.edges}
    assert set(AGENTS) <= set(graph.nodes)
    for source, target in [("__start__", "planner"), ("planner", "dispatch"), ("dispatch", "researcher"), ("researcher", "collect"),
                           ("collect", "dispatch"), ("collect", "optimizer"), ("dispatch", "optimizer"), ("optimizer", "writer"), ("writer", "critic"),
                           ("writer", "researcher"), ("critic", "writer"), ("critic", "researcher"), ("critic", "__end__")]:
        assert (source, target) in edges


def test_the_researcher_is_the_assistant_loop_unchanged():
    with open_bridge(":memory:", agent=_script()) as bridge:
        team = bridge.conversation
        research = set(team.research.get_graph().nodes)
        own = set(team.assistant.graph.get_graph().nodes)
    assert research == own == {"__start__", "think", "act", "collect", "finish", "__end__"}


def test_pass_through_roles_keep_the_researchers_reply_and_picks():
    with open_bridge(":memory:", agent=_script()) as bridge:
        answer = _laptop_turn(bridge)
        state = bridge.conversation.graph.get_state(bridge.conversation.config(answer["turn_id"])).values
    assert answer["reply"] == "The Lenovo IdeaPad Slim 5 is listed at 2 899 DT."
    assert state["reply"] == answer["reply"]
    # The optimizer ranks what the research found: every laptop meets the (empty) must-haves.
    assert state["picks"][0]["part"] == 1 and set(state["picks"][0]["product_ids"]) == {"901", "902", "903"}
    assert state["path"] == "fast" and state["objectives"] == [{"id": "o1", "need": "laptop", "must": []}]
    assert state["verdicts"] == [{"problems": [], "model": False, "fixed": False}]
    assert {f["id"] for f in state["findings"]["o1"]["products"]} == {"901", "902", "903"}
    assert state["findings"]["o1"]["picks"] == ["901"] and state["findings"]["o1"]["note"] == answer["reply"]
    assert [e["agent"] for e in state["events"] if e["name"] == "agent_step"] == ["dispatch", "collect", "optimizer", "writer"]


def test_every_event_names_its_agent():
    with open_bridge(":memory:", agent=_script()) as bridge:
        turn = start(bridge, "a laptop")
        # While a page is read, the running turn's events are tagged too.
        assert turn["pending"] == "case" and all(e.get("agent") for e in turn["events"])
        answer = drive(bridge, turn, {URL: listing_page([c for c, _ in LAPTOPS], slider=False)}, [])
        trace = bridge.conversation.trace(answer["turn_id"])
    assert all(e.get("agent") for e in answer["events"])
    agents = {e["name"]: e["agent"] for e in trace["timeline"]}
    assert agents["turn_started"] == "team"
    assert agents["model_planned"] == "planner"
    assert agents["model_answered"] == agents["tool"] == "researcher"


def test_the_trace_keeps_the_researchers_checkpoints_for_time_travel():
    with open_bridge(":memory:", agent=_script()) as bridge:
        answer = _laptop_turn(bridge)
        trace = bridge.conversation.trace(answer["turn_id"])
    research = [s for s in trace["steps"] if s["agent"] == "researcher"]
    assert {n for s in research for n in s["nodes"]} >= {"think", "act", "collect", "finish"}
    assert "think" in trace["nodes"] and "planner" in trace["team"]["nodes"]
    # Team roles come around the researcher's steps, in order.
    order = [s["agent"] for s in trace["steps"] if s["agent"] != "researcher"]
    assert order.index("dispatch") < order.index("optimizer") < order.index("writer")
    assert trace["steps"][-1]["event_count"] == len(trace["timeline"])


def test_a_follow_up_turn_carries_what_the_team_learned():
    model = Script(
        [call("search_products", query="pc portable", plan={"parts": [{"need": "laptop"}]})],
        [call("answer", message="Three laptops are listed.")],
        [call("answer", message="The HP 250 G9 is listed at 1 699 DT.")],
    )
    with open_bridge(":memory:", agent=model) as bridge:
        first = _laptop_turn(bridge, "show me laptops")
        follow = start(bridge, "how much is the HP one?", prior_turn_id=first["turn_id"])
    assert "902: PC Portable HP 250 G9" in model.seen[-1][0][1]["content"]
    assert follow["reply"] == "The HP 250 G9 is listed at 1 699 DT."


def test_tag_keeps_an_agent_already_named():
    assert tag([{"name": "a"}, {"name": "b", "agent": "critic"}]) == [
        {"name": "a", "agent": "researcher"},
        {"name": "b", "agent": "critic"},
    ]


# ---- phase 3: one research run per objective ----------------------------------


def test_the_fast_path_runs_once_on_the_whole_message():
    with open_bridge(":memory:", agent=_script()) as bridge:
        answer = _laptop_turn(bridge, "a laptop for school")
        model = bridge.conversation.model
        trace = bridge.conversation.trace(answer["turn_id"])
    assert len(model.seen) == 2
    assert [m["content"] for m in model.seen[0][0] if m["role"] == "user"][-1] == "a laptop for school"
    assert sum(1 for s in trace["steps"] if s["nodes"] == ["finish"]) == 1


def test_a_cart_dependent_part_reads_the_cart_and_the_other_part_does_not():
    from test_assistant import PHONE, cart_html, resume, observe
    from specialist_agent.tunisianet import BASE_URL

    chargers = f"{BASE_URL}/recherche?s=chargeur"
    charger = f'<article data-id-product="66001"><h2 class="product-title"><a href="{BASE_URL}/chargeur/66001-c.html">Chargeur USB Type-C 20W</a></h2><div class="product-price-and-shipping"><span class="price">29,000 DT</span></div></article>'
    from test_assistant import detail
    pages = {
        URL: listing_page([c for c, _ in LAPTOPS], slider=False),
        chargers: listing_page([charger], slider=False),
        PHONE: detail(PHONE, "Smartphone Lesia Young 1", "Batterie", "3000 mAh", "176,500 DT"),
        "cart": cart_html("Smartphone Lesia Young 1", PHONE, "176,500 DT"),
    }
    model = Script(
        [call("plan", objectives=[
            {"need": "laptop", "kind": "find", "category": "pc portable"},
            {"need": "charger for the phone", "kind": "find", "category": "chargeur", "from_cart": True, "goes_with": "the phone in the cart"},
        ])],
        [call("answer", message="The Lenovo IdeaPad Slim 5 is listed at 2 899 DT.", picks=[{"part": 1, "product_ids": ["901"]}])],
        [call("answer", message="The Lesia Young 1 page does not list its port; the Chargeur USB Type-C 20W is 29 DT.", picks=[{"part": 1, "product_ids": ["66001"]}])],
        [call("answer", message="For the laptop, the Lenovo IdeaPad Slim 5 at 2 899 DT. For the charger, the Lesia Young 1 page does not list its port; the Chargeur USB Type-C 20W is 29 DT.",
              picks=[{"part": 1, "product_ids": ["901"]}, {"part": 2, "product_ids": ["66001"]}])],
    )
    order = []
    with open_bridge(":memory:", agent=model) as bridge:
        turn = start(bridge, "a laptop, and a charger for the phone in my cart")
        while turn.get("pending"):
            if turn["pending"] == "cart":
                order.append("cart")
                turn = resume(bridge, turn, "cart", html=pages["cart"])
                continue
            case = bridge.coordinator.get(turn["case"]["case_id"])
            while case.pending:
                order.append(case.pending.url)
                case = observe(bridge.coordinator, case.pending, pages[case.pending.url])
            turn = resume(bridge, turn, "case", case_id=case.case_id)
        state = bridge.conversation.graph.get_state(bridge.conversation.config(turn["turn_id"])).values
    # Part 1 reads only its search; part 2 reads the cart, the phone page, then its search.
    assert order == [URL, "cart", PHONE, chargers]
    assert {p["id"] for p in state["findings"]["o1"]["products"]} == {"901", "902", "903"}
    # The phone page read for the charger is part of that part's evidence.
    assert {p["id"] for p in state["findings"]["o2"]["products"]} == {"66001", "77001"}
    assert turn["reply"].startswith("For the laptop") and len(model.seen) == 3


def test_stopping_during_a_part_ends_the_whole_turn():
    model = Script(
        [call("plan", objectives=[{"need": "laptop", "kind": "find", "category": "pc portable"}, {"need": "mouse", "kind": "find", "category": "souris"}])],
    )
    with open_bridge(":memory:", agent=model) as bridge:
        turn = start(bridge, "a laptop and a mouse")
        assert turn["pending"] == "case"
        status, stopped = bridge.dispatch("POST", f"/v1/turns/{turn['turn_id']}/cancel", {})
        state = bridge.conversation.graph.get_state(bridge.conversation.config(turn["turn_id"])).values
    assert stopped["pending"] is None and stopped["reply"] == "Stopped."
    assert list(state["findings"]) == ["o1"] and model.seen == []


def test_the_trace_lists_every_research_runs_tools_in_order():
    mice = f"{BASE_URL}/recherche?s=souris"
    mouse = f'<article data-id-product="66002"><h2 class="product-title"><a href="{BASE_URL}/souris/66002-s.html">Souris sans fil Logitech M185</a></h2><div class="product-price-and-shipping"><span class="price">39,000 DT</span></div></article>'
    model = Script(
        [call("plan", objectives=[{"need": "laptop", "kind": "find", "category": "pc portable"}, {"need": "mouse", "kind": "find", "category": "souris"}])],
        [call("answer", message="The Lenovo IdeaPad Slim 5 at 2 899 DT and the Logitech M185 at 39 DT.",
              picks=[{"part": 1, "product_ids": ["901"]}, {"part": 2, "product_ids": ["66002"]}])],
    )
    pages = {URL: listing_page([c for c, _ in LAPTOPS], slider=False), mice: listing_page([mouse], slider=False)}
    with open_bridge(":memory:", agent=model) as bridge:
        turn = drive(bridge, start(bridge, "a laptop and a mouse"), pages, [])
        trace = bridge.conversation.trace(turn["turn_id"])
        state = bridge.conversation.graph.get_state(bridge.conversation.config(turn["turn_id"])).values
    searched = [t["result"]["page"] for t in trace["tools"] if t["name"] == "search_products"]
    assert [page.split("s=")[1] for page in searched] == ["pc+portable", "souris"]
    assert trace["message"] == "a laptop and a mouse"
    assert {e.get("objective") for e in trace["timeline"] if e.get("agent") == "researcher"} == {"o1", "o2"}
    # The turn's state keeps every part's products as read in this message: the bundle total is checked against them.
    assert {"901", "66002"} <= set(state["turn_seen"])
