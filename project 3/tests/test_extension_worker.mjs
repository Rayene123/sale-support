import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFile } from "node:fs/promises";
import { test } from "node:test";

import { CART, CHECKOUT, STORE, catalogPatterns, catalogUrl, captureInPage } from "../chrome-extension/retailer.js";

const EXTENSION = "dokmblpnaaemhmjpoeghookcbcgpcgdm";
const PANEL = "chrome-extension://" + EXTENSION + "/panel.html";
const ID = "f".repeat(32);
const browserCalls = [];
const bridgeCalls = [];
const cartCapture = "<div class='cart-grid'>cart snapshot</div>";
let checkoutStatus = "changed";
let onMessage;
let nativeFailure = null;
let bridgeReply = null;
let checkoutReplies = [];

globalThis.chrome = {
  runtime: {
    id: EXTENSION,
    onInstalled: { addListener() {} },
    onMessage: { addListener(handler) { onMessage = handler; } },
    getURL: path => "chrome-extension://" + EXTENSION + "/" + path,
    connectNative(host) {
      assert.equal(host, "com.specialist.langgraph");
      let receive;
      let disconnect;
      const port = {
        onMessage: { addListener(listener) { receive = listener; } },
        onDisconnect: { addListener(listener) { disconnect = listener; } },
        postMessage(request) {
          bridgeCalls.push([request.path, request.body, request.method]);
          if (nativeFailure) {
            chrome.runtime.lastError = { message: nativeFailure.message };
            disconnect();
            delete chrome.runtime.lastError;
            return;
          }
          const value = bridgeReply ? bridgeReply(request) : request.path === "/v1/health" ? { ready: true } : {
            status: checkoutStatus, snapshot: { checkout_url: CHECKOUT },
          };
          receive({ id: request.id, status: 200, value });
        },
      };
      return port;
    },
  },
  storage: { local: {
    async get() { return { pairingCode: "test" }; },
    async set(state) { browserCalls.push(["persist", state]); },
  } },
  tabs: {
    async query(selection) {
      browserCalls.push(["query", selection]);
      return [{ id: 9, status: "complete", url: CART }];
    },
    async create(settings) { browserCalls.push(["open", settings]); return { id: 10 }; },
    async get(id) { return { id, status: "complete", url: CHECKOUT }; },
  },
  scripting: {
    async executeScript({ func, args }) {
      if (func.name === "cartChangeInPage") {
        browserCalls.push(["cartChange", args]);
        return [{ result: args[0].map(item => ({ id: item.id, ok: true })) }];
      }
      if (func.name === "checkoutInPage") {
        browserCalls.push(["checkout", args]);
        return [{ result: checkoutReplies.shift() }];
      }
      browserCalls.push(["capture", args]);
      return [{ result: { html: cartCapture } }];
    },
  },
};

await import("../chrome-extension/background.js");

function send(message) {
  return new Promise(resolve => onMessage(message, { id: chrome.runtime.id, url: PANEL }, resolve));
}

test("manifest declares the side panel and narrow shopping and local service origins", async () => {
  const file = new URL("../chrome-extension/manifest.json", import.meta.url);
  const manifest = JSON.parse(await readFile(file, "utf8"));
  assert.equal(manifest.manifest_version, 3);
  assert.equal(manifest.side_panel.default_path, "panel.html");
  assert.deepEqual(manifest.host_permissions, [STORE + "/*"]);
  assert.ok(manifest.permissions.includes("nativeMessaging"));
  // The cart watcher runs only on the store's own pages.
  for (const script of manifest.content_scripts) assert.deepEqual(script.matches, [STORE + "/*"]);
  const hash = createHash("sha256").update(Buffer.from(manifest.key, "base64")).digest("hex");
  assert.equal([...hash.slice(0, 32)].map(char => String.fromCharCode(97 + parseInt(char, 16))).join(""), EXTENSION);
});

test("catalog normalization preserves graph scope and canonical query encoding", () => {
  assert.equal(catalogUrl(CART), null);
  assert.equal(catalogUrl(CHECKOUT), null);
  assert.equal(catalogUrl(STORE + "/recherche?s=ssd+1+to&tracking=ignored&page=2"),
    STORE + "/recherche?s=ssd+1+to&page=2");
  assert.equal(catalogUrl(STORE + "/recherche?s=a~b*c"), STORE + "/recherche?s=a~b%2Ac");
  assert.equal(catalogUrl("https://example.com/379-disques-ssd"), null);
});

test("checkout goes to the retailer only when the graph approves the newly read cart", async () => {
  const message = { type: "checkout", id: ID, review: "9".repeat(64) };
  assert.equal((await send(message)).value.status, "changed");
  assert.equal(browserCalls.filter(([operation]) => operation === "open").length, 0);
  checkoutStatus = "handoff";
  assert.equal((await send(message)).value.status, "handoff");
  assert.deepEqual(browserCalls.filter(([operation]) => operation === "open"), [
    ["open", { url: CHECKOUT, active: true }],
  ]);
  assert.equal(bridgeCalls.length, 2);
  for (const [url, body] of bridgeCalls) {
    assert.match(url, new RegExp("/v1/cart/" + ID + "/checkout$"));
    assert.deepEqual(body, { html: cartCapture, review_id: message.review });
  }
});

