// The 0.10 views without a browser: page marks, the skin toggle, the folded
// work line, and the control room's script read from a real trace.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";

import { workLine } from "../chrome-extension/chat-format.js";
import { productId, tileMarks } from "../chrome-extension/page-marks.js";
import { partsAt, storyFromTrace } from "../chrome-extension/story.js";
import { caption, liveModel, partTree, replyTree, treeFor } from "../chrome-extension/live-data.js";
import { agentView, checkpoints, decisionTree, edgeCounts, eventTimes, inspect, isTeam, nodeTimes, overlaps, paretoChart, teamBoxes, timelineBars } from "../chrome-extension/dashboard.js";

const STORE = "https://www.tunisianet.com.tn";

test("page marks match tiles by product id or URL, never by name", () => {
  const tiles = [
    { id: "818", url: STORE + "/pc-portable-gamer/818-pc-portable-gamer-msi-thin.html" },
    { id: "817", url: STORE + "/pc-portable-gamer/817-dell-g15.html" },
    { id: "900", url: STORE + "/pc-portable-gamer/900-msi-thin-gf63-copy.html" },
    { id: "777", url: STORE + "/ecran/777-ecran.html" },
  ];
  const picks = [
    { title: "MSI Thin GF63", url: STORE + "/pc-portable-gamer/818-pc-portable-gamer-msi-thin.html" },
    // The same product under another category path still matches by id.
    { title: "Dell G15", url: STORE + "/autre/817-dell-g15.html" },
    { title: "Écran", url: "https://evil.example/777-ecran.html" },
  ];
  // A pick off the store marks nothing.
  assert.deepEqual(tileMarks(tiles, picks), { 818: "best", 817: "alt" });
  // A tile whose title looks like a pick but has another id is left dimmed.
  assert.equal(tileMarks(tiles, picks)["900"], undefined);
  assert.deepEqual(tileMarks(tiles, []), {});
  assert.equal(productId(STORE + "/x/818-a.html"), "818");
  assert.equal(productId("not a url"), null);
});

test("the side panel has one look: the pixel chat skin and its toggle are gone", async () => {
  const read = name => readFile(new URL("../chrome-extension/" + name, import.meta.url), "utf8");
  const [page, style, script] = await Promise.all([read("panel.html"), read("panel.css"), read("panel.js")]);
  assert.ok(!page.includes("skin-toggle") && !page.includes('id="avatar"'));
  assert.ok(!style.includes("body.pixel"));
  assert.ok(!/skin|spriteSvg/i.test(script));
  // The control room keeps its pixel shop.
  assert.ok((await read("control.js")).includes("drawSprite"));
});

test("a finished turn folds into one quiet work line", () => {
  assert.equal(workLine(24, 7), "Worked for 24 s · 7 steps");
  assert.equal(workLine(3, 1), "Worked for 3 s · 1 step");
});

const TRACE = {
  plan: { parts: [{ need: "gaming laptop" }, { need: "144 Hz monitor" }] },
  timeline: [
    { name: "turn_started", reason: "model qwen3.5:9b" },
    { name: "model_planned", reason: "Part 1: gaming laptop; Part 2: 144 Hz monitor (6.0 s: prompt 3000 tok in 0.8 s, reply 70 tok in 5.0 s)" },
    { name: "model_chose", reason: "search_products (6.0 s: prompt 3000 tok in 0.8 s, reply 70 tok in 5.0 s)" },
    { name: "tool", reason: "search_products → /recherche?s=pc+portable+gamer" },
    { name: "listing_reported", reason: "2 kept from 1 pages" },
    { name: "model_chose", reason: "open_product (4.0 s: prompt 3500 tok in 1.0 s, reply 40 tok in 3.0 s)" },
    { name: "tool", reason: "open_product → /pc-portable-gamer/818-x.html" },
    { name: "product_read", reason: "PC Portable Gamer MSI Thin GF63: 2 799 DT" },
    { name: "answer_check_failed", reason: "your plan had parts your reply does not answer: part 2 (144 Hz monitor)" },
    { name: "model_answered", reason: "2 products, 10.0 s: prompt 4000 tok in 2 s, reply 200 tok in 8 s" },
    { name: "replied", reason: "Reply source: model; 4 model steps, 2 pages, 30 s" },
  ],
  tools: [
    { name: "search_products", result: {
      results: [{ id: "818", title: "MSI Thin GF63", price: "2 799 DT" }, { id: "817", title: "Dell G15", price: "3 199 DT" }],
      closest: [{ id: "813", title: "MSI Katana 15", misses: ["RTX 3050"] }],
    } },
    { name: "open_product", result: { title: "MSI Thin GF63" } },
  ],
};

