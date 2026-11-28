import { STORE, CART, CHECKOUT, catalogUrl, catalogPatterns, captureInPage } from "./retailer.js";

const HOST = "com.specialist.langgraph";
const STORE_TABS = "https://www.tunisianet.com.tn/*";
const activeReads = new Map();
const prefetched = new Map();
const recentDetails = new Map();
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
    }, 32000);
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
      throw new Error("Chrome cannot find the Specialist host. Run Install-Specialist.ps1 once in Windows and reload The Specialist 0.5.0.");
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
  const fresh = action.reason === "inspect_fresh_listing" || action.operation === "recheck";
  const reuse = action.operation === "inspect" && !fresh &&
    action.reason !== "inspect_current_page" && !action.reason.startsWith("retry_");
  function load(url) {
    const canReuse = reuse;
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
      void item.result.then(result => {
        if (result.html) recentDetails.set(url, item);
        if (recentDetails.size > 24) recentDetails.delete(recentDetails.keys().next().value);
      });
    }
    return item;
  }
  const read = (reuse && cache.get(action.url)?.result) ||
    (action.reason === "inspect_current_page" ? capture(action.url, "catalog", true) : load(action.url).result);
  for (const url of current.prefetch_urls || []) {
    if (!cache.has(url)) load(url);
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
      const turn = await api("/v1/turn", { body: {
        message: message.text,
        case_id: message.id ? runId(message.id) : null,
        start_url: startUrl,
        prior_turn_id: message.turnId ? runId(message.turnId) : null,
      } });
      if (turn.pending !== "cart") return turn;
      const started = performance.now();
      const cart = await capture(CART, "cart");
      return api("/v1/turns/" + turn.turn_id + "/resume", {
        body: { kind: "cart", html: cart.html ?? null, duration_ms: Math.round(performance.now() - started) },
      });
    }
    case "get": return api("/v1/cases/" + runId(message.id));
    case "step": return step(runId(message.id));
    case "cancel":
      prefetched.delete(message.id);
      return api("/v1/cases/" + runId(message.id) + "/cancel", { body: {} });
    case "response":
      if (message.turnId) return api("/v1/turns/" + runId(message.turnId) + "/resume", {
        body: { kind: "case", case_id: runId(message.id) },
      });
      return api("/v1/cases/" + runId(message.id) + "/response");
    case "trace": {
      const section = { cart: "cart", turn: "turns" }[message.kind] || "cases";
      return api("/v1/" + section + "/" + runId(message.id) + "/trace");
    }
    case "review": return processCart(false, message.prior ? runId(message.prior) : null);
    case "checkout": return processCart(true, runId(message.id), message.review);
    case "openCart": {
      await chrome.tabs.create({ url: CART, active: true });
      return true;
    }
    default: throw new Error("Unknown extension request.");
  }
}

chrome.runtime.onMessage.addListener((message, sender, respond) => {
  if (sender.id !== chrome.runtime.id || sender.url !== chrome.runtime.getURL("panel.html")) return;
  handle(message).then(
    value => respond({ ok: true, value }),
    error => respond({ ok: false, error: error.message, status: error.status }),
  );
  return true;
});
