// The live graph's data, read from a turn's recorded trace: which agents
// worked and when, each part's pages and products, what the optimizer
// weighed and picked, the writer's drafts and the critic's checks, and the
// decision tree behind any of them. Pure data, so it is tested without a
// browser. Nothing is invented: what the trace lacks is left out.

import { eventTimes, isTeam, paretoChart, teamParts, toolTarget } from "./dashboard.js";

/** A critic problem without its "part 2 (need): " lead or the detail after ";". */
export const problemText = text => String(text).replace(/^part \d+ \([^)]*\):\s*/i, "").split(";")[0].slice(0, 90);

const IN_RANGE = /(\d+) products, (\d+) in range/;
const dinars = millimes => Math.round(millimes / 1000).toLocaleString("fr-FR").replace(/ | /g, " ") + " DT";

/** The agents on the map, the events with their times, and everything the view plays. */
export function liveModel(trace, turn = null) {
  const raw = trace?.timeline || [];
  const { times, estimated } = eventTimes(raw);
  const events = raw.map((event, index) => ({ ...event, t: times[index] || 0, d: event.duration_ms || 0 }));
  const end = Math.max(1, ...events.map(event => event.t)) + 1200;
  const team = isTeam(trace);
  // One research loop (older traces) is one researcher on the whole message; so is a team's fix run.
  const parts = team ? teamParts(trace).map(part => ({ id: part.id, label: part.need, must: part.must, budget: part.budget })) : [];
  const fixRun = events.some(event => event.agent === "researcher" && !event.objective && event.name === "tool");
  if (!team || fixRun || !parts.length) parts.push({ id: "whole", label: "The whole message", must: [], budget: null });
  const keyOf = event => (event.agent === "researcher" || (!team && !event.agent) ? "r:" + (event.objective || "whole") : event.agent);

  const findings = trace?.team?.findings || {};
  const chart = paretoChart(trace);
  const optimizerEvent = events.filter(event => event.agent === "optimizer" && event.name === "agent_step").at(-1) || null;
  const planned = events.find(event => event.name === "model_planned") || null;
  const tPlan = planned ? planned.t : 0;
  const tOpt = optimizerEvent ? optimizerEvent.t : null;

  const byId = {};
  const remember = row => { if (row?.id != null) byId[String(row.id)] = { id: String(row.id), title: String(row.title || "product " + row.id), price: row.price || (row.listed_price ?? null) }; };
  for (const found of Object.values(findings)) for (const row of [...(found.products || []), ...(found.rows || [])]) remember(row);
  const listed = (trace?.tools || []).flatMap(tool => [...(tool.result?.results || []), ...(tool.result?.matches || [])]);
  for (const row of listed) remember(row);
  for (const part of chart?.parts || []) for (const point of part.points) if (!byId[point.id]) byId[point.id] = { id: point.id, title: point.title, price: dinars(point.price) };

  for (const part of parts) {
    const own = events.filter(event => keyOf(event) === "r:" + part.id);
    const tool = own.find(event => event.name === "tool");
    part.query = tool ? (toolTarget(tool).query || toolTarget(tool).page || toolTarget(tool).tool) : null;
    part.tSearch = tool ? tool.t : own[0]?.t ?? tPlan;
    part.pages = own.filter(event => event.name === "page_read" && IN_RANGE.test(event.reason)).map(event => {
      const [, total, inRange] = event.reason.match(IN_RANGE);
      return { t: event.t, total: Number(total), inRange: Number(inRange) };
    });
    part.tEnd = part.pages.at(-1)?.t ?? own.at(-1)?.t ?? part.tSearch;
    part.products = (team && part.id !== "whole" ? (findings[part.id] || {}).products || [] : listed).map(row => String(row.id));
    // Older traces record no page counts: what the part kept is all that is known.
    part.counted = part.pages.length > 0;
    part.seen = part.counted ? part.pages.reduce((sum, page) => sum + page.total, 0) : part.products.length;
    part.inBudget = part.counted ? part.pages.reduce((sum, page) => sum + page.inRange, 0) : part.products.length;
    const weighed = chart?.parts.find(item => item.id === part.id);
    part.weighed = weighed ? weighed.points.map(point => ({ id: point.id, misses: point.misses })) : [];
    part.pick = weighed?.pick || null;
    part.fit = part.weighed.filter(point => !point.misses).map(point => point.id);
    part.lack = [...part.weighed.filter(point => point.misses).map(point => point.id), ...part.products.filter(id => !part.weighed.some(point => point.id === id))];
  }

  const work = {};
  for (const event of events) {
    const key = keyOf(event);
    if (!key || key === "team" || key === "dispatch" || key === "collect") continue;
    (work[key] ||= []).push([event.t - Math.max(event.d, 250), event.t + 250]);
  }
  const drafts = events.filter(event => event.agent === "writer" && event.name === "model_answered");
  const checks = events.filter(event => event.name === "critic_checked").map(event => ({ t: event.t, problems: event.detail?.problems || [], reason: event.reason }));
  const answerChecks = events.filter(event => event.name === "answer_check_failed").map(event => ({ t: event.t, reason: event.reason }));
  const replied = events.filter(event => event.name === "replied" && event.agent !== "researcher").at(-1) || null;

  // The stars on the map: only agents that took part in this turn.
  const agents = [{ key: "request", name: "Request" }];
  if (planned && team) agents.push({ key: "planner", name: "Planner" });
  parts.forEach((part, n) => agents.push({ key: "r:" + part.id, name: parts.length > 1 ? "Researcher " + (n + 1) : "Researcher", part: part.id }));
  if (optimizerEvent) agents.push({ key: "optimizer", name: "Optimizer" });
  if (work.writer) agents.push({ key: "writer", name: "Writer" });
  if (work.critic) agents.push({ key: "critic", name: "Critic" });
  agents.push({ key: "reply", name: "Reply" });

  return {
    message: trace?.message || turn?.message || "", events, end, estimated, parts, agents, work, byId,
    tPlan, tOpt, total: optimizerEvent?.detail?.total ?? chart?.total ?? null,
    drafts: drafts.map(event => ({ t: event.t, reason: event.reason })), checks, answerChecks,
    tReply: replied ? replied.t : end - 1200,
  };
}