test("Connect starts the native backend without loopback or a pairing code", async () => {
  const before = bridgeCalls.length;
  const result = await send({ type: "connect" });
  assert.deepEqual(result, { ok: true, value: { ready: true } });
  assert.deepEqual(bridgeCalls.slice(before), [["/v1/health", {}, "GET"]]);
});

test("catalog accepts new departments, brands and facets while keeping retailer scope", () => {
  assert.equal(catalogUrl(STORE + "/cafetiere-tunisie/93269-machine-a-cafe.html?utm_source=x"),
    STORE + "/cafetiere-tunisie/93269-machine-a-cafe.html");
  assert.equal(catalogUrl(STORE + "/255_krups?page=2&q=Couleur-Noir"),
    STORE + "/255_krups?q=Couleur-Noir&page=2");
  assert.equal(catalogUrl(STORE + "/refrigerateur-tunisie/75979-example.html"),
    STORE + "/refrigerateur-tunisie/75979-example.html");
  assert.equal(catalogUrl(STORE + "/cart%2fsecret/75979-example.html"), null);
  assert.equal(catalogUrl(STORE + "/commande"), null);
});

test("a missing native host reports the setup step", async () => {
  nativeFailure = new Error("Specified native messaging host not found.");
  try {
    const reply = await send({ type: "connect" });
    assert.equal(reply.ok, false);
    assert.match(reply.error, /Install-Specialist\.ps1/);
  } finally {
    nativeFailure = null;
  }
});

test("conversation result sends the exact child case ID and preserves the next case", async () => {
  const turnId = "a".repeat(32);
  const another = { case_id: "b".repeat(32), requirements: { query: "bouilloire" } };
  bridgeReply = request => {
    assert.equal(request.path, "/v1/turns/" + turnId + "/resume");
    assert.deepEqual(request.body, { kind: "case", case_id: ID });
    return { pending: "case", turn_id: turnId, case: another };
  };
  try {
    assert.deepEqual((await send({ type: "response", id: ID, turnId })).value.case, another);
  } finally {
    bridgeReply = null;
  }
});

test("a current availability check bypasses the inspection cache", async () => {
  const url = STORE + "/cafetiere-tunisie/93269-machine-a-cafe.html";
  let action = 0;
  bridgeReply = request => {
    if (request.method === "GET") {
      action += 1;
      return { pending: {
        kind: "page", operation: "inspect", reason: action === 1 ? "verify_promising_offer" : "inspect_fresh_listing",
        url, action_id: String(action), revision: 1,
      } };
    }
    assert.equal(request.body.action_id, String(action));
    return { status: "complete" };
  };
  try {
    const before = browserCalls.filter(([kind]) => kind === "capture").length;
    assert.equal((await send({ type: "step", id: ID })).value.status, "complete");
    assert.equal((await send({ type: "step", id: ID })).value.status, "complete");
    const captures = browserCalls.filter(([kind]) => kind === "capture").slice(before);
    assert.equal(captures.length, 2);
    assert.deepEqual(captures[1][1].slice(0, 3), [url, "catalog", false]);
  } finally {
    bridgeReply = null;
  }
});