test("the control room plays only recorded events, with the funnel and time split", () => {
  const story = storyFromTrace(TRACE, { reply: "Take the MSI.", answer: { cards: [{}, {}] } });
  assert.deepEqual(story.beats.map(beat => [beat.station, beat.kind]), [
    ["desk", "plan"], ["desk", "think"], ["shelves", "search"], ["basket", "collect"],
    ["desk", "think"], ["shelves", "product"], ["basket", "read"], ["desk", "scratch"],
    ["register", "answer"], ["register", "receipt"],
  ]);
  assert.equal(story.beats[2].label, "Search: pc portable gamer");
  // Products that passed drop in; the near miss bounces out with what it lacks.
  assert.deepEqual(story.beats[3].items.map(item => item.title), ["MSI Thin GF63", "Dell G15"]);
  assert.deepEqual(story.beats[3].bounced, [{ title: "MSI Katana 15", price: null, misses: ["RTX 3050"] }]);
  assert.deepEqual(story.funnel, { searched: 1, matched: 2, read: 1, picked: 2 });
  // The plan and the search it rode on are one model step: 6 + 4 + 10 s.
  assert.deepEqual(story.time, { modelMs: 20000, pageMs: 10000, totalMs: 30000 });
  assert.equal(story.beats.at(-1).receipt, "Take the MSI.");
});

test("the shopping list flags a part the gate sent back, then ticks every part when the reply goes out", () => {
  const story = storyFromTrace(TRACE, null);
  assert.deepEqual(partsAt(story, 8).map(part => [part.done, part.missing]), [[false, false], [false, true]]);
  assert.deepEqual(partsAt(story, story.beats.length).map(part => [part.done, part.missing]), [[true, false], [true, false]]);
  assert.deepEqual(storyFromTrace({ timeline: [] }).beats, []);
});

// ---- technical view -------------------------------------------------------------

