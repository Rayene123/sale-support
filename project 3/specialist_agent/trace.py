"""Expose compiled topology and checkpoint steps without private case payloads."""

from typing import Any


def _changes(before: dict, after: dict) -> list[str]:
    """What a checkpoint changed in the turn's state, in plain words."""
    notes = []
    if isinstance(after.get("plan"), dict) and after.get("plan") != before.get("plan"):
        parts = (after["plan"] or {}).get("parts") or []
        notes.append("plan saved: " + "; ".join(str(p.get("need")) for p in parts))
    products = after.get("products") if isinstance(after.get("products"), dict) else {}
    new = [k for k in products if k not in (before.get("products") or {})]
    if new:
        titles = [str((products[k] or {}).get("title", k))[:60] for k in new[:4]]
        notes.append(f"{len(new)} products seen: " + "; ".join(titles) + ("…" if len(new) > 4 else ""))
    if isinstance(after.get("cart"), dict) and after.get("cart") != before.get("cart"):
        notes.append(f"cart read: {len((after['cart'] or {}).get('items') or [])} lines, total {(after['cart'] or {}).get('total')}")
    if after.get("pending") != before.get("pending"):
        notes.append(f"waiting for the browser ({after['pending']})" if after.get("pending") else "browser result received")
    if len(after.get("queue") or []) > len(before.get("queue") or []):
        notes.append("queued: " + ", ".join(str(c.get("name")) for c in after["queue"] if isinstance(c, dict)))
    if (after.get("corrections") or 0) > (before.get("corrections") or 0):
        notes.append("reply sent back by the answer check")
    if after.get("final") and not before.get("final"):
        notes.append("reply ready")
    if after.get("reply") and not before.get("reply"):
        notes.append("reply sent")
    return notes


def graph_trace(graph: Any, config: dict, topology: Any = None) -> dict:
    """Steps of the run saved under `config`; `topology` draws another graph
    than the one read (a subgraph's own nodes, read through its parent)."""
    topology = topology or graph.get_graph()
    history = list(graph.get_state_history(config, limit=180))
    if not history:
        raise KeyError("Unknown run")
    steps = []
    previous: dict = {}
    for snapshot in reversed(history):
        values = snapshot.values
        if not values:
            continue
        changes = _changes(previous, values)
        previous = values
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
                "event_count": len(values.get("events") or []),
                "changes": changes,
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
