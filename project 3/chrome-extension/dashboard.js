// The technical view's data, read from a turn's recorded trace: timeline
// bars, the flow graph's edge counts and node times, the checkpoints the
// scrubber walks, the inspector's facts and the decision tree. Pure data, so
// it is tested without a browser. Nothing here is invented: when an older
// trace lacks a field, the view says what it estimated.

const TIMING = /\((\d+(?:\.\d+)?) s(?:: prompt (\d+) tok in (\d+(?:\.\d+)?) s, reply (\d+) tok in (\d+(?:\.\d+)?) s)?/;
const ANSWER_TIMING = /, (\d+(?:\.\d+)?) s(?:: prompt (\d+) tok in (\d+(?:\.\d+)?) s, reply (\d+) tok in (\d+(?:\.\d+)?) s)?/;
const ABSORB = new Set(["page_read", "listing_reported", "product_read", "cart_read", "cart_changed", "cart_failed", "tool_repeated"]);
export const LANES = ["Model", "Browser", "Tools", "Answer check"];
export const NODES = ["__start__", "think", "act", "collect", "finish", "__end__"];

/** Tokens and seconds of a model step: from its recorded detail, else its reason text. */
export function modelUsage(event) {
  const tokens = event?.detail?.tokens;
  if (tokens) {
    return { promptTokens: tokens.prompt_tokens ?? null, replyTokens: tokens.reply_tokens ?? null, promptS: tokens.prompt_s ?? null, replyS: tokens.reply_s ?? null };
  }
  const match = String(event?.reason || "").match(event?.name === "model_answered" ? ANSWER_TIMING : TIMING);
  if (!match) return null;
  return {
    seconds: Number(match[1]),
    promptTokens: match[2] ? Number(match[2]) : null,
    promptS: match[3] ? Number(match[3]) : null,
    replyTokens: match[4] ? Number(match[4]) : null,
    replyS: match[5] ? Number(match[5]) : null,
  };
}

/** The tool names a model step called. */
function callNames(event) {
  if (event.detail?.calls) return event.detail.calls.map(call => call.name);
  if (event.name === "model_answered") return ["answer"];
  if (event.name === "model_planned") return ["plan"];
  return String(event.reason).replace(/\s*\(.*$/, "").split(", ");
}

/** The query or page a tool event read, in plain words. */
export function toolTarget(event) {
  const call = event?.detail?.call;
  if (call?.arguments?.query) return { tool: call.name, query: call.arguments.query, require: call.arguments.require || [] };
  const [tool, path = ""] = String(event?.reason || "").split(" → ");
  try {
    const url = new URL(path.trim(), "https://www.tunisianet.com.tn");
    const query = url.searchParams.get("s");
    return { tool: call?.name || tool.split(" ")[0], query: query || null, page: query ? null : url.pathname, require: call?.arguments?.require || [] };
  } catch {
    return { tool: call?.name || tool, query: null, require: [] };
  }
}

/**
 * When each event ended, in ms from the turn's start. Recorded `at` values
 * are used as they are; older traces are laid end to end by duration and
 * flagged as estimated.
 */
export function eventTimes(events) {
  const recorded = events.length > 1 && events.slice(1).every(event => typeof event.at === "number");
  let clock = 0;
  const times = events.map((event, index) => {
    if (recorded) return index === 0 ? 0 : event.at;
    clock += event.duration_ms || 0;
    return clock;
  });
  return { times, estimated: !recorded };
}

/** Bars for the profiler: one per step, on its lane, as long as it took. */
export function timelineBars(trace) {
  const events = trace?.timeline || [];
  const { times, estimated } = eventTimes(events);
  const bars = [];
  let lastModel = null;
  events.forEach((event, index) => {
    const end = times[index];
    const duration = event.duration_ms || 0;
    const base = { index, event: event.name, end };
    if (/^model_(planned|chose|answered)$/.test(event.name)) {
      const usage = modelUsage(event);
      // A plan and the call it rode on are one model step: one bar.
      if (lastModel && lastModel.end === end && lastModel.duration === duration) {
        lastModel.indexes.push(index);
        // The bar is named after the calls the step made, with its plan.
        if (event.name === "model_chose") lastModel.label = callNames(event).join(", ") + " + plan";
        return;
      }
      const calls = callNames(event);
      lastModel = { ...base, lane: "Model", start: end - duration, duration, label: calls.join(", ") || event.name.replace("model_", ""), usage, indexes: [index] };
      bars.push(lastModel);
    } else if (event.name === "tool") {
      // The browser works from this call until the result is absorbed.
      const next = events.findIndex((later, j) => j > index && ABSORB.has(later.name));
      const until = next >= 0 ? times[next] - (events[next].duration_ms || 0) : end;
      bars.push({ ...base, lane: "Browser", start: end, end: Math.max(end, until), duration: Math.max(0, until - end), label: toolTarget(event).query || toolTarget(event).tool || "page", indexes: [index] });
    } else if (ABSORB.has(event.name)) {
      bars.push({ ...base, lane: "Tools", start: end - duration, duration, label: event.name.replace("_", " "), indexes: [index] });
    } else if (event.name === "answer_check_failed") {
      bars.push({ ...base, lane: "Answer check", start: end - duration, duration, label: "sent back", failed: true, indexes: [index] });
    } else if (event.name === "replied") {
      bars.push({ ...base, lane: "Answer check", start: end, duration: 0, label: "reply sent", indexes: [index] });
    }
  });
  const total = Math.max(1, ...times, ...bars.map(bar => bar.end));
  return { bars, total, estimated };
}

/** Where page loads ran while the model was also working (prefetching). */
export function overlaps(bars) {
  const model = bars.filter(bar => bar.lane === "Model");
  const spans = [];
  for (const page of bars.filter(bar => bar.lane === "Browser")) {
    for (const step of model) {
      const start = Math.max(page.start, step.start);
      const end = Math.min(page.end, step.end);
      if (end > start) spans.push({ start, end });
    }
  }
  return spans;
}

/** How often the run moved along each edge, from the saved checkpoints. */
export function edgeCounts(trace) {
  const steps = trace?.steps || [];
  const counts = {};
  const add = (source, target) => {
    const key = source + ">" + target;
    counts[key] = (counts[key] || 0) + 1;
  };
  let previous = "__start__";
  for (const step of steps) {
    const node = (step.nodes || [])[0];
    if (!node || node === previous && node === "__start__") continue;
    if (previous !== node || ["think", "act", "collect"].includes(node)) add(previous, node);
    previous = node;
  }
  return counts;
}

/** Time spent per graph node: model time on think, tool code on act, page loads on collect. */
export function nodeTimes(trace) {
  const { bars } = timelineBars(trace);
  const sum = lane => bars.filter(bar => bar.lane === lane).reduce((total, bar) => total + bar.duration, 0);
  return { think: sum("Model"), act: sum("Tools"), collect: sum("Browser"), finish: sum("Answer check") };
}

/**
 * The checkpoints the scrubber walks: each saved LangGraph state, the node it
 * runs next, the event it had just recorded, and what it changed.
 */
export function checkpoints(trace) {
  const events = trace?.timeline || [];
  const { times } = eventTimes(events);
  let cursor = 0;
  return (trace?.steps || []).map((step, index) => {
    let eventIndex = typeof step.event_count === "number" ? step.event_count - 1 : -1;
    if (eventIndex < 0 && step.event) {
      // Older traces: the next event with this name and reason.
      const found = events.findIndex((event, j) => j >= cursor && event.name === step.event && event.reason === step.reason);
      eventIndex = found >= 0 ? found : cursor;
    }
    cursor = Math.max(cursor, eventIndex);
    return {
      index,
      node: (step.nodes || [])[0] || "__end__",
      eventIndex: Math.max(0, Math.min(eventIndex, events.length - 1)),
      time: times[Math.max(0, Math.min(eventIndex, times.length - 1))] || 0,
      changes: step.changes || [],
    };
  });
}

/** Search results recorded for listing events, in order. */
function listingResults(trace) {
  return (trace?.tools || []).filter(tool => ["search_products", "open_category"].includes(tool.name) && tool.result && !tool.result.error && !tool.result.note?.startsWith("You already"));
}

function rowsOf(result) {
  return [...(result?.results || []), ...(result?.matches || [])];
}

/** What the inspector shows for one event, as label/value pairs and lists. */
export function inspect(trace, index) {
  const events = trace?.timeline || [];
  const event = events[index];
  if (!event) return null;
  const view = { title: event.name.replaceAll("_", " "), facts: [], lists: [] };
  const usage = /^model_/.test(event.name) ? modelUsage(event) : null;
  if (event.duration_ms != null) view.facts.push(["Time", (event.duration_ms / 1000).toFixed(2) + " s"]);
  if (usage?.promptTokens != null) view.facts.push(["Tokens read", usage.promptTokens + (usage.promptS != null ? " in " + usage.promptS.toFixed(1) + " s" : "")]);
  if (usage?.replyTokens != null) view.facts.push(["Tokens written", usage.replyTokens + (usage.replyS != null ? " in " + usage.replyS.toFixed(1) + " s" : "")]);
  if (event.detail?.model) view.facts.push(["Model", event.detail.model]);
  if (event.name === "model_chose" || event.name === "model_planned") {
    view.title = event.name === "model_planned" ? "Model step · plan" : "Model step";
    // A plan recorded before 0.10.1 has no calls of its own: its plan is shown instead.
    const calls = event.detail?.calls || (event.name === "model_chose" ? callNames(event).map(name => ({ name, arguments: null })) : []);
    if (calls.length) view.lists.push({ title: "Tool calls", items: calls.map(call => call.name + (call.arguments ? " " + JSON.stringify(call.arguments) : "")), code: true });
    const plan = event.detail?.plan || (event.name === "model_planned" ? trace.plan : null);
    if (plan?.parts?.length) view.lists.push({ title: "Plan", items: plan.parts.map((part, n) => `${n + 1}. ${part.need}${part.must?.length ? " (must: " + part.must.join(", ") + ")" : ""}`) });
  } else if (event.name === "model_answered") {
    view.title = "Model step · answer";
    const picks = event.detail?.picks || [];
    if (picks.length) view.lists.push({ title: "Picks", items: picks.map(pick => `part ${pick.part}: ${(pick.product_ids || []).join(", ") || "none"}${pick.status ? " (" + pick.status + ")" : ""}`), code: true });
  } else if (event.name === "tool") {
    const target = toolTarget(event);
    view.title = "Tool · " + (target.tool || "call");
    if (target.query) view.facts.push(["Query", target.query]);
    if (target.page) view.facts.push(["Page", target.page]);
    if (target.require?.length) view.facts.push(["Must match", target.require.join(", ")]);
    if (event.detail?.call?.arguments) view.lists.push({ title: "Arguments", items: [JSON.stringify(event.detail.call.arguments)], code: true });
  } else if (event.name === "listing_reported") {
    const position = events.slice(0, index + 1).filter(item => item.name === "listing_reported").length - 1;
    const result = listingResults(trace)[position]?.result || {};
    view.title = "Search result";
    if (result.searched_for || result.page) view.facts.push(["Searched", result.searched_for || result.page]);
    if (result.pages_read != null) view.facts.push(["Pages read", String(result.pages_read)]);
    if (result.require?.length) view.facts.push(["Must match", result.require.join(", ")]);
    if (result.tried?.length) view.lists.push({ title: "Tried first", items: result.tried });
    const kept = rowsOf(result);
    view.lists.push({ title: `Kept (${kept.length})`, items: kept.slice(0, 12).map(row => row.title + (row.listed_price || row.price ? " · " + (row.listed_price || row.price) : "")) });
    const near = result.closest || [];
    if (near.length) view.lists.push({ title: `Near misses (${near.length})`, items: near.slice(0, 8).map(row => row.title + " · lacks " + (row.misses || []).join(", ")), muted: true });
  } else if (event.name === "product_read") {
    const position = events.slice(0, index + 1).filter(item => item.name === "product_read").length - 1;
    const result = (trace?.tools || []).filter(tool => tool.name === "open_product" && tool.result?.title)[position]?.result || {};
    view.title = "Product page";
    view.facts.push(["Product", result.title || event.reason.split(": ")[0]]);
    if (result.price) view.facts.push(["Price", result.price]);
    if (result.availability) view.facts.push(["Stock", result.availability]);
    if (result.specs?.length) view.lists.push({ title: "Specs found", items: result.specs.slice(0, 14) });
  } else if (event.name === "answer_check_failed") {
    view.title = "Answer check · sent back";
    view.lists.push({ title: "Why", items: event.reason.split("; ").map(item => item.trim()).filter(Boolean), danger: true });
  } else {
    view.facts.push(["Event", event.reason]);
  }
  return view;
}

const fold = text => String(text || "").normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase();
const words = text => new Set((fold(text).match(/[a-z0-9]+/g) || []).filter(word => word.length > 2));

/**
 * The decision tree: request → its planned parts → each part's searches →
 * the products considered. Kept products are candidates; near misses are
 * rejected with what they lack; picked ones carry the evidence they won on.
 */
export function decisionTree(trace, turn = null) {
  const events = trace?.timeline || [];
  const parts = ((trace?.plan || {}).parts || []).map(part => ({ need: part.need, must: part.must || [], searches: [] }));
  if (!parts.length) parts.push({ need: "The request", must: [], searches: [] });
  const cards = turn?.answer?.cards || [];
  const pickedIds = new Set();
  for (const event of events) for (const pick of event.detail?.picks || []) for (const id of pick.product_ids || []) pickedIds.add(String(id));
  const cardIds = new Set(cards.map(card => (String(card.url || "").match(/\/(\d+)-/) || [])[1]).filter(Boolean));
  const listings = listingResults(trace);
  let listing = 0;
  let current = 0;
  let open = null;
  events.forEach((event, index) => {
    if (event.name === "listing_reported" && open) {
      fill(open, listings[listing++]?.result);
      open = null;
      return;
    }
    if (event.name !== "tool") return;
    const target = toolTarget(event);
    if (!["search_products", "open_category"].includes(target.tool)) return;
    // Later pages and retried words of one search, until it reports, stay one search.
    if (open) {
      open.pages += 1;
      return;
    }
    // Which part a search serves: the part sharing most words with its query and requirements.
    const searchWords = words(`${target.query || target.page} ${(target.require || []).join(" ")}`);
    let best = current;
    let bestScore = 0;
    parts.forEach((part, n) => {
      const partWords = words(`${part.need} ${part.must.join(" ")}`);
      const score = [...searchWords].filter(word => partWords.has(word)).length;
      if (score > bestScore) {
        best = n;
        bestScore = score;
      }
    });
    current = best;
    open = { query: target.query || target.page, require: target.require || [], eventIndex: index, pages: 1, products: [] };
    parts[current].searches.push(open);
  });
  return { root: "Request", parts };

  function fill(search, result) {
    if (!result) return;
    if (result.searched_for) search.query = result.searched_for;
    if (result.require?.length && !search.require.length) search.require = result.require;
    for (const row of rowsOf(result)) {
      const id = String(row.id || "");
      const picked = pickedIds.has(id) || cardIds.has(id);
      search.products.push({ id, title: row.title, price: row.listed_price || row.price || null, state: picked ? "picked" : "kept", why: picked ? evidence(row, cards, result) : null });
    }
    for (const row of result.closest || []) {
      search.products.push({ id: String(row.id || ""), title: row.title, price: row.listed_price || row.price || null, state: "rejected", why: "lacks " + (row.misses || []).join(", ") });
    }
  }
}

function evidence(row, cards, result) {
  const card = cards.find(item => String(item.url || "").includes("/" + row.id + "-"));
  const facts = (card?.facts || []).slice(0, 3).map(fact => String(fact.excerpt || fact.value)).filter(Boolean);
  const met = result?.require?.length ? "meets " + result.require.join(", ") : null;
  return [met, ...facts].filter(Boolean).join(" · ") || "chosen in the answer";
}