const RECORDED = {
  plan: { parts: [{ need: "gaming laptop", must: ["RTX 3050"] }, { need: "144 Hz monitor", must: ["144 Hz"] }] },
  timeline: [
    { name: "turn_started", reason: "model", at: 0 },
    { name: "model_planned", reason: "Part 1: gaming laptop (6.0 s)", duration_ms: 6000, at: 6000, detail: { tokens: { prompt_tokens: 3000, reply_tokens: 70, prompt_s: 0.8, reply_s: 5 } } },
    { name: "model_chose", reason: "search_products, search_products (6.0 s)", duration_ms: 6000, at: 6000, detail: { calls: [
      { name: "search_products", arguments: { query: "pc portable gamer", require: ["RTX 3050"] } },
      { name: "search_products", arguments: { query: "ecran gamer", require: ["144 Hz"] } },
    ] } },
    { name: "tool", reason: "search_products → /recherche?s=pc+portable+gamer", duration_ms: 10, at: 6010, detail: { call: { name: "search_products", arguments: { query: "pc portable gamer", require: ["RTX 3050"] } } } },
    { name: "listing_reported", reason: "1 kept from 2 pages", duration_ms: 20, at: 9000 },
    { name: "tool", reason: "search_products → /recherche?s=ecran+gamer", duration_ms: 10, at: 9010, detail: { call: { name: "search_products", arguments: { query: "ecran gamer", require: ["144 Hz"] } } } },
    { name: "listing_reported", reason: "2 kept from 1 pages", duration_ms: 20, at: 11000 },
    { name: "answer_check_failed", reason: "your plan had parts your reply does not answer: part 2 (144 Hz monitor)", duration_ms: 5, at: 20000 },
    { name: "model_answered", reason: "2 products, 8.0 s", duration_ms: 8000, at: 28000, detail: { picks: [{ part: 1, product_ids: ["818"] }, { part: 2, product_ids: ["701"] }] } },
    { name: "replied", reason: "Reply source: model; 3 model steps, 3 pages, 28 s", at: 28000 },
  ],
  tools: [
    { name: "search_products", result: { searched_for: "pc portable gamer", pages_read: 2, require: ["RTX 3050"], matches: [{ id: "818", title: "MSI Thin GF63", listed_price: "2 799 DT" }], closest: [{ id: "813", title: "MSI Katana 15", misses: ["RTX 3050"] }] } },
    { name: "search_products", result: { results: [{ id: "701", title: "MSI MAG 275F", listed_price: "439 DT" }, { id: "704", title: "ASUS ProArt", listed_price: "599 DT" }] } },
  ],
  steps: [
    { nodes: ["think"], event: "turn_started", event_count: 1, changes: [] },
    { nodes: ["act"], event: "model_chose", event_count: 3, changes: ["plan saved: gaming laptop; 144 Hz monitor"] },
    { nodes: ["collect"], event: "tool", event_count: 4, changes: ["waiting for the browser (case)"] },
    { nodes: ["act"], event: "listing_reported", event_count: 5, changes: ["1 products seen: MSI Thin GF63"] },
    { nodes: ["collect"], event: "tool", event_count: 6, changes: [] },
    { nodes: ["think"], event: "listing_reported", event_count: 7, changes: ["2 products seen: MSI MAG 275F; ASUS ProArt"] },
    { nodes: ["think"], event: "answer_check_failed", event_count: 8, changes: ["reply sent back by the answer check"] },
    { nodes: ["finish"], event: "model_answered", event_count: 9, changes: ["reply ready"] },
    { nodes: ["__end__"], event: "replied", event_count: 10, changes: ["reply sent"] },
  ],
};

test("the timeline puts each step on its lane, as long as it took", () => {
  const { bars, total, estimated } = timelineBars(RECORDED);
  assert.equal(estimated, false);
  assert.equal(total, 28000);
  // The plan rode on the search call: one model bar, not two.
  const model = bars.filter(bar => bar.lane === "Model");
  assert.deepEqual(model.map(bar => [bar.start, bar.end]), [[0, 6000], [20000, 28000]]);
  assert.equal(model[0].usage.promptTokens, 3000);
  // The browser works from the call until its result is absorbed.
  assert.deepEqual(bars.filter(bar => bar.lane === "Browser").map(bar => [bar.start, bar.end, bar.label]), [[6010, 8980, "pc portable gamer"], [9010, 10980, "ecran gamer"]]);
  const gate = bars.filter(bar => bar.lane === "Answer check");
  assert.ok(gate[0].failed && !gate[1].failed);
  assert.deepEqual(overlaps(bars), []);
  assert.deepEqual(overlaps([{ lane: "Model", start: 0, end: 10 }, { lane: "Browser", start: 5, end: 20 }]), [{ start: 5, end: 10 }]);
  // An older trace without times is laid out end to end and said to be estimated.
  const old = eventTimes([{ name: "a" }, { name: "b", duration_ms: 5 }, { name: "c", duration_ms: 7 }]);
  assert.deepEqual(old, { times: [0, 5, 12], estimated: true });
});

