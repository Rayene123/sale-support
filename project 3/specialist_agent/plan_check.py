"""Score the Planner on its own: one model call per request, no catalog reads.

    python -m specialist_agent.plan_check [--model qwen3.5:9b]

Each request says what a good plan holds: how many objectives, the budget
the shopper gave (as one objective's budget or the total), the must-have
specs, and whether the planner must ask a question instead. The requests
are not the agent_check ones; they spread over categories, English, French
and Tunisian Darija in Latin letters, single asks, bundles under one
budget, cart actions and vague asks.
"""

import argparse
from time import monotonic

from .agent_check import _runtime_paths

# (message, objectives (None: any), budget, must-haves, asks a question)
REQUESTS = [
    ("je cherche un frigo No Frost de 400 litres", 1, None, ["No Frost", "400 L"], False),
    ("I need a laptop with 16 GB RAM and an i7 for under 3500 DT", 1, 3500, ["16 Go", "i7"], False),
    ("nheb casque gamer b 150 dt", 1, 150, [], False),
    ("a microwave and a kettle, 400 DT for both", 2, 400, [], False),
    ("help", 0, None, [], True),
    ("chnowa 3andkom", 0, None, [], True),
    ("un aspirateur robot et des sacs pour mon aspirateur traîneau", 2, None, [], False),
    ("what's the cheapest iPhone?", 1, None, [], False),
    ("a monitor for my PS5, it has to be 144 Hz", 1, None, ["144 Hz"], False),
    ("remove the mouse from my cart", 1, None, [], False),
    ("show me my cart and suggest a mouse that goes with the laptop in it", 2, None, [], False),
    ("une imprimante laser, une ramette de papier et un toner, moins de 900 DT au total", 3, 900, [], False),
    ("a gaming setup: an RTX 4070 laptop, a 165 Hz monitor and a mechanical keyboard, 9000 DT total", 3, 9000, ["RTX 4070", "165 Hz"], False),
    ("nheb tv 50 pouces b 1500 dt", 1, 1500, [], False),
    ("a router", 1, None, [], False),
    ("a simple phone for my grandmother, around 300 DT", 1, 300, [], False),
    ("un sèche-cheveux", 1, None, [], False),
    ("something for my kitchen", None, None, [], None),
    ("I need 2 TB of storage for my PS5", 1, None, ["2 To"], False),
    ("a smartwatch with GPS under 500 DT and a charger for it", 2, 500, ["GPS"], False),
    ("est-ce que vous avez des climatiseurs 9000 BTU ?", 1, None, ["9000 BTU"], False),
    ("add two of the speaker you showed me to my cart", 1, None, [], False),
    ("a desk lamp and a desk organizer", 2, None, [], False),
    ("a gaming chair, red if possible", 1, None, [], False),
    ("cheap wireless earbuds", 1, None, [], False),
    ("for university: a laptop under 2500 DT, a backpack and a mouse", 3, 2500, [], False),
    ("ma fille a besoin d'une tablette pour l'école, 600 DT maximum", 1, 600, [], False),
    ("a power bank of at least 20000 mAh", 1, None, ["20000 mAh"], False),
    ("a webcam and a microphone for streaming, 500 dinars in total", 2, 500, [], False),
    ("3andi 2000 dt, nheb pc portable w souris", 2, 2000, [], False),
    ("an inkjet printer with its ink cartridges", 2, None, [], False),
    ("a phone with its charger, 800 DT for both", 2, 800, [], False),
    ("3aweni", 0, None, [], True),
    ("aidez-moi s'il vous plaît", 0, None, [], True),
    ("une chaise de bureau et un bureau en bois", 2, None, [], False),
    ("une imprimante wifi avec son encre, budget 800 DT en tout", 2, 800, [], False),
    ("a laptop with its mouse and a bag, 2500 DT in total", 3, 2500, [], False),
    ("a camera with a memory card and a tripod, 1500 DT in total", 3, 1500, [], False),
]


def score(plan, objectives, budget, must, question) -> dict:
    """Which parts of a plan match the expectation (None: not judged)."""
    from .assistant import term_met

    plan = plan or {"parts": []}
    parts = plan.get("parts") or []
    result = {}
    if objectives is not None:
        result["objectives"] = len(parts) == objectives
    budgets = [plan.get("total_budget_tnd"), *(p.get("max_price_tnd") for p in parts)]
    budgets = [b for b in budgets if b]
    if budget is None:
        result["budget"] = not budgets
    else:
        result["budget"] = any(abs(b - budget) <= 0.02 * budget for b in budgets)
    if must:
        stated = [m for p in parts for m in p.get("must", [])]
        result["must"] = all(any(term_met(want, m) or term_met(m, want) for m in stated) for want in must)
    if question is not None:
        result["question"] = bool(plan.get("question")) == question
    return result


def main():
    _runtime_paths()
    from .agent_model import DEFAULT_AGENT_MODEL, make_agent
    from .assistant import Assistant, plan_summary
    from .conversation import TurnRequest
    from .planner import plan_request

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default=DEFAULT_AGENT_MODEL)
    args = parser.parse_args()
    agent = make_agent(args.model)
    assistant = Assistant(coordinator=None, saver=None, model=agent)
    passed = total = 0
    timings, misses = [], {}
    for number, (message, objectives, budget, must, question) in enumerate(REQUESTS, 1):
        state = assistant.initial_state(TurnRequest(message=message), {})
        started = monotonic()
        update = plan_request(assistant, state)
        seconds = monotonic() - started
        timings.append(seconds)
        plan = update.get("plan") or {}
        print(f"\n[{number}] {message}")
        print(f"    {update['path']} path, {seconds:.1f} s: " + (plan_summary(plan) if plan else "no plan"))
        if plan.get("question"):
            print("    question:", plan["question"])
        if update.get("first_calls"):
            print("    first research calls:", ", ".join(f"{c['name']} {c['arguments']}" for c in update["first_calls"]))
        result = score(plan, objectives, budget, must, question)
        print("    " + ", ".join(f"{'PASS' if ok else 'FAIL'} {name}" for name, ok in result.items()))
        for name, ok in result.items():
            passed += ok
            total += 1
            if not ok:
                misses.setdefault(name, []).append(number)
    timings.sort()
    print(f"\nPlans: {passed}/{total} checks passed; median {timings[len(timings) // 2]:.1f} s per plan")
    for name, where in misses.items():
        print(f"  {name} missed on: {', '.join(map(str, where))}")


if __name__ == "__main__":
    main()
