# Person 1 — Planner and workflow orchestration

Own the Planner and the parent LangGraph that coordinates a shopping turn.

## Responsibilities

- Validate objectives, must-haves, and budgets against the shopper's request. Handle clarification before research when the plan needs more information.
- Route simple requests through the fast path and multi-objective requests through dispatch and collection. Preserve objective identity across handoffs and checkpoints.
- Own turn-level cancellation and routing for the Critic's single revision. Person 3 owns the verdict and revision content.

## Code and checks

Own [planner.py](../../specialist_agent/planner.py), [plan_check.py](../../specialist_agent/plan_check.py), and the graph routing in [team.py](../../specialist_agent/team.py). Use [planner tests](../../tests/test_planner.py) and [team tests](../../tests/test_team.py).

## Handoff and demo

Pass the validated objectives and routing context to Person 2, and collect their findings by objective. Demo an ambiguous request that triggers clarification, then show how a bundle request splits into objectives and rejoins after research.
