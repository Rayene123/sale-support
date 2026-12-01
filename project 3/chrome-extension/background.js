import { STORE, CART, CHECKOUT, catalogUrl, catalogPatterns, captureInPage, cartChangeInPage } from "./retailer.js";
import { checkoutInPage } from "./checkout.js";

const HOST = "com.specialist.langgraph";
const STORE_TABS = "https://www.tunisianet.com.tn/*";
const activeReads = new Map();
const prefetched = new Map();
const recentDetails = new Map();
// Pages the backend asked to load ahead for a later read (the next part's first
// search while the model works on this part): used once by the next read of the
// same page, whatever case asks for it, within a minute.
const ahead = new Map();
const AHEAD_MS = 60000;
let cartWork = null;

chrome.runtime.onInstalled.addListener(() => {
  chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: true }).catch(console.error);
  chrome.storage.local.setAccessLevel({ accessLevel: "TRUSTED_CONTEXTS" }).catch(console.error);
});

let nativePort;
let requestSequence = 0;
const waiting = new Map();

function nativeRequest(request) {
  if (!nativePort) {
    const port = chrome.runtime.connectNative(HOST);
    nativePort = port;
    port.onMessage.addListener(response => {
      const entry = waiting.get(response.id);
      if (!entry || entry.port !== port) return;
      waiting.delete(response.id);
      clearTimeout(entry.timeout);
      entry.resolve(response);
    });
    port.onDisconnect.addListener(() => {
      const error = new Error(chrome.runtime.lastError?.message || "Native connection closed.");
      if (nativePort === port) nativePort = undefined;
      for (const [id, entry] of waiting) {
        if (entry.port !== port) continue;
        waiting.delete(id);
        clearTimeout(entry.timeout);
        entry.reject(error);
      }
    });
  }
  const id = ++requestSequence;
  return new Promise((resolve, reject) => {
    const port = nativePort;
    const timeout = setTimeout(() => {
      waiting.delete(id);
      reject(new Error("Native request timed out."));
    }, 600000);
    waiting.set(id, { port, resolve, reject, timeout });
    try {
      port.postMessage({ ...request, id });
    } catch (error) {
      waiting.delete(id);
      clearTimeout(timeout);
      reject(error);
    }
  });
}

async function api(path, { body } = {}) {
  let response;
  try {
    response = await nativeRequest({
      method: body === undefined ? "GET" : "POST",
      path,
      body: body ?? {},
    });
  } catch (cause) {
    const detail = cause.message || "";
    if (/not found|forbidden|not registered/i.test(detail)) {
      throw new Error("Chrome cannot find the Specialist host. Run Install-Specialist.ps1 once in Windows and reload The Specialist.");
    }
    throw new Error("Chrome could not start the Specialist backend (" + detail + "). See .specialist/native-host.log if present.");
  }
  if (response?.status >= 200 && response.status < 300) return response.value;
  const error = new Error(response?.value?.error || "The Specialist backend returned an invalid response.");
  error.status = response?.status;
  throw error;
}

async function waitForTab(tabId) {
  for (let attempt = 0; attempt < 50; attempt++) {
    const tab = await chrome.tabs.get(tabId);
    if (tab.status === "complete" && tab.url) return tab;
    await new Promise(resolve => setTimeout(resolve, 160));
  }
  return null;
}

async function capture(target, kind, preferActive = false, forceFresh = false) {
  const allowed = kind === "cart" ? target === CART : catalogUrl(target) === target;
  if (!allowed) return { error: "unsupported_page" };
  const [active] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
  const existing = await chrome.tabs.query({ url: STORE_TABS });
  let tab = existing.find(candidate => candidate.id === active?.id && candidate.status === "complete")
    || existing.find(candidate => candidate.status === "complete");
  let temporaryId;
  try {
    if (!tab) {
      const temporary = await chrome.tabs.create({ url: target, active: false });
      temporaryId = temporary.id;
      tab = await waitForTab(temporaryId);
    }
    if (!tab?.url || new URL(tab.url).origin !== STORE) return { error: "unavailable" };
    const current = !forceFresh && Boolean(temporaryId || preferActive && tab.id === active?.id) && (
      kind === "cart"
        ? new URL(tab.url).pathname === "/panier"
        : catalogUrl(tab.url) === target
    );
    const [execution] = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      func: captureInPage,
      args: [target, kind, current, catalogPatterns],
    });
    return execution?.result || { error: "unsupported_page" };
  } catch {
    return { error: "unavailable" };
  } finally {
    if (temporaryId !== undefined) await chrome.tabs.remove(temporaryId).catch(() => {});
  }
}

