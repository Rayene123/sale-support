// Panel logic without a browser: reply rendering (and its safety) and the turn flow.
import assert from "node:assert/strict";
import { test } from "node:test";

import { dinars, fieldLabel, findNames, nameIndex, renderReply, stepText, turnSteps } from "../chrome-extension/chat-format.js";
import { MAX_RUNS, TurnFlow } from "../chrome-extension/turn-flow.js";
import { revealedAt } from "../chrome-extension/typewriter.js";

// ---- a minimal DOM: elements and text nodes, and no way to parse HTML ------------

class FakeNode {
  constructor(tagName) {
    this.tagName = tagName.toUpperCase();
    this.childNodes = [];
    this.attributes = {};
    this.className = "";
  }
  append(...nodes) {
    for (const node of nodes) {
      const child = typeof node === "string" ? new FakeText(node) : node;
      if (child.tagName === "#FRAGMENT") this.childNodes.push(...child.childNodes);
      else this.childNodes.push(child);
    }
  }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  get lastChild() { return this.childNodes[this.childNodes.length - 1] ?? null; }
  get textContent() { return this.childNodes.map(child => child.textContent).join(""); }
  set innerHTML(_) { throw new Error("innerHTML must never be used"); }
  set outerHTML(_) { throw new Error("outerHTML must never be used"); }
  insertAdjacentHTML() { throw new Error("insertAdjacentHTML must never be used"); }
}

class FakeText {
  constructor(text) { this.text = String(text); this.tagName = "#TEXT"; this.childNodes = []; }
  get textContent() { return this.text; }
}

const doc = {
  createElement: tag => new FakeNode(tag),
  createTextNode: text => new FakeText(text),
  createDocumentFragment: () => new FakeNode("#fragment"),
};

function elements(node) {
  return node.tagName === "#TEXT" ? [] : [node, ...node.childNodes.flatMap(elements)];
}

// ---- reply rendering --------------------------------------------------------------

test("bold, lists, line breaks and store links become elements", () => {
  const reply = renderReply(doc, [
    "No laptop has **32 GB and an RTX 3050**.",
    "Line two",
    "",
    "1. **MSI Thin GF63** - 2 799 DT",
    "   - 16 GB instead of 32 GB",
    "2. Dell G15",
    "",
    "See [the page](https://www.tunisianet.com.tn/pc-portable-gamer/818-msi.html).",
  ].join("\n"));
  const [first, list, last] = reply.childNodes;
  assert.equal(first.tagName, "P");
  assert.deepEqual(first.childNodes.map(n => n.tagName), ["#TEXT", "STRONG", "#TEXT", "BR", "#TEXT"]);
  assert.equal(list.tagName, "OL");
  assert.equal(list.childNodes.length, 2);
  assert.equal(list.childNodes[0].lastChild.tagName, "UL");
  assert.equal(list.childNodes[0].lastChild.textContent, "16 GB instead of 32 GB");
  const link = last.childNodes.find(n => n.tagName === "A");
  assert.equal(link.attributes.href, "https://www.tunisianet.com.tn/pc-portable-gamer/818-msi.html");
  assert.equal(link.attributes.rel, "noopener noreferrer");
});

test("HTML in a reply stays text and links leave only for the store", () => {
  const attack = [
    '<img src=x onerror=alert(1)><script>alert("x")</script>',
    '**<b onclick="alert(1)">bold</b>**',
    "[click](javascript:alert(1)) [phish](https://evil.example/login) https://evil.example/x",
    "- <iframe src=https://evil.example></iframe>",
  ].join("\n");
  const reply = renderReply(doc, attack);
  const tags = new Set(elements(reply).map(node => node.tagName));
  for (const tag of tags) assert.ok(["DIV", "P", "BR", "STRONG", "UL", "OL", "LI", "A"].includes(tag), tag);
  assert.equal([...tags].includes("A"), false, "no link to another site is created");
  assert.match(reply.textContent, /<script>alert\("x"\)<\/script>/);
  assert.match(reply.textContent, /<iframe src=https:\/\/evil\.example><\/iframe>/);
});

