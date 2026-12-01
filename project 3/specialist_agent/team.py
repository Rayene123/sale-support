"""The agent team: one parent LangGraph graph around the shopping assistant.

    planner -> dispatch -> researcher -> collect -> optimizer -> critic -> writer -> END
                  ^                         |
                  +------ next objective ---+

The planner (planner.py) turns the message into objectives with one model
call. The researcher is the assistant's own think/act/collect/finish loop
(assistant.py), run as a subgraph: its checkpoints live under the team's
thread, so page reads still pause the turn (LangGraph interrupts pass through
the parent) and the technical view still walks every saved step.

One objective (or none) takes the fast path: one research run on the whole
message, as before. Several objectives take the full path: dispatch runs the
researcher once per objective with only that objective in its prompt, and
collect keeps each part's findings apart (candidates, read prices, stock,
specs, near misses). The browser loads the next objective's first search
while the model works on the current one. The last part's run also sees the
earlier parts' findings and writes the one reply, under the answer gate that
checks every part is answered, so composing it costs no model call of its own. The optimizer, critic and writer
still take a fast path.

Every trace event names the agent that wrote it (`agent`), and research
events of the full path name their objective (`objective`).
"""

from time import perf_counter, time

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, StateSnapshot

from .agent_model import ModelUnavailable
from .assistant import BUILD, MEMORY_TURNS, AgentState, _event, carried_from, part_line, plan_note, plan_summary
from .conversation import TurnRequest, TurnResult
from .critic import review
from .optimizer import describe, optimize
from .planner import opening_calls, plan_request
from .writer import write
from .trace import graph_trace

AGENTS = ("planner", "dispatch", "researcher", "collect", "optimizer", "critic", "writer")
# How many times the critic may send work back (used from phase 4 on).
FIXES = 1
# Tokens for the reply step: about 70 words of text plus the answer call's picks.
REPLY_TOKENS = 190
# Products and near misses per earlier part that the last run sees.
FINDINGS_SHOWN = 3

# What each research run starts from: the loop's own bookkeeping, reset.
_FRESH = {
    "final": None,
    "steps": 0,
    "corrections": 0,
    "repeats": 0,
    "nudged": False,
    "cut_retry": False,
    "done_calls": [],
    "queue": [],
    "job": None,
    "pending": None,
    "plan_note": None,
    "handoff": None,
    "code_only": False,
    "reply_limit": None,
}


class TeamState(AgentState, total=False):
    """The researcher's own state, plus what the team roles share."""

    history: list[dict]
    objectives: list[dict]
    path: str
    findings: dict
    bundle: dict | None
    pareto: list[dict]
    verdicts: list[dict]
    fixes_left: int
    picks: list[dict]
    first_calls: list[dict]
    chosen_calls: list[dict]
    search_order: list[int] | None
    writer_messages: list[dict]
    critic_note: str | None
    team_plan: dict | None
    stage: str
    part_index: int
    part_events_from: int
    seen_all: list[str]
    tools_all: list[dict]
    prefetch: list[str]
    asked: bool


def _cart_words(state) -> set[str]:
    """The words of the cart's products, which a cart-dependent objective must fit."""
    from .optimizer import _words

    words = set()
    for line in (state.get("cart") or {}).get("items", []):
        words |= _words(line.get("name"))
    return words


def tag(events, agent="researcher") -> list[dict]:
    """Events with the agent that wrote them; untagged ones are the researcher's."""
    return [event if event.get("agent") else event | {"agent": agent} for event in events or []]


def _note(state, agent, reason, started):
    event = {
        "name": "agent_step",
        "agent": agent,
        "reason": reason[:300],
        "duration_ms": round((perf_counter() - started) * 1000),
    }
    if state.get("started_at"):
        event["at"] = round((time() - state["started_at"]) * 1000)
    return [*tag(state.get("events")), event]


def _plan_call(plan) -> dict:
    shown = {"language": plan.get("language"), "objectives": [
        {k: v for k, v in part.items() if k != "id"} for part in plan.get("parts") or []
    ]}
    return {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "plan", "arguments": shown}}]}