test("the scrubber's checkpoints drive the graph node, the timeline cursor and the inspector together", () => {
  const points = checkpoints(RECORDED);
  assert.equal(points.length, RECORDED.steps.length);
  assert.deepEqual(points[3], { index: 3, node: "act", eventIndex: 4, time: 9000, changes: ["1 products seen: MSI Thin GF63"] });
  assert.equal(points.at(-1).node, "__end__");
  const counts = edgeCounts(RECORDED);
  assert.equal(counts["act>collect"], 2);
  assert.equal(counts["collect>act"], 1);
  assert.equal(counts["think>finish"], 1);
  assert.deepEqual(nodeTimes(RECORDED), { think: 14000, act: 40, collect: 4940, finish: 5 });
  // The inspector shows the exact arguments, tokens, kept products and near misses.
  const step = inspect(RECORDED, 2);
  assert.ok(step.lists[0].items[0].includes('"require":["RTX 3050"]'));
  const search = inspect(RECORDED, 4);
  assert.deepEqual(search.facts.slice(0, 3), [["Time", "0.02 s"], ["Searched", "pc portable gamer"], ["Pages read", "2"]]);
  assert.deepEqual(search.lists.map(list => list.items), [["MSI Thin GF63 · 2 799 DT"], ["MSI Katana 15 · lacks RTX 3050"]]);
  assert.ok(inspect(RECORDED, 7).lists[0].danger);
});

test("the decision tree goes request, parts, searches, products, with the picks and the rejected", () => {
  const tree = decisionTree(RECORDED, { answer: { cards: [] } });
  assert.deepEqual(tree.parts.map(part => [part.need, part.searches.map(search => search.query)]), [
    ["gaming laptop", ["pc portable gamer"]],
    ["144 Hz monitor", ["ecran gamer"]],
  ]);
  const laptops = tree.parts[0].searches[0].products;
  assert.deepEqual(laptops.map(product => [product.title, product.state]), [["MSI Thin GF63", "picked"], ["MSI Katana 15", "rejected"]]);
  assert.equal(laptops[0].why, "meets RTX 3050");
  assert.equal(laptops[1].why, "lacks RTX 3050");
  assert.deepEqual(tree.parts[1].searches[0].products.map(product => product.state), ["picked", "kept"]);
});