test("prices, field labels and agent steps read in plain words", () => {
  assert.equal(dinars(1_299_000), "1 299 DT");
  assert.equal(dinars(176_500), "176,500 DT");
  assert.equal(dinars(12_999_000), "12 999 DT");
  assert.equal(fieldLabel("spec_carte_graphique"), "Carte graphique");
  assert.equal(fieldLabel("price_millimes"), "Price");
  assert.equal(stepText({ name: "tool", reason: "search_products → /recherche?s=pc+portable+gamer&order=product.price.desc" }), "Searching Tunisianet for pc portable gamer");
  assert.equal(stepText({ name: "tool", reason: "open_category → /681-pc-portable-gamer" }), "Opening the pc portable gamer category");
  assert.equal(stepText({ name: "product_read", reason: "PC Portable Lenovo LOQ: 3 199 DT" }), "Read PC Portable Lenovo LOQ");
  assert.equal(stepText({ name: "model_planned", reason: "Part 1: gaming laptop; Part 2: monitor (8.1 s: prompt 2413 tok)" }), "Planned: gaming laptop; monitor");
  assert.equal(stepText({ name: "model_chose", reason: "search_products" }), null);
  assert.deepEqual(turnSteps([
    { name: "turn_started" }, { name: "cart_read" }, { name: "cart_read" }, { name: "model_answered" },
  ]), ["Read your cart", "Wrote the answer"]);
});

// ---- the turn flow --------------------------------------------------------------

function deferred() {
  let resolve, reject;
  const promise = new Promise((ok, fail) => { resolve = ok; reject = fail; });
  return { promise, resolve, reject };
}

function harness(handlers, saved = {}) {
  const store = { ...saved };
  const calls = [];
  const seen = [];
  const storage = {
    async get(keys) { return Object.fromEntries([].concat(keys).filter(k => k in store).map(k => [k, store[k]])); },
    async set(values) { Object.assign(store, values); },
    async remove(keys) { for (const key of [].concat(keys)) delete store[key]; },
  };
  const ui = new Proxy({}, { get: (_, name) => (...args) => seen.push([name, ...args]) });
  const call = async (type, data) => {
    calls.push([type, data]);
    const handler = handlers[type];
    if (!handler) throw new Error("unexpected call " + type);
    return handler(data);
  };
  return { flow: new TurnFlow({ call, storage, ui, now: () => 1_000 }), store, calls, seen };
}

const ID = "a".repeat(32);
const CASE = "b".repeat(32);

test("send shows the message at once, reads pages, and ends with the reply", async () => {
  const chat = deferred();
  const { flow, store, calls, seen } = harness({
    chat: () => chat.promise,
    step: () => ({ case_id: CASE, pending: null }),
    response: () => ({ turn_id: ID, pending: null, reply: "Done.", events: [{ name: "model_answered" }] }),
  });
  const sending = flow.send("  a laptop  ");
  assert.deepEqual(seen[0], ["started", "a laptop"], "the message shows before the backend answers");
  assert.equal(flow.running, true);
  assert.equal(await flow.send("another"), false, "Send is refused while a turn runs");
  chat.resolve({ turn_id: ID, pending: "case", case: { case_id: CASE, pending: { kind: "page" } }, events: [] });
  await sending;
  assert.deepEqual(calls.map(([type]) => type), ["chat", "step", "response"]);
  assert.deepEqual(calls[0][1], { text: "a laptop", turnId: null }, "a new message carries no case id");
  assert.deepEqual(calls[2][1], { id: CASE, turnId: ID });
  assert.equal(seen.find(([name]) => name === "finished")[1].reply, "Done.");
  assert.equal(flow.running, false);
  assert.equal(store.activeTurn, undefined, "the finished turn is no longer active");
  assert.equal(store.lastTurn, ID);
  assert.deepEqual(store.recentRuns.map(run => [run.id, run.kind]), [[ID, "turn"]]);
});