async function runStep(caseId) {
  const path = "/v1/cases/" + caseId;
  const current = await api(path);
  const action = current.pending;
  if (action?.kind !== "page") return current;
  const cache = prefetched.get(caseId) || new Map();
  prefetched.set(caseId, cache);
  const now = Date.now();
  for (const [url, item] of cache) {
    if (now - item.at > 15000 || url !== action.url && !current.prefetch_urls?.includes(url)) cache.delete(url);
  }
  for (const [url, item] of recentDetails) {
    if (now - item.at > 15000) recentDetails.delete(url);
  }
  for (const [url, item] of ahead) {
    if (now - item.at > AHEAD_MS) ahead.delete(url);
  }
  const fresh = action.operation !== "browse";
  const reuse = action.operation === "inspect" && action.reason !== "inspect_fresh_listing" &&
    action.reason !== "inspect_current_page" && !action.reason.startsWith("retry_");
  // Pages loaded ahead of time are kept for the next case that asks for them.
  function load(url, canReuse = reuse) {
    const recent = canReuse && recentDetails.get(url);
    if (recent) {
      cache.set(url, recent);
      return recent;
    }
    const started = performance.now();
    const item = { at: Date.now(), result: capture(url, "catalog", false, fresh).then(result => ({
      ...result, captured_at: new Date().toISOString(), duration_ms: Math.round(performance.now() - started),
    })) };
    cache.set(url, item);
    if (canReuse) {
      // Share the read while it is still loading, so a case that asks for the
      // same page next waits for it instead of fetching it again.
      recentDetails.set(url, item);
      if (recentDetails.size > 24) recentDetails.delete(recentDetails.keys().next().value);
      void item.result.then(result => {
        if (!result.html && recentDetails.get(url) === item) recentDetails.delete(url);
      });
    }
    return item;
  }
  // A page loaded ahead serves this read once, unless the backend asked for a fresh look.
  const reason = String(action.reason || "");
  const early = reason === "inspect_fresh_listing" || reason === "inspect_current_page" || reason.startsWith("retry_") ? null : ahead.get(action.url);
  ahead.delete(action.url);
  const read = early?.result || (reuse && cache.get(action.url)?.result) || load(action.url).result;
  for (const url of current.prefetch_urls || []) {
    if (!cache.has(url) && !recentDetails.has(url)) ahead.set(url, load(url, true));
  }
  const result = await read;
  cache.delete(action.url);
  try {
    const updated = await api(path + "/observe", { body: {
      case_id: caseId,
      revision: action.revision,
      action_id: action.action_id,
      url: action.url,
      captured_at: new Date().toISOString(),
      ...result,
    } });
    if (updated.pending?.kind !== "page") prefetched.delete(caseId);
    return updated;
  } catch (error) {
    if (error.status === 400) {
      const updated = await api(path);
      if (updated.pending?.action_id !== action.action_id) return updated;
    }
    throw error;
  }
}

function step(caseId) {
  if (!activeReads.has(caseId)) {
    activeReads.set(caseId, runStep(caseId).finally(() => activeReads.delete(caseId)));
  }
  return activeReads.get(caseId);
}

async function cartRequest(checkout, prior, review) {
  const result = await capture(CART, "cart");
  if (!result.html) {
    throw new Error("Tunisianet’s cart could not be read. Open the retailer cart and try again.");
  }
  if (!checkout) return api("/v1/cart", { body: { html: result.html, prior_id: prior || null } });
  const checked = await api("/v1/cart/" + prior + "/checkout", {
    body: { html: result.html, review_id: review },
  });
  if (checked.status === "handoff" && checked.snapshot.checkout_url === CHECKOUT) {
    try {
      await chrome.tabs.create({ url: checked.snapshot.checkout_url, active: true });
    } catch {
      throw new Error("Chrome could not open checkout. Refresh the cart and try again.");
    }
  }
  return checked;
}

