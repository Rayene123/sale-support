// The control room's script, read from a turn's real trace: every beat is
// one recorded event, never an invented one. Pure data, so it is tested
// without a browser.

const SECONDS = /\((\d+(?:\.\d+)?) s\b/;

function searched(reason) {
  const [tool, path = ""] = String(reason).split(" → ");
  if (tool.startsWith("read_cart")) return { kind: "cart", label: "Read the cart" };
  if (/^(add_to|remove_from)_cart/.test(tool)) return { kind: "cart", label: tool.startsWith("add") ? "Add to the cart" : "Remove from the cart" };
  if (tool === "open_product") return { kind: "product", label: "Open a product page" };
  try {
    const url = new URL(path.trim(), "https://www.tunisianet.com.tn");
    const query = url.searchParams.get("s");
    if (query) return { kind: "search", label: "Search: " + query };
    return { kind: "search", label: "Open: " + url.pathname.replace(/^\/\d+-/, "").replaceAll("-", " ") };
  } catch {
    return { kind: "search", label: "Read a page" };
  }
}

function rows(list, limit) {
  return (list || []).slice(0, limit).map(row => ({ title: String(row.title || ""), price: row.price || row.listed_price || null, misses: row.misses || [] }));
}

/**
 * Beats for the map, the plan's parts, the funnel and the time split.
 * `trace` is the backend's turn trace (timeline, tools, plan); `turn` the
 * turn view (reply, answer.cards), when finished.
 */
export function storyFromTrace(trace, turn = null) {
  const events = trace?.timeline || [];
  const listings = (trace?.tools || []).filter(tool => tool.result && (tool.result.results || tool.result.matches || tool.result.closest));
  const parts = ((trace?.plan || {}).parts || []).map(part => ({ need: part.need, done: false, missing: false }));
  const beats = [];
  let listing = 0;
  let modelMs = 0;
  let lastTiming = null;
  let totalMs = null;
  const funnel = { searched: 0, matched: 0, read: 0, picked: (turn?.answer?.cards || []).length };
  for (const event of events) {
    const reason = String(event.reason || "");
    const timing = reason.match(SECONDS) || reason.match(/, (\d+(?:\.\d+)?) s\b/);
    if (/^model_/.test(event.name) && timing && timing[0] !== lastTiming) {
      // A plan and the call it rode on share one model step: count it once.
      modelMs += Number(timing[1]) * 1000;
      lastTiming = timing[0];
    }
    switch (event.name) {
      case "model_planned":
        beats.push({ station: "desk", kind: "plan", label: "Plan: " + reason.replace(/\s*\([^)]*\)\s*$/, "").replace(/Part \d+: /g, "") });
        break;
      case "model_chose":
        beats.push({ station: "desk", kind: "think", label: "Next: " + reason.replace(/\s*\(.*$/, "") });
        break;
      case "tool": {
        const step = searched(reason);
        if (step.kind === "search") funnel.searched += 1;
        beats.push({ station: "shelves", kind: step.kind, label: step.label });
        break;
      }
      case "tool_refused":
        beats.push({ station: "shelves", kind: "refused", label: "Refused: " + reason.slice(0, 80) });
        break;
      case "listing_reported": {
        const result = listings[listing++]?.result || {};
        const all = [...(result.results || []), ...(result.matches || [])];
        const kept = rows(all, 8);
        funnel.matched += all.length;
        beats.push({ station: "basket", kind: "collect", label: reason, items: kept, bounced: rows(result.closest, 4).filter(row => row.misses.length) });
        break;
      }
      case "product_read":
        funnel.read += 1;
        beats.push({ station: "basket", kind: "read", label: "Read " + reason.split(": ")[0], items: [{ title: reason.split(": ")[0], price: reason.split(": ")[1] || null, misses: [] }] });
        break;
      case "cart_read":
      case "cart_changed":
        beats.push({ station: "basket", kind: "cart", label: event.name === "cart_read" ? "Read the cart" : "Cart " + reason });
        break;
      case "answer_check_failed": {
        const numbers = [...reason.matchAll(/part (\d+)/g)].map(match => Number(match[1]) - 1);
        for (const index of numbers) if (parts[index]) parts[index].missing = true;
        beats.push({ station: "desk", kind: "scratch", label: "Answer sent back: " + reason.slice(0, 120), missing: numbers });
        break;
      }
      case "model_answered":
        beats.push({ station: "register", kind: "answer", label: "Answer written" });
        break;
      case "replied": {
        const total = reason.match(/(\d+) s$/);
        if (total) totalMs = Number(total[1]) * 1000;
        const sent = !/summary/.test(reason);
        beats.push({ station: "register", kind: "receipt", label: sent ? "Reply sent" : "Summary sent", receipt: String(turn?.reply || ""), ticks: sent });
        break;
      }
      default:
        break;
    }
  }
  const finished = beats.some(beat => beat.kind === "receipt" && beat.ticks);
  for (const part of parts) part.done = finished;
  const pageMs = totalMs === null ? null : Math.max(0, totalMs - modelMs);
  return { beats, parts, funnel, time: { modelMs: Math.round(modelMs), pageMs, totalMs } };
}

/** Parts ticked or flagged after the first `count` beats have played. */
export function partsAt(story, count) {
  const shown = story.beats.slice(0, count);
  const finished = shown.some(beat => beat.kind === "receipt" && beat.ticks);
  const missing = new Set(shown.filter(beat => beat.kind === "scratch").flatMap(beat => beat.missing || []));
  return story.parts.map((part, index) => ({ need: part.need, done: finished, missing: !finished && missing.has(index) }));
}
