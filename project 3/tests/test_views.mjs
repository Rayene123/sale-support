// The 0.10 views without a browser: page marks, the skin toggle, the folded
// work line, and the control room's script read from a real trace.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";

import { workLine } from "../chrome-extension/chat-format.js";
import { productId, tileMarks } from "../chrome-extension/page-marks.js";
import { partsAt, storyFromTrace } from "../chrome-extension/story.js";
import { checkpoints, decisionTree, edgeCounts, eventTimes, inspect, nodeTimes, overlaps, timelineBars } from "../chrome-extension/dashboard.js";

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