function processCart(checkout, prior, review) {
  if (cartWork) {
    if (checkout) throw new Error("The cart is already being checked. Try again in a moment.");
    return cartWork;
  }
  cartWork = cartRequest(checkout, prior, review).finally(() => { cartWork = null; });
  return cartWork;
}

// Add or remove what the assistant asked for, in a Tunisianet tab, then read
// the cart so the assistant reports what it holds now.
async function changeCart(items) {
  const wanted = (items || []).filter(item => catalogUrl(item?.url) === item?.url).slice(0, 5);
  const [active] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
  const tabs = await chrome.tabs.query({ url: STORE_TABS });
  let tab = tabs.find(candidate => candidate.id === active?.id && candidate.status === "complete") || tabs.find(candidate => candidate.status === "complete");
  let temporaryId;
  try {
    if (!tab) {
      temporaryId = (await chrome.tabs.create({ url: CART, active: false })).id;
      tab = await waitForTab(temporaryId);
    }
    if (!tab) throw new Error("no store tab");
    const [execution] = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      func: cartChangeInPage,
      args: [wanted, catalogPatterns],
    });
    return execution?.result || [];
  } catch {
    return wanted.map(item => ({ id: String(item.id), ok: false, error: "the browser could not reach Tunisianet" }));
  } finally {
    if (temporaryId !== undefined) await chrome.tabs.remove(temporaryId).catch(() => {});
  }
}

// The assistant may ask for the cart, or to change it, at any step of a turn.
async function settleCart(turn) {
  for (let reads = 0; ["cart", "cart_change"].includes(turn.pending) && reads < 6; reads += 1) {
    const started = performance.now();
    if (turn.pending === "cart_change") {
      const changes = await changeCart(turn.cart_change?.items);
      const cart = await capture(CART, "cart", false, true);
      turn = await api("/v1/turns/" + turn.turn_id + "/resume", {
        body: { kind: "cart_change", html: cart.html ?? null, changes, duration_ms: Math.min(60000, Math.round(performance.now() - started)) },
      });
      continue;
    }
    const cart = await capture(CART, "cart");
    turn = await api("/v1/turns/" + turn.turn_id + "/resume", {
      body: { kind: "cart", html: cart.html ?? null, duration_ms: Math.round(performance.now() - started) },
    });
  }
  return turn;
}

// ---- the agent's checkout -----------------------------------------------------
// It runs on the checkout tab Tunisianet itself opened, one step at a time:
// fill the step from the saved profile, press the step's Continue, wait for
// the page, and stop at the payment step for the shopper's choice.

const pause = ms => new Promise(resolve => setTimeout(resolve, ms));

async function checkoutTab() {
  const tabs = await chrome.tabs.query({ url: CHECKOUT + "*" });
  return tabs.find(tab => tab.active) || tabs[0] || null;
}

async function settled(tabId, timeout = 20000) {
  await pause(700);
  for (const started = Date.now(); Date.now() - started < timeout; await pause(200)) {
    const tab = await chrome.tabs.get(tabId).catch(() => null);
    if (!tab) return null;
    if (tab.status === "complete") return tab;
  }
  return chrome.tabs.get(tabId).catch(() => null);
}

async function inCheckout(tabId, action, profile = null, choice = null) {
  const [execution] = await chrome.scripting.executeScript({
    target: { tabId },
    func: checkoutInPage,
    args: [action, profile, choice],
  });
  return execution?.result || { error: "no_result" };
}