test("a page loaded ahead for the next part serves its first read once", async () => {
  const first = STORE + "/recherche?s=pc+portable";
  const next = STORE + "/recherche?s=souris";
  const pending = [
    { kind: "page", operation: "browse", reason: "assistant_read_listing", url: first, action_id: "a1", revision: 1 },
    { kind: "page", operation: "browse", reason: "assistant_read_listing", url: next, action_id: "a2", revision: 1 },
    { kind: "page", operation: "browse", reason: "assistant_read_listing", url: next, action_id: "a3", revision: 1 },
  ];
  let step = 0;
  bridgeReply = request => {
    if (request.method === "GET") {
      step += 1;
      return { pending: pending[step - 1], prefetch_urls: step === 1 ? [next] : [] };
    }
    return { status: "complete" };
  };
  try {
    const before = browserCalls.filter(([kind]) => kind === "capture").length;
    await send({ type: "step", id: ID });
    await send({ type: "step", id: "e".repeat(32) });
    const urls = () => browserCalls.filter(([kind]) => kind === "capture").slice(before).map(([, args]) => args[0]);
    // The next part's search was loaded once, ahead, and its read used that load.
    assert.deepEqual(urls(), [first, next]);
    // A later read of the same page loads it again.
    await send({ type: "step", id: "d".repeat(32) });
    assert.deepEqual(urls(), [first, next, next]);
  } finally {
    bridgeReply = null;
  }
});
test("catalog capture keeps current retailer category links and drops foreign navigation", async () => {
  const url = STORE + "/recherche?s=tondeuse";
  const html = "<main><div id=\"js-product-list\"></div></main>";
  const root = { tagName: "MAIN", attributes: [], outerHTML: html, querySelectorAll: () => [] };
  const link = (href, label) => ({ getAttribute: () => href, textContent: label });
  const previous = { document: globalThis.document, location: globalThis.location };
  globalThis.location = new URL(url);
  globalThis.document = {
    querySelector: selector => selector === "#main" ? { cloneNode: () => root } : null,
    querySelectorAll: () => [
      link("/998-tondeuses?ignored=value", "Tondeuses"),
      link("https://example.org/997-tondeuses", "Foreign"),
      link("/catalogue/974-produit.html", "A product"),
    ],
    createElement: kind => kind === "a" ? {
      get outerHTML() { return '<a href="' + this.href + '">' + this.textContent + "</a>"; },
    } : {
      links: [],
      setAttribute() {},
      append(node) { this.links.push(node); },
      get outerHTML() { return '<nav data-specialist-categories="">' + this.links.map(node => node.outerHTML).join("") + "</nav>"; },
    },
  };
  try {
    const result = await captureInPage(url, "catalog", true, catalogPatterns);
    assert.equal(result.html, html + '<nav data-specialist-categories=""><a href="' + STORE + '/998-tondeuses">Tondeuses</a></nav>');
  } finally {
    Object.assign(globalThis, previous);
  }
});

test("the agent fills checkout step by step and stops at payment for the shopper", async () => {
  checkoutReplies = [
    { step: "personal-information", clicked: true, errors: [] },
    { step: "addresses", clicked: true, errors: [] },
    { step: "delivery", clicked: true, errors: [] },
    { step: "payment", errors: [], payments: [{ id: "payment-option-1", label: "Paiement à la livraison" }] },
  ];
  const before = browserCalls.length;
  const profile = { firstName: "A", lastName: "B" };
  const result = (await send({ type: "checkoutFill", profile, consent: true })).value;
  assert.equal(result.step, "payment");
  assert.deepEqual(result.done, ["personal-information", "addresses", "delivery"]);
  const calls = browserCalls.slice(before).filter(([kind]) => kind === "checkout");
  assert.equal(calls.length, 4);
  for (const [, args] of calls) assert.deepEqual(args, ["fill", profile, { consent: true }]);
});

test("a step the page refuses twice is handed back with the page's message", async () => {
  checkoutReplies = [
    { step: "addresses", clicked: true, errors: [] },
    { step: "addresses", clicked: true, errors: ["Code postal invalide"] },
  ];
  const result = (await send({ type: "checkoutFill", profile: {}, consent: false })).value;
  assert.equal(result.clicked, false);
  assert.deepEqual(result.needs, ["Code postal invalide"]);
});

test("the order is placed only by the place request, with the chosen payment", async () => {
  checkoutReplies = [{ step: "payment", placed: true, errors: [] }];
  const before = browserCalls.length;
  const result = (await send({ type: "checkoutPlace", payment: "payment-option-1", consent: true })).value;
  const calls = browserCalls.slice(before).filter(([kind]) => kind === "checkout");
  assert.deepEqual(calls[0], ["checkout", ["place", null, { payment: "payment-option-1", consent: true }]]);
  // The tab is still on the checkout address in this stand-in, so only a read follows.
  assert.deepEqual(calls.slice(1).map(([, args]) => args[0]), ["read"]);
  assert.equal(result.status, "checkout");
});

test("a cart change from the assistant is made in a store tab, then the cart is read for it", async () => {
  const turnId = "c".repeat(32);
  const product = STORE + "/tapis-souris-tunisie/23478-tapis-souris-noir.html";
  const items = [
    { action: "add", id: "23478", url: product, quantity: 1 },
    { action: "add", id: "666", url: "https://evil.example/666-x.html", quantity: 1 },
  ];
  const resumed = [];
  bridgeReply = request => {
    if (request.path === "/v1/turn") return { turn_id: turnId, pending: "cart_change", cart_change: { items } };
    resumed.push(request.body);
    return { turn_id: turnId, pending: null, reply: "Added." };
  };
  const before = browserCalls.length;
  try {
    const turn = (await send({ type: "chat", text: "add it to my cart" })).value;
    assert.equal(turn.reply, "Added.");
  } finally {
    bridgeReply = null;
  }
  // Only the store's own product page reaches the page script.
  const changes = browserCalls.slice(before).filter(([kind]) => kind === "cartChange");
  assert.deepEqual(changes.map(([, args]) => args[0]), [[items[0]]]);
  assert.equal(resumed.length, 1);
  assert.equal(resumed[0].kind, "cart_change");
  assert.equal(resumed[0].html, cartCapture);
  assert.deepEqual(resumed[0].changes, [{ id: "23478", ok: true }]);
});
