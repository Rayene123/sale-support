"""The model leads interpretation, planning, identity and wording; rules guard facts."""

from specialist_agent.conversation import TurnRequest
from specialist_agent.language import Intent, PlanChoice, grounded_reply
from specialist_agent.local_api import open_bridge
from specialist_agent.tunisianet import BASE_URL

from test_catalog import detail, observe
from test_conversation import resume, start
from test_relevance import listing
from test_shopping_journeys import page


def drive(bridge, turn, products):
    """Answer each page request: known product pages, else the listing."""
    case = bridge.coordinator.get(turn["case"]["case_id"])
    by_url = {data[0][1]: data for data in products}
    reads = []
    while case.pending and case.pending.kind == "page":
        request = case.pending
        reads.append(request)
        html = (
            by_url[request.url][1]
            if request.url in by_url
            else listing(*(data[0] for data in products))
        )
        case = observe(bridge.coordinator, request, html)
    return resume(bridge, turn, "case", case_id=case.case_id), reads, case


class Model:
    """A stand-in for the local model with every capability."""

    def __init__(self, intent=None, plan=None, judge=None, text=None):
        self.intent, self._plan, self.judge, self.text = intent, plan, judge, text
        self.plans = []

    def interpret(self, message, context):
        return self.intent

    def write(self, language, facts, fallback):
        return (self.text or fallback), ("model" if self.text else "fallback")

    def plan(self, payload):
        self.plans.append(payload)
        return self._plan(payload) if self._plan else None

    def judge_identity(self, subject, title, specs):
        return self.judge(subject, title) if self.judge else None


def test_french_written_budget_reaches_the_search_with_a_clean_subject():
    lap = page(830, "pc-portable", "PC Portable Lenovo IdeaPad 3", "900 DT")
    message = "je cherche un pc portable à moins de trois mille dinars"
    for model in (
        None,
        Model(Intent(action="search", query="pc portable", subject="pc portable")),
    ):
        with open_bridge(":memory:", language=model) as bridge:
            turn = start(bridge, message)
            req = turn["case"]["requirements"]
            assert req["max_price_millimes"] == 3_000_000
            assert req["subject"] == "pc portable"
            answer, _, _ = drive(bridge, turn, [lap])
            assert [c["title"] for c in answer["answer"]["cards"]] == [lap[0][2]]
            assert "3\u202f000 DT" in answer["reply"] or "3,000 DT" in answer["reply"]


def _two_laptops(bridge, model=None):
    products = [
        page(851, "pc-portable", "PC Portable Alpha", "1 200 DT"),
        page(852, "pc-portable", "PC Portable Beta", "1 950 DT"),
    ]
    turn = start(bridge, "Find a laptop under 2000 DT")
    answer, _, case = drive(bridge, turn, products)
    return answer, case, products


def test_an_unanswered_question_does_not_trap_the_conversation():
    with open_bridge(":memory:") as bridge:
        answer, case, products = _two_laptops(bridge)
        question = bridge.conversation.start(
            TurnRequest(
                message="Is it in stock?",
                case_id=case.case_id,
                prior_turn_id=answer["turn_id"],
            )
        )
        assert "Which product" in question["reply"]
        picked = bridge.conversation.start(
            TurnRequest(
                message="the Beta one",
                case_id=case.case_id,
                prior_turn_id=question["turn_id"],
            )
        )
        assert picked["case"]["start_url"] == products[1][0][1]
        other = bridge.conversation.start(
            TurnRequest(
                message="how about a printer under 300 DT instead",
                case_id=case.case_id,
                prior_turn_id=question["turn_id"],
            )
        )
        assert other["pending"] == "case"
        assert other["case"]["requirements"]["max_price_millimes"] == 300_000


def test_the_model_action_wins_over_keyword_shortcuts():
    with open_bridge(":memory:") as bridge:
        answer, case, _ = _two_laptops(bridge)
        bridge.conversation.language = Model(
            Intent(action="search", query="imprimante", subject="imprimante")
        )
        turn = bridge.conversation.start(
            TurnRequest(
                message="What printers are available under 500 DT?",
                case_id=case.case_id,
                prior_turn_id=answer["turn_id"],
            )
        )
        assert turn["case"]["requirements"]["query"] == "imprimante"
        assert turn["case"]["start_url"] is None