async function fillCheckout(profile, consent) {
  const tab = await checkoutTab();
  if (!tab) throw new Error("The Tunisianet checkout tab is not open. Press Buy it for me again.");
  const done = [];
  let last = null;
  for (let round = 0; round < 8; round += 1) {
    if (!(await settled(tab.id))) throw new Error("The checkout tab was closed.");
    const result = await inCheckout(tab.id, "fill", profile, { consent });
    if (result.error === "not_checkout") throw new Error("The checkout tab left the Tunisianet checkout.");
    if (result.step === "payment" || result.needs?.length || result.error || !result.clicked) return { ...result, done };
    // The same step twice means the page refused what was sent: show its message.
    if (last === result.step) return { ...result, clicked: false, needs: result.errors.length ? result.errors : ["Check this step on the page"], done };
    last = result.step;
    done.push(result.step);
  }
  return { ...(await inCheckout(tab.id, "read")), done };
}

async function placeOrder(payment, consent) {
  const tab = await checkoutTab();
  if (!tab) throw new Error("The Tunisianet checkout tab is not open.");
  const result = await inCheckout(tab.id, "place", null, { payment, consent });
  if (!result.placed) return result;
  const after = await settled(tab.id, 30000);
  const url = after?.url || "";
  // Without the tabs permission another site's address is hidden: that is the bank's payment page.
  if (url.startsWith(STORE) && /confirmation/i.test(url)) return { status: "placed", url };
  if (url.startsWith(CHECKOUT)) return { status: "checkout", ...(await inCheckout(tab.id, "read")) };
  return { status: "payment" };
}

function runId(value) {
  if (!/^[a-f0-9]{32}$/.test(value)) throw new Error("This run ID is invalid.");
  return value;
}

async function handle(message) {
  switch (message.type) {
    case "connect":
    case "health": return api("/v1/health");
    case "chat": {
      let startUrl = null;
      if (/\b(?:this|current) (?:tab|page)\b|\b(?:cette page|cet onglet)\b/i.test(message.text)) {
        const [active] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
        startUrl = catalogUrl(active?.url);
        if (!startUrl) throw new Error("Switch to a Tunisianet product or catalog tab first.");
      }
      // A new message starts its own turn: it never carries a case id.
      const turn = await api("/v1/turn", { body: {
        message: message.text,
        start_url: startUrl,
        prior_turn_id: message.turnId ? runId(message.turnId) : null,
      } });
      return settleCart(turn);
    }
    case "turn": return api("/v1/turns/" + runId(message.turnId));
    case "stopTurn": return api("/v1/turns/" + runId(message.turnId) + "/cancel", { body: {} });
    case "get": return api("/v1/cases/" + runId(message.id));
    case "step": return step(runId(message.id));
    case "cancel":
      prefetched.delete(message.id);
      return api("/v1/cases/" + runId(message.id) + "/cancel", { body: {} });
    case "response":
      if (message.turnId) return settleCart(await api("/v1/turns/" + runId(message.turnId) + "/resume", {
        body: { kind: "case", case_id: runId(message.id) },
      }));
      return api("/v1/cases/" + runId(message.id) + "/response");
    case "trace": {
      const section = { cart: "cart", turn: "turns" }[message.kind] || "cases";
      return api("/v1/" + section + "/" + runId(message.id) + "/trace");
    }
    case "review": return processCart(false, message.prior ? runId(message.prior) : null);
    case "checkout": return processCart(true, runId(message.id), message.review);
    case "checkoutFill": return fillCheckout(message.profile || {}, Boolean(message.consent));
    case "checkoutPlace": return placeOrder(String(message.payment || ""), Boolean(message.consent));
    case "openCart": {
      await chrome.tabs.create({ url: CART, active: true });
      return true;
    }
    default: throw new Error("Unknown extension request.");
  }
}

chrome.runtime.onMessage.addListener((message, sender, respond) => {
  // Only the extension's own pages: the side panel and the control room.
  const page = String(sender.url || "").split("?")[0];
  if (sender.id !== chrome.runtime.id || ![chrome.runtime.getURL("panel.html"), chrome.runtime.getURL("control.html")].includes(page)) return;
  handle(message).then(
    value => respond({ ok: true, value }),
    error => respond({ ok: false, error: error.message, status: error.status }),
  );
  return true;
});
