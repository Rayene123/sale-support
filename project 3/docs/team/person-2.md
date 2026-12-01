# Person 2 — Researcher and Tunisianet integration

Own the research subgraph and the browser tools that read Tunisianet and update the shopper's cart on request.

## Responsibilities

- Run catalog searches, category fallbacks, and product-page reads. Keep prices, stock, specifications, and near misses tied to the objective and its source pages.
- Own the browser read bridge and the preload of the next objective's first search.
- Handle cart reads and requested add or remove actions. Return the observed result and refreshed cart.

## Code and checks

Own the research and tool execution in [assistant.py](../../specialist_agent/assistant.py), the [Tunisianet adapter](../../specialist_agent/tunisianet.py), [browser worker](../../chrome-extension/background.js), and [cart relay](../../chrome-extension/cart-relay.js). Use [catalog adapter tests](../../tests/test_tunisianet.py) and [extension worker tests](../../tests/test_extension_worker.mjs).

## Handoff and demo

Return per-objective findings and product evidence to the workflow for Person 3. Provide cart results for Person 4 to display. Demo a search fallback, evidence from a product page, and a requested cart change verified by a cart reread.