test("a failed send is reported and clears the active turn", async () => {
  const { flow, store, seen } = harness({ chat: () => { throw new Error("backend down"); } });
  await flow.send("hello");
  const failed = seen.find(([name]) => name === "failed");
  assert.equal(failed[1], "hello");
  assert.equal(failed[2].message, "backend down");
  assert.equal(store.activeTurn, undefined);
  assert.equal(flow.running, false);
});

test("Stop cancels the turn on the backend and shows the backend's reply", async () => {
  const step = deferred();
  const { flow, calls, seen, store } = harness({
    chat: () => ({ turn_id: ID, pending: "case", case: { case_id: CASE, pending: { kind: "page" } }, events: [] }),
    step: () => step.promise,
    stopTurn: () => ({ turn_id: ID, pending: null, reply: "Stopped.", answer: { source: "stopped" } }),
  });
  const sending = flow.send("a fridge");
  await new Promise(resolve => setImmediate(resolve));
  await flow.stop();
  step.resolve({ case_id: CASE, pending: { kind: "page" } });
  await sending;
  assert.deepEqual(calls.map(([type]) => type), ["chat", "step", "stopTurn"], "no page is read after Stop");
  assert.deepEqual(calls[2][1], { turnId: ID });
  const finished = seen.filter(([name]) => name === "finished");
  assert.equal(finished.length, 1);
  assert.equal(finished[0][1].reply, "Stopped.");
  assert.equal(finished[0][2].stopped, true);
  assert.equal(store.activeTurn, undefined);
  assert.equal(flow.running, false);
});

test("resume continues only a turn the backend still runs", async () => {
  const done = harness({ turn: () => ({ turn_id: ID, pending: null, reply: "Old" }) }, { activeTurn: ID });
  assert.equal(await done.flow.resume(), false);
  assert.equal(done.store.activeTurn, undefined, "a finished turn is forgotten, not replayed");
  assert.equal(done.seen.length, 0);

  const gone = harness({ turn: () => { throw new Error("This run is no longer available."); } }, { activeTurn: ID });
  assert.equal(await gone.flow.resume(), false);
  assert.equal(gone.store.activeTurn, undefined);

  const running = harness({
    turn: () => ({ turn_id: ID, pending: "case", case: { case_id: CASE, pending: null }, events: [] }),
    response: () => ({ turn_id: ID, pending: null, reply: "Here it is." }),
  }, { activeTurn: ID });
  assert.equal(await running.flow.resume(), true);
  assert.deepEqual(running.calls.map(([type]) => type), ["turn", "response"]);
  assert.equal(running.seen.find(([name]) => name === "finished")[1].reply, "Here it is.");
  assert.equal(running.store.activeTurn, undefined);
});

test("the run list keeps turns only, newest first, without repeats", async () => {
  const { flow, store } = harness({}, {
    recentRuns: [
      { id: "c".repeat(32), kind: "research", label: "page read" },
      { id: "d".repeat(32), kind: "cart", label: "Cart review" },
      { id: "e".repeat(32), kind: "turn", label: "older turn" },
    ],
  });
  await flow.load();
  assert.deepEqual(flow.runs.map(run => run.kind), ["turn"]);
  await flow.remember(ID, "first");
  await flow.remember(ID, "first again");
  assert.equal(flow.runs[0].id, ID);
  assert.equal(flow.runs.filter(run => run.id === ID).length, 1);
  for (let index = 0; index < MAX_RUNS + 3; index++) await flow.remember(index.toString(16).padStart(32, "0"), "turn " + index);
  assert.equal(flow.runs.length, MAX_RUNS);
  assert.ok(store.recentRuns.every(run => run.kind === "turn"));
});