// A two-part team turn as Team.trace records it (0.14): the planner, one
// researcher per objective, the optimizer, the writer, and a critic that
// sends the first draft back once.
const TEAM = {
  message: "a laptop with its mouse, 3000 DT in total",
  team: {
    nodes: ["__start__", "planner", "dispatch", "researcher", "collect", "optimizer", "writer", "critic", "__end__"],
    edges: [["__start__", "planner"], ["planner", "dispatch"], ["dispatch", "researcher"], ["researcher", "collect"], ["collect", "dispatch"],
      ["dispatch", "optimizer"], ["optimizer", "writer"], ["writer", "critic"], ["critic", "writer"], ["critic", "researcher"], ["critic", "__end__"]]
      .map(([source, target]) => ({ source, target })),
    findings: {
      o1: { source: "code", products: [{ id: "11", title: "Laptop A", price: "2 500 DT" }, { id: "12", title: "Laptop B", price: "2 900 DT" }], near: [] },
      o2: { source: "code", products: [{ id: "21", title: "Mouse A", price: "40 DT" }], near: [{ id: "22" }] },
    },
  },
  timeline: [
    { name: "turn_started", reason: "model", agent: "team" },
    { name: "model_planned", agent: "planner", at: 3000, duration_ms: 3000, reason: "Part 1: laptop; Part 2: mouse",
      detail: { plan: { total_budget_tnd: 3000, parts: [{ id: "o1", need: "laptop", kind: "find", category: "pc portable" }, { id: "o2", need: "mouse", kind: "find", goes_with: "the laptop" }] } } },
    { name: "agent_step", agent: "dispatch", at: 3001, duration_ms: 0, reason: "part 1 of 2" },
    { name: "model_chose", agent: "researcher", objective: "o1", at: 3002, duration_ms: 0, reason: "search_products (searched from the plan)" },
    { name: "tool", agent: "researcher", objective: "o1", at: 3003, duration_ms: 1, reason: "search_products → /recherche?s=pc+portable" },
    { name: "listing_reported", agent: "researcher", objective: "o1", at: 4000, duration_ms: 2, reason: "2 kept" },
    { name: "replied", agent: "researcher", objective: "o1", at: 4001, reason: "Reply source: code" },
    { name: "agent_step", agent: "collect", at: 4002, duration_ms: 0, reason: "search: kept 2" },
    { name: "model_chose", agent: "researcher", objective: "o2", at: 4003, duration_ms: 0, reason: "search_products (searched from the plan)" },
    { name: "tool", agent: "researcher", objective: "o2", at: 4004, duration_ms: 1, reason: "search_products → /recherche?s=souris" },
    { name: "listing_reported", agent: "researcher", objective: "o2", at: 5000, duration_ms: 2, reason: "1 kept" },
    { name: "replied", agent: "researcher", objective: "o2", at: 5001, reason: "Reply source: code" },
    { name: "agent_step", agent: "collect", at: 5002, duration_ms: 0, reason: "search: kept 1" },
    { name: "agent_step", agent: "optimizer", at: 5003, duration_ms: 1, reason: "laptop: Laptop A; mouse: Mouse A",
      detail: { bundle: { o1: "11", o2: "21" }, total: 2540000, feasible: true, needs: { o1: "laptop", o2: "mouse" },
        pareto: { o1: [{ id: "11", price: 2500000, misses: 0 }], o2: [{ id: "21", price: 40000, misses: 0 }] },
        weighed: { o1: [{ id: "11", title: "Laptop A", price: 2500000, misses: 0 }, { id: "12", title: "Laptop B", price: 2900000, misses: 1 }, { id: "13", title: "Laptop C", price: null, misses: 0 }],
          o2: [{ id: "21", title: "Mouse A", price: 40000, misses: 0 }] } } },
    { name: "model_answered", agent: "writer", at: 8000, duration_ms: 2990, reason: "0 products, 3.0 s", detail: { picks: [] } },
    { name: "replied", agent: "writer", at: 8000, reason: "Reply source: model" },
    { name: "critic_checked", agent: "critic", at: 8002, duration_ms: 2, reason: "Laptop B named", detail: { problems: ["Laptop B misses a must-have"], logged: [], reply: "Draft one." } },
    { name: "model_answered", agent: "writer", at: 10000, duration_ms: 1990, reason: "0 products, 2.0 s", detail: { picks: [] } },
    { name: "critic_checked", agent: "critic", at: 10002, duration_ms: 2, reason: "no problem found", detail: { problems: [], logged: ["a flag"], reply: "Draft two." } },
  ],
  steps: [
    { nodes: ["planner"], agent: "planner", event_count: 1 },
    { nodes: ["dispatch"], agent: "dispatch", event_count: 2 },
    { nodes: ["researcher"], agent: "researcher", event_count: 3 },
    { nodes: ["think"], agent: "researcher", event_count: 3 },
    { nodes: ["act"], agent: "researcher", event_count: 4 },
    { nodes: ["finish"], agent: "researcher", event_count: 7 },
    { nodes: ["collect"], agent: "collect", event_count: 8 },
    { nodes: ["researcher"], agent: "researcher", event_count: 8 },
    { nodes: ["think"], agent: "researcher", event_count: 8 },
    { nodes: ["collect"], agent: "collect", event_count: 13 },
    { nodes: ["optimizer"], agent: "optimizer", event_count: 14 },
    { nodes: ["writer"], agent: "writer", event_count: 16 },
    { nodes: ["critic"], agent: "critic", event_count: 17 },
    { nodes: ["writer"], agent: "writer", event_count: 18 },
    { nodes: ["critic"], agent: "critic", event_count: 19 },
    { nodes: ["__end__"], agent: "team", event_count: 19 },
  ],
};

