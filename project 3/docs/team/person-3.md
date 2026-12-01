# Person 3 — Optimizer, Writer, and Critic

Own recommendation quality from research findings through the checked shopper reply.

## Responsibilities

- Rank candidates by requirements, shortfalls, and budget. Select a bundle within the overall budget when one is available, and produce the Pareto data for each objective.
- Compose a concise reply that covers each objective using the selected products and observed evidence.
- Check product fit, budget, and support for product claims. Produce the verdict and feedback for the single revision that Person 1 routes.

## Code and checks

Own [optimizer.py](../../specialist_agent/optimizer.py), [writer.py](../../specialist_agent/writer.py), and [critic.py](../../specialist_agent/critic.py). Use [Optimizer tests](../../tests/test_optimizer.py), [Writer tests](../../tests/test_writer.py), and [Critic tests](../../tests/test_critic.py).

## Handoff and demo

Consume Person 2's findings and provide the checked reply, product picks, and Pareto data for Person 4. Demo a bundle under one total budget, the closest alternative for an unmet requirement, and a Critic verdict on an unsupported claim.
