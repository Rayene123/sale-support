import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFile } from "node:fs/promises";
import { test } from "node:test";

import { CART, CHECKOUT, STORE, catalogUrl } from "../chrome-extension/retailer.js";
import { stepCaption } from "../chrome-extension/graph-view.js";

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

globalThis.chrome = {
  runtime: {
    id: EXTENSION,
    onInstalled: { addListener() {} },
    onMessage: { addListener(handler) { onMessage = handler; } },
    getURL: () => PANEL,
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
  },
  scripting: {
    async executeScript({ args }) {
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

test("the graph caption surfaces actual rejected checks", () => {
  assert.match(stepCaption({
    nodes: ["step"], reason: "0 verified", failed_checks: ["interface_mismatch"],
  }), /interface doesn’t match/);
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