test("a team turn gets one lane per agent, one researcher lane per objective", () => {
  assert.ok(isTeam(TEAM) && !isTeam(RECORDED));
  assert.deepEqual(teamBoxes(TEAM).map(box => box.key), ["planner", "researcher:o1", "researcher:o2", "optimizer", "writer", "critic"]);
  const { bars, lanes } = timelineBars(TEAM);
  assert.deepEqual(lanes, ["Planner", "Researcher 1", "Researcher 2", "Optimizer", "Writer", "Critic"]);
  // Each bar sits on its agent's lane and keeps what kind of step it was.
  assert.deepEqual(bars.filter(bar => bar.lane === "Researcher 2").map(bar => bar.kind), ["Model", "Browser", "Tools", "Answer check"]);
  assert.equal(bars.find(bar => bar.lane === "Researcher 1" && bar.kind === "Answer check").label, "findings handed on");
  // The optimizer has only its code step; routing steps (dispatch, collect) have no lane.
  assert.deepEqual(bars.filter(bar => bar.lane === "Optimizer").map(bar => bar.kind), ["Step"]);
  assert.deepEqual(bars.filter(bar => bar.lane === "Critic").map(bar => [bar.label, Boolean(bar.failed)]), [["sent back", true], ["passed", false]]);
  assert.ok(!bars.some(bar => ["dispatch", "collect", "team"].includes(bar.agent)));
  // A researcher's time counts the page loads it waited on.
  assert.deepEqual(nodeTimes(TEAM), { planner: 3000, "researcher:o1": 997, "researcher:o2": 996, optimizer: 1, writer: 4980, critic: 4 });
});

test("time travel on a team turn walks the agents, each research step inside its objective's box", () => {
  const points = checkpoints(TEAM);
  assert.equal(points.length, TEAM.steps.length);
  assert.deepEqual(points.map(point => point.node), ["planner", "dispatch", "researcher:o1", "researcher:o1", "researcher:o1", "researcher:o1", "collect",
    "researcher:o2", "researcher:o2", "collect", "optimizer", "writer", "critic", "writer", "critic", "__end__"]);
  assert.deepEqual(points.slice(2, 6).map(point => point.sub ?? null), [null, "think", "act", "finish"]);
  assert.equal(points[6].agent, null);
  const counts = edgeCounts(TEAM);
  assert.equal(counts["dispatch>researcher:o1"], 1);
  assert.equal(counts["researcher:o2>collect"], 1);
  assert.equal(counts["critic>writer"], 1);
  assert.equal(counts["writer>critic"], 2);
  assert.equal(counts["researcher:o1>researcher:o1"], undefined);
});

test("the inspector shows each agent's input and output, and the optimizer's Pareto chart", () => {
  const planner = agentView(TEAM, "planner");
  assert.deepEqual(planner.input, ["a laptop with its mouse, 3000 DT in total"]);
  assert.deepEqual(planner.output, ["1. laptop · searches pc portable", "2. mouse · goes with the laptop", "Total budget 3000 DT"]);
  const second = agentView(TEAM, "researcher:o2");
  assert.equal(second.name, "Researcher 2");
  assert.deepEqual(second.output, ["Mouse A · 40 DT", "1 near misses kept aside"]);
  assert.ok(second.role.startsWith("searched in code · 1 page read"));
  const optimizer = agentView(TEAM, "optimizer");
  assert.deepEqual(optimizer.input, ["laptop: 3 products weighed", "mouse: 1 products weighed"]);
  assert.deepEqual(optimizer.output.slice(-2), ["Set total 2 540 DT", "Meets every must-have and budget"]);
  const laptops = paretoChart(TEAM).parts[0];
  // A product with no price cannot be plotted; it is counted apart.
  assert.deepEqual(laptops.points.map(point => [point.id, point.front, point.pick]), [["11", true, true], ["12", false, false]]);
  assert.equal(laptops.unpriced, 1);
  assert.equal(laptops.maxPrice, 2900000);
  const writer = agentView(TEAM, "writer");
  assert.deepEqual(writer.output, ["Draft 1: Draft one.", "Draft 2: Draft two."]);
  assert.ok(writer.input.includes("Critic note: Laptop B misses a must-have"));
  const critic = agentView(TEAM, "critic");
  assert.deepEqual(critic.output, ["Check 1: sent back: Laptop B misses a must-have", "Check 2: passed", "flag not confirmed in code: a flag"]);
  // An older single-loop trace has no optimizer chart.
  assert.equal(paretoChart(RECORDED), null);
});