test("the typing effect is quick for short replies and never long for long ones", () => {
  assert.equal(revealedAt(0, 50), 0);
  assert.equal(revealedAt(10_000, 50), 50);
  // A short reply types at about 90 characters a second, not slower.
  assert.ok(revealedAt(1000, 300) >= 90);
  // A long reply is fully shown after two seconds.
  assert.equal(revealedAt(2000, 4000), 4000);
  assert.ok(revealedAt(1000, 4000) < 4000);
});

test("every product name links to its page and its photo goes under the line that first names it", () => {
  const cards = [
    { title: "PC Portable Gamer MSI Thin GF63 i5 12è Gén 16Go RTX 3050", url: "https://www.tunisianet.com.tn/pc-portable-gamer/818-msi.html", image: "https://www.tunisianet.com.tn/818.jpg" },
    { title: "PC Portable Gamer Dell G15 i5 13è Gén 16Go RTX 3050", url: "https://www.tunisianet.com.tn/pc-portable-gamer/817-dell.html" },
    { title: "Écran Gamer Xiaomi G27i", url: "https://evil.example/x.html" },
  ];
  const index = nameIndex(cards);
  // Bold or plain, with words around: the name is the run of the card's own title words.
  const text = "Take the MSI Thin GF63 at 2 799 DT, or the Dell G15 at 3 199 DT.";
  const spans = findNames(text, index).map(span => [text.slice(span.start, span.end), span.card]);
  assert.deepEqual(spans, [["MSI Thin GF63", 0], ["Dell G15", 1]]);
  // Words every card shares ("PC Portable Gamer", "RTX 3050") name nothing; nor does a card off the store.
  assert.deepEqual(findNames("A PC Portable Gamer with an RTX 3050, or the Xiaomi G27i", index), []);

  const reply = renderReply(doc, [
    "1. **MSI Thin GF63** - 2 799 DT",
    "2. Dell G15 - 3 199 DT",
    "",
    "The MSI Thin GF63 is the lighter one.",
  ].join("\n"), cards, { productBlock: card => {
    const block = doc.createElement("div");
    block.className = "photo";
    block.append(card.title);
    return block;
  } });
  const links = elements(reply).filter(node => node.tagName === "A");
  assert.deepEqual(links.map(link => [link.textContent, link.attributes.href]), [
    ["MSI Thin GF63", cards[0].url], ["Dell G15", cards[1].url], ["MSI Thin GF63", cards[0].url],
  ]);
  // One photo per product, inside the list item that first names it.
  const [list] = reply.childNodes;
  const photos = elements(reply).filter(node => node.className === "photo");
  assert.equal(photos.length, 2);
  assert.ok(list.childNodes[0].childNodes.includes(photos[0]) && list.childNodes[1].childNodes.includes(photos[1]));
  assert.deepEqual(reply.shownCards, [0, 1]);
});

test("each card in a two-product reply is linked where the reply names it", () => {
  const cards = [
    { title: "Caméra de surveillance Externe XIAOMI CW300 Smart", url: "https://www.tunisianet.com.tn/camera-de-surveillance/76543-camera.html" },
    { title: "Pc Portable Gamer MSI Cyborg 15 A13U / i7-13620H / RTX 3050 4G / 32 Go DDR5 / 512 Go SSD / Noir", url: "https://www.tunisianet.com.tn/pc-portable-tunisie/99812-pc.html" },
  ];
  const text = "The XIAOMI CW300 Smart security camera is 279 DT. The MSI Cyborg 15 A13U gaming laptop with RTX 3050 and 32 GB RAM costs 4859 DT.";
  const spans = findNames(text, nameIndex(cards)).map(span => [text.slice(span.start, span.end), span.card]);
  // Every card is linked, the laptop first at its model name.
  assert.deepEqual([...new Set(spans.map(([, card]) => card))], [0, 1]);
  assert.ok(spans.find(([, card]) => card === 1)[0].includes("Cyborg 15 A13U"));
});
