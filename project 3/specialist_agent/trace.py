"""Expose compiled topology and checkpoint steps without private case payloads."""

from typing import Any


def graph_trace(graph: Any, config: dict) -> dict:
    topology = graph.get_graph()
    history = list(graph.get_state_history(config, limit=180))
    if not history:
        raise KeyError("Unknown run")
    steps = []
    for snapshot in reversed(history):
        values = snapshot.values
        if not values:
            continue
        event = (values.get("events") or [{}])[-1]
        findings = (
            values.get("findings", ()) if event.get("name") == "offers_checked" else ()
        )
        steps.append(
            {
                "index": snapshot.metadata.get("step", 0),
                "nodes": list(snapshot.next) or ["__end__"],
                "status": values.get("status"),
                "reason": event.get("reason"),
                "event": event.get("name"),
                "duration_ms": event.get("duration_ms"),
                "failed_checks": list(
                    dict.fromkeys(
                        item["reason"] for item in findings if item["verdict"] == "fail"
                    )
                ),
            }
        )
    return {
        "nodes": list(topology.nodes),
        "edges": [
            {
                "source": edge.source,
                "target": edge.target,
                "conditional": edge.conditional,
            }
            for edge in topology.edges
        ],
        "steps": steps,
    }