def test_the_model_plans_catalog_steps_from_legal_options():
    def choose_beta(payload):
        options = [item["action"] for item in payload["options"]]
        index = next((i for i, text in enumerate(options) if "Beta" in text), None)
        if index is None:
            return None
        return PlanChoice(choice=index, rationale="Beta is closest to the request")

    model = Model(
        Intent(action="search", query="pc portable", subject="pc portable"),
        plan=choose_beta,
    )
    products = [
        page(851, "pc-portable", "PC Portable Alpha", "1 200 DT"),
        page(852, "pc-portable", "PC Portable Beta", "1 950 DT"),
    ]
    with open_bridge(":memory:", language=model) as bridge:
        turn = start(bridge, "Find a laptop under 2000 DT")
        _, reads, _ = drive(bridge, turn, products)
        assert reads[1].url == products[1][0][1]
        assert reads[1].reason == "Agent: Beta is closest to the request"
        assert model.plans and model.plans[0]["shopper_request"]["max_price"] == (
            "2000.000 DT"
        )


def test_the_model_can_rewrite_a_failing_search():
    mouse = page(901, "souris", "Souris Sans Fil Logitech M185", "35 DT")

    def research(payload):
        options = [item["action"] for item in payload["options"]]
        if any("Souris" in text for text in options):
            return None  # fall back to the policy once results are relevant
        return PlanChoice(
            choice=next(i for i, t in enumerate(options) if t.startswith("search")),
            new_query="souris sans fil",
            rationale="English words return nothing on Tunisianet",
        )

    model = Model(
        Intent(action="search", query="wireless mouse", subject="mouse"),
        plan=research,
    )
    unrelated = (("990", f"{BASE_URL}/x/990-cable.html", "Câble HDMI 2m"),)
    with open_bridge(":memory:", language=model) as bridge:
        turn = start(bridge, "find a wireless mouse under 50 DT")
        case = bridge.coordinator.get(turn["case"]["case_id"])
        case = observe(bridge.coordinator, case.pending, listing(*unrelated))
        assert case.pending.url == f"{BASE_URL}/recherche?s=souris+sans+fil"
        case = observe(bridge.coordinator, case.pending, listing(mouse[0]))
        while case.pending:
            case = observe(bridge.coordinator, case.pending, mouse[1])
        answer = resume(bridge, turn, "case", case_id=case.case_id)
        assert answer["answer"]["cards"][0]["title"] == mouse[0][2]


def test_the_model_settles_only_identities_the_rules_leave_open():
    url = f"{BASE_URL}/souris/905-m185.html"
    unclear = (("905", url, "Logitech M185 sans fil"), detail(url, "Logitech M185 sans fil", "Couleur", "Gris", "35 DT"))
    for verdict, cards in ((None, 0), (True, 1)):
        model = Model(
            Intent(action="search", query="souris", subject="souris"),
            judge=lambda subject, title: verdict,
        )
        with open_bridge(":memory:", language=model) as bridge:
            turn = start(bridge, "find a mouse under 50 DT")
            answer, _, case = drive(bridge, turn, [unclear])
            assert len(answer["answer"]["cards"]) == cards
            if cards:
                assert any(
                    f.reason == "model_identity_judgment" for f in case.findings
                )
    # A rule contradiction is never overturned by the model.
    battery = page(906, "jardin", "Batterie pour tondeuse Atlas", "40 DT")
    model = Model(
        Intent(action="search", query="tondeuse", subject="tondeuse"),
        judge=lambda subject, title: True,
    )
    with open_bridge(":memory:", language=model) as bridge:
        answer, _, _ = drive(
            bridge, start(bridge, "find a tondeuse under 100 DT"), [battery]
        )
        assert answer["answer"]["cards"] == []


def test_written_replies_must_stay_grounded_in_verified_facts():
    facts = {"products": [{"name": "PC Portable Alpha"}, {"name": "PC Portable Beta"}]}
    draft = "I'd pick PC Portable Alpha (1,200.000 DT, in stock). PC Portable Beta costs 1,950.000 DT."
    assert grounded_reply(
        "PC Portable Alpha is my pick at 1,200.000 DT and it is in stock. Beta costs 1,950.000 DT.",
        draft,
        facts,
    )
    assert not grounded_reply("PC Portable Alpha costs 999 DT.", draft, facts)
    assert not grounded_reply(
        "PC Portable Alpha has a 2 year warranty.", draft, facts
    )
    assert not grounded_reply(
        "Go for PC Portable Beta, then PC Portable Alpha.", draft, facts
    )


def test_a_grounded_model_reply_reaches_the_shopper():
    text = "My pick is PC Portable Beta at 1,950.000 DT, in stock and under your 2,000 DT budget."
    model = Model(
        Intent(action="search", query="pc portable", subject="pc portable"), text=text
    )
    with open_bridge(":memory:", language=model) as bridge:
        answer, _, _ = _two_laptops(bridge)
        assert answer["reply"] == text