/** One line of plain words for the event at the playhead. */
export function caption(model, event) {
  const parts = model.parts;
  const n = Math.max(0, parts.findIndex(part => part.id === (event.objective || "whole"))) + 1;
  const who = parts.length > 1 ? "Researcher " + n : "The researcher";
  switch (event.name) {
    case "turn_started": return ["Turn starts", event.reason];
    case "model_planned": return [`The Planner splits the request into ${parts.length} part${parts.length === 1 ? "" : "s"}`, parts.map(part => part.label).join(" · ")];
    case "tool": { const target = toolTarget(event); return [`${who} opens a page`, target.query ? "search: " + target.query : target.page || target.tool || ""]; }
    case "page_read": return [`${who} reads ${event.reason}`, "products over budget are thrown out"];
    case "product_read": return [`${who} opens a product page`, event.reason];
    case "research_done": return [`${who} hands on ${event.reason}`, ""];
    case "answer_check_failed": return ["The answer check sends the Writer back", event.reason.slice(0, 90)];
    case "model_answered": return ["The Writer drafts the reply", event.reason.split(":")[0]];
    case "critic_checked": {
      const problems = event.detail?.problems || [];
      const last = event === model.events.filter(item => item.name === "critic_checked").at(-1);
      if (!problems.length) return ["The Critic checks the reply: it passes", ""];
      return [last ? "The Critic flags it again: no fix left, so the reply is sent" : "The Critic catches a problem and sends the reply back", problemText(problems[0])];
    }
    case "replied": return event.agent === "researcher" ? null : ["The Writer hands its draft on", event.reason.replace("Reply source: ", "")];
    case "agent_step": {
      if (event.agent !== "optimizer") return null;
      const picks = model.parts.map(part => model.byId[part.pick]?.title.split(" / ")[0]).filter(Boolean);
      return ["The Optimizer weighs the finalists in code and picks the set", [picks.join(" + "), model.total != null ? dinars(model.total) : null].filter(Boolean).join(" · ")];
    }
    default: return null;
  }
}

