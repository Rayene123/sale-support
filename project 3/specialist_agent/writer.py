"""The Writer: the reply, written from the optimizer's picks and the findings.

The team's reply step, as a node of its own: the model call that used to
end the last research run. It sees each part's findings as the optimizer
ranked them (the pick, what it lacks, the alternatives, the total) and writes
one short reply under the same answer check as before (every part answered,
prices read or exact sums of read prices, the shopper's language, no ids,
nothing announced and not done). Cards, links and photos come from the
assistant's own finish step. After a Critic note it rewrites once, from the
same conversation. When the model asks for more pages instead of writing,
the turn goes back to a research run that writes the reply itself.
"""

import inspect
from time import perf_counter

from .agent_model import ModelUnavailable
from .assistant import TOOLS, _event

# The calls that need a page read: the Writer cannot make them itself.
RESEARCH = {"search_products", "open_category", "open_product", "read_cart", "add_to_cart", "remove_from_cart"}


def _ask(model, messages, limit):
    if limit and "limit" in inspect.signature(model.chat).parameters:
        return model.chat(messages, TOOLS, limit=limit)
    return model.chat(messages, TOOLS)


def write(assistant, state) -> dict:
    """The reply for `state` (its `messages` are the Writer's conversation).

    Returns the state update: `final` and the finish step's reply, cards and
    memory; or `research`, the calls the model asked for instead of writing.
    At most two model calls: the draft, and one correction the answer check
    asks for (or one shorter rewrite of a draft cut off by the token cap).
    """
    started = perf_counter()
    state = dict(state)
    for attempt in range(2):
        state["steps"] = state.get("steps", 0) + 1
        try:
            result = _ask(assistant.model, assistant._messages(state), state.get("reply_limit"))
        except ModelUnavailable as error:
            final = {"message": assistant._summary(state, str(error)), "product_ids": assistant._read_ids(state), "source": "summary"}
            return _finished(assistant, state, final, _event(state, "model_unavailable", str(error), started))
        if result.get("stopped") == "length":
            if attempt == 0:
                state["messages"] = [*state["messages"], {"role": "user", "content": "(Writer note: your reply was cut off. Write it again, shorter, covering every part.)"}]
                state["events"] = _event(state, "model_cut_off", "asked for a shorter reply", started)
                continue
            final = {"message": assistant._summary(state, None), "product_ids": assistant._read_ids(state), "source": "summary after a cut-off reply"}
            return _finished(assistant, state, final, _event(state, "model_cut_off", "sent a summary instead", started))
        _, calls, _ = assistant._split_plan(result["tool_calls"])
        answer = next((call for call in calls if call["name"] == "answer"), None)
        if answer is None:
            research = [call for call in calls if call["name"] in RESEARCH]
            if research:
                return {"research": research, "events": _event(state, "writer_needs_pages", ", ".join(c["name"] for c in research), started)}
            text = result.get("content") or assistant._summary(state, "the model returned an empty reply")
            answer = {"name": "answer", "arguments": {"message": text}}
        gated = assistant._gate(state, answer, result, state["steps"], started)
        state |= gated
        if gated.get("final"):
            return _finished(assistant, state, gated["final"], state["events"])
    final = {"message": assistant._summary(state, None), "product_ids": assistant._read_ids(state), "source": "summary"}
    return _finished(assistant, state, final, state["events"])


def _finished(assistant, state, final, events) -> dict:
    """The finish step's reply, cards and memory for a final answer."""
    state = state | {"final": final, "events": events}
    return {"final": final, "messages": state["messages"], "steps": state.get("steps", 0)} | assistant.finish(state)
