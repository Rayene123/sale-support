"""The Writer node: the reply from the optimizer's picks, its rewrite and its hand-off."""

from specialist_agent.local_api import open_bridge
from specialist_agent.tunisianet import BASE_URL

from test_assistant import LAPTOPS, PHONE, Script, call, cart_html, drive, listing_page
from test_conversation import resume, start

URL = f"{BASE_URL}/recherche?s=pc+portable"
PAGES = {URL: listing_page([c for c, _ in LAPTOPS], slider=False)}
def plan():
    # A fresh list each time: the test model takes the plan out of the step it reads.
    return [call("plan", objectives=[{"need": "laptop", "kind": "find", "category": "pc portable", "must": ["16 Go"]}])]


def _state(bridge, turn):
    return bridge.conversation.graph.get_state(bridge.conversation.config(turn["turn_id"])).values


def test_the_writer_writes_the_reply_from_the_picks_in_one_model_call():
    model = Script(plan(), [call("answer", message="The Lenovo IdeaPad Slim 5 at 2 899 DT has 16 GB.", picks=[{"part": 1, "product_ids": ["901"]}])])
    with open_bridge(":memory:", agent=model) as bridge:
        turn = drive(bridge, start(bridge, "a laptop with 16 GB"), PAGES, [])
        state = _state(bridge, turn)
    assert len(model.seen) == 1 and turn["reply"] == "The Lenovo IdeaPad Slim 5 at 2 899 DT has 16 GB."
    note = model.seen[0][0][-1]["content"]
    assert "Part 1: laptop (must: 16 Go): pick 901: PC Portable Lenovo IdeaPad Slim 5" in note and "At most 70 words" in note
    writer = [e for e in state["events"] if e.get("agent") == "writer"]
    assert [e["name"] for e in writer][:2] == ["model_answered", "replied"] and writer[-1]["name"] == "agent_step"
    assert state["stage"] == "written" and [c["title"] for c in turn["answer"]["cards"]][0].startswith("PC Portable Lenovo IdeaPad Slim 5")


def test_a_writer_that_needs_pages_hands_the_reply_to_a_research_run():
    model = Script(
        plan(),
        [call("open_product", product="901")],
        [call("open_product", product="901")],
        [call("answer", message="The Lenovo IdeaPad Slim 5 at 2 899 DT has 16 GB.")],
    )
    from test_catalog import detail

    pages = PAGES | {LAPTOPS[0][1]: detail(LAPTOPS[0][1], "PC Portable Lenovo IdeaPad Slim 5", "Mémoire", "16 Go", "2 899,000 DT")}
    reads = []
    with open_bridge(":memory:", agent=model) as bridge:
        turn = drive(bridge, start(bridge, "a laptop with 16 GB"), pages, reads)
        state = _state(bridge, turn)
    assert reads == [URL, LAPTOPS[0][1]] and turn["reply"] == "The Lenovo IdeaPad Slim 5 at 2 899 DT has 16 GB."
    assert any(e["name"] == "writer_needs_pages" for e in state["events"]) and state["stage"] == "compose"


def test_a_critic_note_on_a_written_reply_goes_back_to_the_writer_once():
    def rewrite(messages):
        assert messages[-1]["content"].startswith("(Critic check before sending") and messages[-2]["role"] == "assistant"
        return [call("answer", message="The Lenovo IdeaPad Slim 5 at 2 899 DT has 16 GB.", picks=[{"part": 1, "product_ids": ["901"]}])]

    model = Script(
        plan(),
        # Names a product that misses the must-have while one meets it: the critic's code check flags it.
        [call("answer", message="The Asus Vivobook Go is a fine choice.")],
        rewrite,
    )
    with open_bridge(":memory:", agent=model) as bridge:
        turn = drive(bridge, start(bridge, "a laptop with 16 GB"), PAGES, [])
        state = _state(bridge, turn)
    assert turn["reply"] == "The Lenovo IdeaPad Slim 5 at 2 899 DT has 16 GB." and not model.steps
    assert [v["fixed"] for v in state["verdicts"]] == [True, False]
    assert state["stage"] == "written"


def test_a_cart_reply_from_the_research_run_passes_through_the_writer():
    model = Script(
        [call("plan", objectives=[{"need": "see the cart", "kind": "cart"}])],
        [call("read_cart")],
        [call("answer", message="Your cart holds the Lesia Young 1 at 176,500 DT.")],
    )
    with open_bridge(":memory:", agent=model) as bridge:
        turn = start(bridge, "what's in my cart?")
        turn = resume(bridge, turn, "cart", html=cart_html("Smartphone Lesia Young 1", PHONE, "176,500 DT"))
        state = _state(bridge, turn)
    assert turn["reply"] == "Your cart holds the Lesia Young 1 at 176,500 DT."
    assert [e["reason"] for e in state["events"] if e.get("agent") == "writer"] == ["the research run's reply, as written"]
