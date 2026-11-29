// The 0.10 views without a browser: page marks, the skin toggle, the folded
// work line, and the control room's script read from a real trace.
import assert from "node:assert/strict";
import { test } from "node:test";

import { workLine } from "../chrome-extension/chat-format.js";
import { productId, tileMarks } from "../chrome-extension/page-marks.js";
import { applySkin, knownSkin, nextSkin } from "../chrome-extension/skin.js";
import { partsAt, storyFromTrace } from "../chrome-extension/story.js";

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

test("the skin toggle switches between modern and pixel and labels the button", () => {
  const classes = new Set();
  const body = { classList: { toggle: (name, on) => (on ? classes.add(name) : classes.delete(name)) } };
  const attributes = {};
  const toggle = { setAttribute: (name, value) => { attributes[name] = value; }, title: "" };
  assert.equal(knownSkin(undefined), "modern");
  assert.equal(knownSkin("neon"), "modern");
  assert.equal(nextSkin("modern"), "pixel");
  assert.equal(nextSkin("pixel"), "modern");
  assert.equal(applySkin(body, toggle, "pixel"), "pixel");
  assert.ok(classes.has("pixel"));
  assert.equal(attributes["aria-pressed"], "true");
  assert.equal(toggle.title, "Modern look");
  assert.equal(applySkin(body, toggle, "modern"), "modern");
  assert.ok(!classes.has("pixel"));
  assert.equal(attributes["aria-pressed"], "false");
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
