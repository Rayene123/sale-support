# Person 4 — Chrome experience and observability

Own the shopper-facing Chrome side panel and the Control room used to inspect a turn.

## Responsibilities

- Render the conversation and product cards with links and photos. Present turn progress, cancellation, and cart status in the side panel.
- Show the agent graph, per-agent timeline, checkpoint replay, and step details in the Control room.
- Plot the Optimizer's Pareto data by objective and verify that the panel and trace show the same run.

## Code and checks

Own [panel.js](../../chrome-extension/panel.js), [turn-flow.js](../../chrome-extension/turn-flow.js), [control.js](../../chrome-extension/control.js), [dashboard.js](../../chrome-extension/dashboard.js), [live-data.js](../../chrome-extension/live-data.js), and [live-view.js](../../chrome-extension/live-view.js). Use [panel tests](../../tests/test_panel.mjs), [dashboard view tests](../../tests/test_views.mjs), and the Chrome journey.

## Handoff and demo

Use Person 1's turn lifecycle, Person 2's cart results, and Person 3's picks and chart data. Run the shared shopping request in Chrome, then replay the same turn in the Control room.