function leaf(model, id, kind, t, sub) {
  const product = model.byId[id] || { title: "product " + id, price: null };
  return { label: (kind === "pick" ? "★ " : "") + product.title + (product.price ? " · " + product.price : ""), kind, t, id, sub };
}

function some(ids, n, focus) {
  const out = ids.slice(0, n);
  if (focus && ids.includes(focus) && !out.includes(focus)) out.push(focus);
  return out;
}

function more(ids, n, kind, t) {
  return ids.length > n ? [{ label: `+${ids.length - n} more`, kind, t }] : [];
}

/** A part's decision tree: search → over budget / in budget → lacks a must-have / fits → pick / not picked. */
export function partTree(model, partId, focus = null) {
  const part = model.parts.find(item => item.id === partId);
  if (!part) return null;
  const tOpt = model.tOpt ?? part.tEnd;
  const others = part.fit.filter(id => id !== part.pick);
  const sub = [part.must?.length ? "must: " + part.must.join(", ") : null, part.budget ? "≤ " + part.budget + " DT" : null].filter(Boolean).join(" · ");
  const inBudget = { label: `${part.inBudget} in budget`, kind: "researcher", t: part.tEnd, children: [] };
  if (part.weighed.length || model.tOpt !== null) {
    if (part.lack.length) inBudget.children.push({ label: `✗ ${part.lack.length} lack a must-have`, kind: "drop", t: tOpt, children: [...some(part.lack, 2, focus).map(id => leaf(model, id, "drop", tOpt)), ...more(part.lack, 2, "drop", tOpt)] });
    const fits = { label: `${part.fit.length} meet every must-have`, kind: "optimizer", t: tOpt, children: [] };
    if (part.pick) fits.children.push(leaf(model, part.pick, "pick", tOpt + 600, "the Optimizer's pick for the set"));
    if (others.length) fits.children.push({ label: `${others.length} not picked`, sub: "the Optimizer weighs price and fit", kind: "dim", t: tOpt + 600, children: [...some(others, 3, focus).map(id => leaf(model, id, "dim", tOpt + 600)), ...more(others, 3, "dim", tOpt + 600)] });
    inBudget.children.push(fits);
  } else {
    inBudget.children = [...some(part.products, 6, focus).map(id => leaf(model, id, "kept", part.tEnd)), ...more(part.products, 6, "kept", part.tEnd)];
  }
  const search = { label: "⌕ " + (part.query || "search"), sub: part.counted ? `${part.pages.length} page${part.pages.length === 1 ? "" : "s"} read · ${part.seen} products seen` : `${part.products.length} products kept`, kind: "researcher", t: part.tSearch, children: [] };
  if (part.seen > part.inBudget) search.children.push({ label: `✗ ${part.seen - part.inBudget} over budget`, sub: "dropped on the page", kind: "drop", t: part.tEnd });
  search.children.push(inBudget);
  return { label: part.label, sub, kind: "planner", t: model.tPlan, children: [search] };
}