// ---- live graph -------------------------------------------------------------------

const labels = node => [node.label, ...(node.children || []).map(labels)];

test("the live graph shows only the agents that worked, one researcher per objective", () => {
  const model = liveModel(TEAM);
  assert.deepEqual(model.agents.map(agent => agent.key), ["request", "planner", "r:o1", "r:o2", "optimizer", "writer", "critic", "reply"]);
  assert.deepEqual(model.agents.filter(agent => agent.part).map(agent => agent.name), ["Researcher 1", "Researcher 2"]);
  const laptop = model.parts[0];
  // No page counts recorded: what the part kept is all that is known.
  assert.equal(laptop.counted, false);
  assert.deepEqual([laptop.query, laptop.inBudget, laptop.pick], ["pc portable", 2, "11"]);
  assert.deepEqual(laptop.fit, ["11"]);
  assert.deepEqual(laptop.lack, ["12"]);
  assert.deepEqual(model.checks.map(check => check.problems.length), [1, 0]);
  assert.equal(model.total, 2540000);
  // A one-loop trace is one researcher on the whole message, its products from the search results.
  const single = liveModel(RECORDED);
  assert.deepEqual(single.agents.map(agent => agent.key), ["request", "r:whole", "reply"]);
  assert.deepEqual(single.parts[0].products, ["818", "701", "704"]);
});

test("page counts become the over-budget branch of a part's decision tree", () => {
  const trace = structuredClone(TEAM);
  trace.timeline.splice(5, 0, { name: "page_read", agent: "researcher", objective: "o1", at: 3900, duration_ms: 2, reason: "24 products, 2 in range" });
  const model = liveModel(trace);
  const tree = partTree(model, "o1");
  assert.equal(tree.label, "laptop");
  const search = tree.children[0];
  assert.deepEqual([search.label, search.sub], ["⌕ pc portable", "1 page read · 24 products seen"]);
  assert.deepEqual(search.children.map(child => child.label), ["✗ 22 over budget", "2 in budget"]);
  const fits = search.children[1].children;
  assert.deepEqual(fits.map(child => child.label), ["✗ 1 lack a must-have", "1 meet every must-have"]);
  assert.deepEqual(fits[1].children.map(child => [child.kind, child.id]), [["pick", "11"]]);
  assert.equal(caption(model, trace.timeline[5])[0], "Researcher 1 reads 24 products, 2 in range");
});

test("clicking a product shows only its own path; the writer's tree lists drafts and checks in order", () => {
  const model = liveModel(TEAM);
  const path = treeFor(model, "product", { id: "12", part: "o1" });
  assert.deepEqual(labels(path).flat(Infinity), ["laptop", "⌕ pc portable", "2 in budget", "✗ 1 lack a must-have", "Laptop B · 2 900 DT"]);
  assert.deepEqual(replyTree(model).children.map(step => step.label), ["Draft 1", "✗ Critic: caught a problem", "Draft 2", "✓ Critic: passed", "Reply sent"]);
  assert.equal(replyTree(model).label, "Bundle · 2 540 DT");
  const whole = treeFor(model, "request");
  assert.deepEqual(whole.children.map(child => child.label), ["laptop", "mouse", "Bundle · 2 540 DT"]);
  assert.deepEqual(treeFor(model, "optimizer").children.map(child => child.label), ["laptop · 1 meet every must-have", "mouse · 1 meet every must-have"]);
});