def _calls_message(calls) -> dict:
    return {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": c["name"], "arguments": c["arguments"]}} for c in calls]}


class Team:
    """The conversation API (start, resume, get, cancel, trace) on the team graph."""

    def __init__(self, assistant, saver):
        self.assistant = assistant
        self.coordinator = assistant.coordinator
        self.fallback = assistant.fallback
        self.language = assistant.language
        # The same loop, compiled again without a saver of its own: as a
        # subgraph it checkpoints under the team's thread.
        self.research = assistant.builder.compile()
        graph = StateGraph(TeamState)
        graph.add_node("planner", self.planner)
        graph.add_node("dispatch", self.dispatch)
        graph.add_node("researcher", self.research)
        graph.add_node("collect", self.collect)
        graph.add_node("optimizer", self.optimizer)
        graph.add_node("critic", self.critic)
        graph.add_node("writer", self.writer)
        graph.add_edge(START, "planner")
        # A model that is not running hands the turn to the rule pipeline.
        graph.add_conditional_edges("planner", lambda s: END if s.get("handoff") else "dispatch", ["dispatch", END])
        # A planner question is the reply: there is nothing to research.
        graph.add_conditional_edges(
            "dispatch",
            lambda s: "writer" if s.get("asked") else ("optimizer" if s.get("stage") == "write" else "researcher"),
            ["researcher", "optimizer", "writer"],
        )
        # A turn the researcher handed to the rule pipeline has nothing to check.
        graph.add_conditional_edges("researcher", lambda s: END if s.get("handoff") else "collect", ["collect", END])
        # After a part, the next part; after the last run, the checks.
        graph.add_conditional_edges("collect", lambda s: "dispatch" if s.get("stage") == "search" else "optimizer", ["dispatch", "optimizer"])
        graph.add_edge("optimizer", "writer")
        # The writer's draft goes to the critic; a writer that needs more pages hands the turn to a research run.
        graph.add_conditional_edges("writer", lambda s: "researcher" if s.get("stage") == "compose" and s.get("final") is None else "critic", ["researcher", "critic"])
        # A failed check sends one fix back to the researcher; after it, the reply is accepted.
        graph.add_conditional_edges(
            "critic",
            lambda s: "researcher" if s.get("stage") == "fix" and s.get("final") is None else ("writer" if s.get("stage") == "rewrite" else END),
            ["researcher", "writer", END],
        )
        self.graph = graph.compile(checkpointer=saver)

    @property
    def model(self):
        """The researcher's model (one model serves the whole team for now)."""
        return self.assistant.model

    @model.setter
    def model(self, model):
        self.assistant.model = model

    # ---- roles -----------------------------------------------------------

    def planner(self, state):
        """One model call: the objectives of this message and the path."""
        started = perf_counter()
        try:
            update = plan_request(self.assistant, state)
        except ModelUnavailable as error:
            events = _event(state, "model_unavailable", str(error), started)
            return {"handoff": str(error), "events": tag(events, "planner")}
        return update | {
            "history": state.get("memory", []),
            "fixes_left": FIXES,
            "team_plan": update.get("plan"),
            "findings": {},
            "part_index": 0,
            "seen_all": [],
            "tools_all": [],
        }

    def dispatch(self, state):
        """Start the next run: a part's search, the reply, or the whole message."""
        started = perf_counter()
        plan = state.get("team_plan") or {}
        parts = plan.get("parts") or []
        if plan.get("question") and not parts:
            return self._ask(state, plan["question"], started)
        # The order is fixed at the first search, before any result can change it.
        order = state.get("search_order") if state.get("search_order") is not None else self._searchable(state, plan)
        if order:
            index = state.get("part_index", 0)
            if index < len(order):
                return self._search(state, plan, order, index, started) | {"search_order": order}
            # Every part searched: the optimizer weighs it all, then the writer writes.
            return {"stage": "write", "events": _note(state, "dispatch", f"{len(order)} parts searched: to the optimizer, then the writer", started)}
        return self._single(state, plan, started)

    @staticmethod
    def _searchable(state, plan) -> list[int]:
        """The objectives whose research starts from the plan in code: each find
        objective with category words."""
        return [
            i for i, part in enumerate(plan.get("parts") or [])
            if any(c["name"] in {"search_products", "open_category"} for c in opening_calls({"parts": [part]}, state))
        ]
    def _single(self, state, plan, started):
        """The fast path: one research run on the whole message."""
        request = TurnRequest.model_validate(state["request"])
        messages = [{"role": "user", "content": request.message}]
        if state.get("team_plan") is not None and not plan.get("parts"):
            # The planner found nothing to search or do and wrote no question:
            # the researcher asks it, in one answer step.
            messages += [
                _plan_call({"objectives": []}),
                {"role": "tool", "tool_name": "plan", "content": "The plan has no objective: the message asks for nothing to find or do yet. "
                 "Ask the shopper, through answer, one short question about what they want. Do not search."},
            ]
        if plan.get("parts"):
            # The research steps see the plan as if they had written it, so
            # the first of them starts from the planner's cached prompt.
            messages += [_plan_call(plan), {"role": "tool", "tool_name": "plan", "content": plan_note(plan, state.get("locale") or "en")}]
        queue = list(state.get("first_calls") or [])
        if queue:
            # The research calls chosen at the planner step run first, as if
            # the research loop's first step had chosen them.
            messages.append(_calls_message(queue))
        return {
            "messages": messages,
            "queue": queue,
            "stage": "single",
            "part_events_from": len(state.get("events") or []),
            "events": _note(state, "dispatch", f"fast path: {len(plan.get('parts') or [])} objectives", started),
        }

    def _search(self, state, plan, order, index, started):
        """One objective's research, run in code from the plan: its cart read when
        it depends on the cart, then its search with its must-haves and budget.
        No model step: what it finds goes to the optimizer and the reply."""
        parts = plan["parts"]
        number = order[index]
        part = parts[number]
        alone = {"language": plan.get("language"), "parts": [part]}
        calls = opening_calls(alone, state)
        if index == 0 and any(c["name"] == "read_cart" for c in state.get("chosen_calls") or []):
            # A cart read the model chose at the planner step runs first.
            calls = [{"name": "read_cart", "arguments": {}}, *(c for c in calls if c["name"] != "read_cart")]
        following = order[index + 1] if index + 1 < len(order) else None
        update = dict(_FRESH) | {
            "plan": alone,
            "messages": [
                {"role": "user", "content": f"Part {number + 1} of the shopper's request: {part['need']}"},
                _calls_message(calls),
            ],
            "queue": calls,
            "queue_origin": "plan",
            "code_only": True,
            "turn_seen": [],
            "tools": [],
            "memory": state.get("history", []),
            "stage": "search",
            "prefetch": self._next_pages(state, plan, following) if following is not None else [],
            "part_events_from": len(state.get("events") or []) + 1,
        }
        update["context"] = self.assistant._context(state | update)
        update["events"] = _note(state, "dispatch", f"part {number + 1} of {len(parts)}: search for {part['need']}", started)
        return update

    def _next_pages(self, state, plan, index) -> list[str]:
        """An objective's first search, for the browser to load ahead."""
        parts = plan["parts"]
        if index is None or index >= len(parts):
            return []
        urls = []
        for call in opening_calls({"parts": [parts[index]]}, state):
            if call["name"] in {"search_products", "open_category"}:
                target = self.assistant._target(state, call["name"], call["arguments"])
                if not isinstance(target, str):
                    urls.append(target[0])
        return urls[:2]

    def _compose(self, state, plan, started):
        """The reply: one research run that sees every part's findings and the
        optimizer's picks before it writes, and may still research more."""
        request = TurnRequest.model_validate(state["request"])
        language = ({"fr": "French", "ar": "Arabic"}).get(state.get("locale") or "en", "English")
        note = "\n".join([
            f"Plan saved. {plan_summary(plan)}.",
            *self._picks_lines(state, plan),
            "Write the reply with answer, tersely: one short sentence per product asked for, naming what it is in plain words (never \"Part 1\" or \"part 2\": the shopper never saw the plan), with the pick above, its full name, its price and one reason "
            "(when none meets every must-have, say so and name the closest with what it lacks), then at most one alternative with its price. "
            "Research more only if a part found nothing. For parts that are not about finding a product (the cart, a "
            f"question), use the tools as the shopper asked. At most 70 words in all, no other text, in {language}; pass your picks per part.",
        ])
        update = dict(_FRESH) | {
            "plan": plan,
            "messages": [
                {"role": "user", "content": request.message},
                _plan_call(plan),
                {"role": "tool", "tool_name": "plan", "content": note},
            ],
            "code_only": False,
            "turn_seen": list(state.get("seen_all") or []),
            "tools": [],
            "memory": state.get("history", []),
            "stage": "compose",
            # Writing is the slow part at 25 W: the reply step is capped near 70 words.
            "reply_limit": REPLY_TOKENS,
            "prefetch": [],
            "part_events_from": len(state.get("events") or []) + 1,
        }
        update["context"] = self.assistant._context(state | update)
        update["events"] = _note(state, "dispatch", f"reply from {len(plan['parts'])} parts' findings and the optimizer's picks", started)
        return update

    @staticmethod
    def _picks_lines(state, plan) -> list[str]:
        """Each part's findings as the optimizer ranks them, for the reply."""
        parts = plan["parts"]
        findings = state.get("findings") or {}
        result = optimize(parts, {p["id"]: (findings.get(p["id"]) or {}).get("rows") or [] for p in parts}, plan.get("total_budget_tnd"), _cart_words(state))
        lines = ["What the store showed for each part, checked against its must-haves (best first):"]

        def item(c):
            text = f"{c['id']}: {c['title']}" + (f", {c['price'] // 1000} DT" if c.get("price") else "")
            return text + (f", lacks {', '.join(c['misses'])}" if c["misses"] else "")

        for number, part in enumerate(parts, 1):
            chosen = result["parts"][part["id"]]
            label = part_line(number, part)
            if not chosen["pick"]:
                found = findings.get(part["id"])
                lines.append(f"{label}: " + ("nothing found yet." if found is not None else "not searched yet."))
                continue
            head = "pick" if not chosen["pick"]["misses"] else "none meets every must-have; closest"
            lines.append(f"{label}: {head} {item(chosen['pick'])}" + (
                "; also " + "; ".join(item(c) for c in chosen["alternatives"]) if chosen["alternatives"] else ""
            ))
        if result.get("total") and len(parts) > 1 and plan.get("total_budget_tnd"):
            lines.append(f"These picks together: {result['total'] // 1000} DT" + ("" if result["feasible"] else " (over the budget or missing a must-have)"))
        return lines
    def collect(self, state):
        """Keep what a research run found; pick the next step."""
        started = perf_counter()
        stage = state.get("stage")
        plan = state.get("team_plan") or {}
        final = state.get("final") or {}
        frm = state.get("part_events_from") or 0
        events = tag(state.get("events"))
        update = {
            "seen_all": list(dict.fromkeys([*(state.get("seen_all") or []), *(state.get("turn_seen") or [])])),
            "tools_all": [*(state.get("tools_all") or []), *(state.get("tools") or [])][-60:],
        }
        if stage == "search":
            index = state.get("part_index", 0)
            part = plan["parts"][state["search_order"][index]]
            # The part's research events name their objective.
            events = [e if i < frm or e.get("objective") else e | {"objective": part["id"]} for i, e in enumerate(events)]
            findings = dict(state.get("findings") or {})
            findings[part["id"]] = self._finding(state, part, final)
            update |= {"findings": findings, "part_index": index + 1}
            if final.get("source") == "stopped":
                # Stopped mid-turn: no further part.
                update["stage"] = "stopped"
        else:
            findings = dict(state.get("findings") or {})
            if stage == "single" and len(plan.get("parts") or []) == 1:
                findings[plan["parts"][0]["id"]] = self._finding(state, plan["parts"][0], final)
            update["findings"] = findings
        update["events"] = _note(state | {"events": events}, "collect", f"{stage}: kept {len(state.get('turn_seen') or [])} products", started)
        return update

    def _finding(self, state, part, final, earlier=frozenset()) -> dict:
        """One research run's evidence: products with read prices, stock and specs, near misses, the note."""
        products = state.get("products") or {}
        seen = [key for key in state.get("turn_seen") or [] if key in products and key not in earlier]
        near, kept = [], set()
        for tool in state.get("tools") or []:
            result = tool.get("result") if isinstance(tool.get("result"), dict) else {}
            for row in result.get("closest") or []:
                if row.get("id") not in kept:
                    kept.add(row.get("id"))
                    near.append({k: row.get(k) for k in ("id", "title", "listed_price", "misses")})
        return {
            "need": part["need"] if part else None,
            "note": final.get("message"),
            "source": final.get("source"),
            "picks": [i for pick in final.get("picks") or [] for i in pick.get("product_ids", [])],
            "products": [
                {
                    "id": key,
                    "title": products[key].get("title"),
                    "price": products[key].get("price") or products[key].get("listed_price"),
                    "stock": products[key].get("stock"),
                    "read": bool(products[key].get("read")),
                }
                for key in seen
            ],
            "near": near,
            "rows": self._rows(state, earlier),
            "steps": state.get("steps", 0),
        }

    @staticmethod
    def _rows(state, earlier=frozenset()) -> list[dict]:
        """The products one research run found, as the optimizer weighs them: title,
        price (read if the page was opened), listing summary and page specs."""
        rows = {}
        for tool in state.get("tools") or []:
            result = tool.get("result") if isinstance(tool.get("result"), dict) else {}
            for row in [*(result.get("results") or []), *(result.get("matches") or []), *(result.get("closest") or [])]:
                if row.get("id") and row["id"] not in earlier:
                    item = rows.setdefault(row["id"], {"id": row["id"]})
                    item.setdefault("title", row.get("title"))
                    item.setdefault("price", row.get("listed_price"))
                    item["summary"] = " ".join(filter(None, [item.get("summary"), row.get("summary")]))
            if tool.get("name") == "open_product" and result.get("id") and result["id"] not in earlier:
                item = rows.setdefault(result["id"], {"id": result["id"]})
                item["title"] = result.get("title") or item.get("title")
                if result.get("price") and result["price"] != "not shown":
                    item["price"] = result["price"]
                item["summary"] = " ".join(filter(None, [item.get("summary"), *(result.get("specs") or [])]))
                item["read"] = True
        return list(rows.values())

    def _ask(self, state, question, started):
        """The planner found nothing to search without an answer: ask it."""
        request = TurnRequest.model_validate(state["request"])
        memory = [
            *state.get("memory", []),
            {"role": "user", "content": request.message},
            {"role": "assistant", "content": question},
        ][-2 * MEMORY_TURNS:]
        return {
            "final": {"message": question, "picks": [], "product_ids": [], "source": "model"},
            "reply": question,
            "asked": True,
            "view": None,
            "answer": {"language": state.get("locale") or "en", "decision": None, "cards": [], "source": "model"},
            "memory": memory,
            "events": _note(state, "dispatch", "the planner asked a question: nothing to search yet", started),
        }

    def optimizer(self, state):
        """The exact best set from every part's findings (no model call)."""
        started = perf_counter()
        plan = state.get("team_plan") or {}
        parts = plan.get("parts") or []
        findings = state.get("findings") or {}
        if not parts or state.get("asked") or not any(findings.get(p["id"], {}).get("rows") for p in parts):
            return {"bundle": None, "pareto": {}, "events": _note(state, "optimizer", "nothing to weigh", started)}
        result = optimize(parts, {p["id"]: findings.get(p["id"], {}).get("rows") or [] for p in parts}, plan.get("total_budget_tnd"), _cart_words(state))
        picks = []
        for number, part in enumerate(parts, 1):
            chosen = result["parts"][part["id"]]
            if chosen["pick"]:
                ids = [chosen["pick"]["id"], *(a["id"] for a in chosen["alternatives"])]
                picks.append({"part": number, "product_ids": ids, "status": "closest" if chosen["pick"]["misses"] else "matches"})
        event = _note(state, "optimizer", describe(result), started)
        event[-1]["detail"] = {"bundle": {k: v["pick"]["id"] if v["pick"] else None for k, v in result["parts"].items()},
                               "total": result["total"], "feasible": result["feasible"],
                               "pareto": {k: v["pareto"] for k, v in result["parts"].items()},
                               "weighed": {k: v["weighed"] for k, v in result["parts"].items()},
                               "needs": {k: v["need"] for k, v in result["parts"].items()}}
        return {
            "bundle": result,
            "pareto": {k: v["pareto"] for k, v in result["parts"].items()},
            "picks": picks,
            "events": event,
        }

    def critic(self, state):
        """Code checks and at most one model check; one fix back to the researcher."""
        plan = state.get("team_plan") or state.get("plan") or {}
        fixes = state.get("fixes_left", 0)
        verdict = review(self.assistant, state, plan, state.get("bundle") or {"parts": {}}, allow_model=fixes > 0)
        events = tag(verdict["events"], "critic")
        record = {"problems": verdict["problems"], "model": verdict["model"], "fixed": False}
        if not verdict["problems"] or fixes <= 0 or state.get("stage") == "stopped":
            return {"verdicts": [*(state.get("verdicts") or []), record], "events": events}
        # One fix. A reply the writer wrote goes back to the writer; one a research run
        # wrote goes back to that run, which can still read pages.
        reply = state.get("reply") or ""
        note = (
            "(Critic check before sending: " + "; ".join(verdict["problems"]) + ". Send the corrected reply with answer: "
            "name the products above, state only what the pages show (when a page does not list a spec, say that the "
            "page does not list it), and keep at most 90 words.)"
        )
        record["fixed"] = True
        if state.get("stage") == "written":
            return {"stage": "rewrite", "critic_note": note, "fixes_left": fixes - 1,
                    "verdicts": [*(state.get("verdicts") or []), record], "events": events}
        return dict(_FRESH) | {
            "messages": [*(state.get("messages") or []), {"role": "assistant", "content": reply}, {"role": "user", "content": note}],
            "plan": plan,
            "turn_seen": list(dict.fromkeys([*(state.get("seen_all") or []), *(state.get("turn_seen") or [])])),
            # The fix continues the same research: what it did (a cart change included) still counts.
            "tools": list(state.get("tools") or []),
            "memory": state.get("history", []),
            "stage": "fix",
            "fixes_left": fixes - 1,
            "prefetch": [],
            "part_events_from": len(events),
            "verdicts": [*(state.get("verdicts") or []), record],
            "events": events,
        }

    def writer(self, state):
        """The reply: written here from the optimizer's picks (or rewritten after
        a critic note); a reply a research run already wrote passes through."""
        started = perf_counter()
        stage = state.get("stage")
        if stage not in {"write", "rewrite"}:
            return {"events": _note(state, "writer", "the research run's reply, as written", started)}
        plan = state.get("team_plan") or {}
        request = TurnRequest.model_validate(state["request"])
        if stage == "write":
            language = ({"fr": "French", "ar": "Arabic"}).get(state.get("locale") or "en", "English")
            note = "\n".join([
                f"Plan saved. {plan_summary(plan)}.",
                *self._picks_lines(state, plan),
                "Write the reply with answer, tersely: one short sentence per product asked for, naming what it is in plain words (never \"Part 1\" or \"part 2\": the shopper never saw the plan), with the pick above, its full name, its price and one reason "
                "(when none meets every must-have, say so and name the closest with what it lacks), then at most one alternative "
                "with its price. Call another tool only if a part found nothing. At most 70 words in all, no other text, in "
                f"{language}; pass your picks per part.",
            ])
            conversation = [{"role": "user", "content": request.message}, _plan_call(plan), {"role": "tool", "tool_name": "plan", "content": note}]
        else:
            conversation = [*(state.get("writer_messages") or []), {"role": "assistant", "content": state.get("reply") or ""},
                            {"role": "user", "content": state.get("critic_note") or ""}]
        drafting = dict(_FRESH) | state | {
            "messages": conversation,
            "plan": plan,
            "turn_seen": list(state.get("seen_all") or []),
            # Each part's pick and alternatives: the card a part's pick gets when the wording names none of them.
            "required_cards": [p.get("product_ids") or [] for p in state.get("picks") or []],
            "memory": state.get("history", []),
            "reply_limit": REPLY_TOKENS,
            "corrections": 0,
            "steps": 0,
            "final": None,
        }
        drafting["context"] = self.assistant._context(drafting)
        before = len(state.get("events") or [])
        outcome = write(self.assistant, drafting)
        events = tag(outcome.get("events") or state.get("events"), "writer")
        if outcome.get("research"):
            # The model asked for pages: a research run writes this reply.
            return self._compose(state | {"events": events}, plan, started)
        events = [*tag(events[:before]), *(e if e.get("agent") else e | {"agent": "writer"} for e in events[before:])]
        return {key: value for key, value in outcome.items() if key not in {"messages", "events"}} | {
            "writer_messages": outcome["messages"],
            "plan": plan,
            # The reply was written and checked against every part's products: the turn's state says so.
            "turn_seen": drafting["turn_seen"],
            "stage": "written",
            "events": _note(state | {"events": events}, "writer", f"reply written from {len(plan.get('parts') or [])} parts", started),
        }
    # ---- state -----------------------------------------------------------

    @staticmethod
    def config(turn_id):
        return {"configurable": {"thread_id": "team-" + turn_id}, "recursion_limit": 2000}

    def owns(self, turn_id) -> bool:
        return bool(self.graph.get_state(self.config(turn_id)).values)

    def _snapshots(self, turn_id) -> tuple[StateSnapshot, StateSnapshot | None]:
        """The team's state, and the researcher's while it is paused inside it."""
        snapshot = self.graph.get_state(self.config(turn_id), subgraphs=True)
        for task in snapshot.tasks:
            if task.name == "researcher" and isinstance(task.state, StateSnapshot) and task.state.values:
                return snapshot, task.state
        return snapshot, None

    def values(self, turn_id) -> dict:
        snapshot, research = self._snapshots(turn_id)
        return (research or snapshot).values

    def _allowed_amounts(self, state):
        return self.assistant._allowed_amounts(state)

    def _carry(self, request: TurnRequest) -> dict:
        prior = request.prior_turn_id
        if not prior:
            return {}
        if self.owns(prior):
            return carried_from(self.graph.get_state(self.config(prior)).values)
        # A chat that began before the team graph.
        return self.assistant._carry(request)

    def view(self, turn_id):
        result = self.assistant.view(turn_id, self.values(turn_id))
        result["events"] = tag(result.get("events"))
        return result

    # ---- API -------------------------------------------------------------

    def start(self, request: TurnRequest, *, legacy=False):
        if legacy or (self.fallback and not self.model.ready()):
            return self.assistant.start(request, legacy=legacy)
        from uuid import uuid4

        turn_id = uuid4().hex
        state = self.assistant.initial_state(request, self._carry(request))
        state["events"] = tag(state["events"], "team")
        result = self.graph.invoke(state, self.config(turn_id))
        if result.get("handoff") and self.fallback:
            return self.fallback.start(request)
        return self.view(turn_id)

    def resume(self, turn_id, provided: TurnResult):
        if not self.owns(turn_id):
            return self.assistant.resume(turn_id, provided)
        values = self.values(turn_id)
        if not values.get("pending"):
            return self.view(turn_id)
        if values["pending"] != provided.kind:
            raise ValueError("This turn is awaiting a different action.")
        if provided.kind == "case":
            child = values["child_case_id"]
            if provided.case_id and provided.case_id != child:
                raise ValueError("This result refers to a different page read.")
            if self.coordinator.get(child).pending:
                raise ValueError("This page read is still running.")
        self.graph.invoke(Command(resume=provided.model_dump(mode="json")), self.config(turn_id))
        return self.view(turn_id)

    def get(self, turn_id):
        if not self.owns(turn_id):
            return self.assistant.get(turn_id)
        return self.view(turn_id)

    def cancel(self, turn_id):
        """Stop a turn: cancel its page read and close it with a short reply."""
        if not self.owns(turn_id):
            return self.assistant.cancel(turn_id)
        _, research = self._snapshots(turn_id)
        if research is None or not research.values.get("pending"):
            return self.view(turn_id)
        state = research.values
        child = state.get("child_case_id")
        if state["pending"] == "case" and child:
            try:
                self.coordinator.cancel(child)
            except KeyError:
                pass
        stopped = {
            "message": "Arrêté." if state.get("locale") == "fr" else "Stopped.",
            "product_ids": [],
            "source": "stopped",
        }
        # Written into the researcher as if its model step had produced it, so
        # its own edge takes it to finish, and the team carries on from there.
        self.graph.update_state(
            research.config,
            {"pending": None, "job": None, "queue": [], "final": stopped},
            as_node="think",
        )
        self.graph.invoke(None, self.config(turn_id))
        return self.view(turn_id)

    def trace(self, turn_id):
        if not self.owns(turn_id):
            return self.assistant.trace(turn_id)
        config = self.config(turn_id)
        team = graph_trace(self.graph, config)
        topology = self.research.get_graph()
        # Each research run (the whole message, or a part) saved
        # its steps under its own namespace; they go in after the team step
        # that started them, in order.
        runs = [graph_trace(self.graph, c, topology=topology) for c in self._research_configs(turn_id)]
        steps = []
        for step in team["steps"]:
            node = step["nodes"][0] if step["nodes"] else "__end__"
            steps.append(step | {"agent": node if node in AGENTS else "team"})
            if node == "researcher" and runs:
                steps.extend(s | {"agent": "researcher"} for s in runs.pop(0)["steps"])
        research = {"nodes": list(topology.nodes), "edges": [
            {"source": e.source, "target": e.target, "conditional": e.conditional} for e in topology.edges
        ]}
        snapshot, sub = self._snapshots(turn_id)
        state = (sub or snapshot).values
        return {
            # The flow graph draws the researcher's loop; the team's own graph rides along.
            "nodes": research["nodes"] or team["nodes"],
            "edges": research["edges"] or team["edges"],
            "team": {"nodes": team["nodes"], "edges": team["edges"], "path": snapshot.values.get("path"), "findings": snapshot.values.get("findings")},
            "steps": steps,
            "message": (snapshot.values.get("request") or {}).get("message"),
            "build": BUILD,
            "plan": state.get("plan"),
            "timeline": tag(state.get("events", [])),
            "tools": self._all_tools(turn_id) or state.get("tools", []),
        } | ({"catalog": self.coordinator.trace(state["child_case_id"])} if state.get("child_case_id") else {})

    def _all_tools(self, turn_id) -> list[dict]:
        """Every research run's tool results in run order, as the timeline lists their events."""
        tools = []
        for config in self._research_configs(turn_id):
            try:
                run = self.graph.get_state(config).values.get("tools") or []
            except Exception:  # a namespace the saver no longer holds
                continue
            # A run that starts from the tools before it adds only what follows them.
            tools += run[len(tools):] if run[:len(tools)] == tools else run
        return tools

    def _research_configs(self, turn_id) -> list[dict]:
        """The checkpoint namespaces of this turn's research runs, oldest first."""
        config = self.config(turn_id)
        thread = config["configurable"]["thread_id"]
        ids = []
        for snapshot in reversed(list(self.graph.get_state_history(config))):
            for task in snapshot.tasks:
                if task.name == "researcher" and task.id not in ids:
                    ids.append(task.id)
        return [{"configurable": {"thread_id": thread, "checkpoint_ns": f"researcher:{i}"}} for i in ids]