/** The reply's tree: each draft, answer check and critic check in order, then the reply. */
export function replyTree(model) {
  const steps = [
    ...model.answerChecks.map(check => ({ t: check.t, label: "✗ Answer check: " + (check.reason.match(/part \d+/i)?.[0] || "a part") + " not answered", sub: "a code check, the draft is redone", kind: "drop" })),
    ...model.drafts.map((draft, n) => ({ t: draft.t, label: "Draft " + (n + 1), sub: draft.reason.split(":")[0], kind: "writer" })),
    ...model.checks.map((check, n) => ({ t: check.t, label: check.problems.length ? (n ? "✗ Critic: caught again" : "✗ Critic: caught a problem") : "✓ Critic: passed", sub: problemText(check.problems[0] || ""), kind: check.problems.length ? "drop" : "writer", critic: true })),
  ].sort((a, b) => a.t - b.t);
  const lastCaught = model.checks.at(-1)?.problems.length;
  steps.push({ t: model.tReply, label: "Reply sent", sub: lastCaught ? "no fix left after the last check" : "", kind: "reply" });
  return { label: model.total != null ? "Bundle · " + dinars(model.total) : "Reply", sub: "the Writer turns the picks into a reply", kind: "optimizer", t: model.tOpt ?? 0, children: steps };
}

function prune(node, id) {
  if (node.id === id) return node;
  const children = (node.children || []).map(child => prune(child, id)).filter(Boolean);
  return children.length ? { ...node, children } : null;
}

/** The tree behind any star, part or product on the map. */
export function treeFor(model, key, focus = null) {
  if (key.startsWith("r:") || key.startsWith("part:")) return partTree(model, key.split(":")[1]);
  if (key === "product") return prune(partTree(model, focus.part, focus.id), focus.id);
  if (key === "planner") return { label: "Request", sub: model.message.slice(0, 64) + (model.message.length > 64 ? "…" : ""), kind: "request", t: 0, children: model.parts.map(part => ({ ...partTree(model, part.id), children: [] })) };
  if (key === "optimizer") {
    return {
      label: model.total != null ? "Bundle · " + dinars(model.total) : "Optimizer", sub: "an exact choice in code", kind: "optimizer", t: model.tOpt,
      children: model.parts.map(part => { const fits = partTree(model, part.id).children[0].children.at(-1).children.at(-1); return { ...fits, label: part.label + " · " + fits.label }; }),
    };
  }
  if (key === "writer" || key === "critic") return replyTree(model);
  const children = model.parts.map(part => partTree(model, part.id));
  if (model.drafts.length || model.checks.length) children.push(replyTree(model));
  return { label: "Request", sub: "the whole turn", kind: "request", t: 0, children };
}

/** Where each node of a tree sits: leaves in rows, parents centred on their children. */
export function layoutTree(root, { top, bottom, left, width }) {
  const flat = [];
  const leaves = [];
  (function walk(node, depth, parent) {
    node.depth = depth;
    node.parent = parent;
    flat.push(node);
    if (!(node.children || []).length) leaves.push(node);
    for (const child of node.children || []) walk(child, depth + 1, node);
  })(root, 0, null);
  const maxDepth = Math.max(...flat.map(node => node.depth));
  for (const node of flat) node.hideSub = false;
  let units = leaves.reduce((sum, node) => sum + (node.sub ? 1.6 : 1), 0);
  let gap = Math.min(28, (bottom - top) / Math.max(1, units));
  if (gap < 17) {
    for (const node of leaves) node.hideSub = true;
    units = leaves.length;
    gap = Math.min(28, (bottom - top) / Math.max(1, units));
  }
  const column = Math.min(250, (width - 300) / Math.max(1, maxDepth));
  let y = top + Math.max(0, (bottom - top - gap * units) / 2);
  for (const node of leaves) {
    const size = node.sub && !node.hideSub ? 1.6 : 1;
    node.y = y + gap * (size - 1) / 2;
    y += gap * size;
  }
  for (const node of [...flat].sort((a, b) => b.depth - a.depth)) {
    node.x = left + node.depth * column;
    if ((node.children || []).length) node.y = node.children.reduce((sum, child) => sum + child.y, 0) / node.children.length;
  }
  return flat;
}
