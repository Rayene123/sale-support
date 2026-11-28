import { buildGraph, stepCaption } from "./graph-view.js";
import { STORE } from "./retailer.js";

const $ = id => document.getElementById(id);
const composer = $("chat-form");
const input = $("chat-text");
const connectButton = $("show-connection");
const runPicker = $("runs");
const slider = $("graph-step");
const nav = [...document.querySelectorAll("[data-view]")];
const fieldLabels = {
  capacity_gb: "Capacity", price_millimes: "Price", interface: "Interface", form_factor: "Form factor", in_stock: "Stock",
};
const terminal = new Set(["complete", "inconclusive", "cancelled"]);
let online = false;
let page = "research";
let caseState;
let cartState;
let recentRuns = [];
let busy = false;
let sending = false;
let messages = [];
let readingCart = false;
let compareInProgress = false;
let checkoutOpened = false;
let selectedTrace;
let drawnGraph;
let traceVersion = 0;
let composingReply;
let activeTurn;
let lastTurn;

async function send(type, data = {}) {
  const result = await chrome.runtime.sendMessage({ type, ...data });
  if (!result?.ok) {
    const error = new Error(result?.error || "The extension service did not answer.");
    error.status = result?.status;
    throw error;
  }
  return result.value;
}

function element(name, text, className) {
  const node = document.createElement(name);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function retailerLink(url, label) {
  try {
    const target = new URL(url);
    if (target.origin !== STORE || target.username || target.password) return null;
    const link = element("a", label);
    link.href = target.href;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    return link;
  } catch {
    return null;
  }
}

function sayError(error) {
  $("error").textContent = error?.message || "";
  $("error").hidden = !error;
  if (error?.status === 401) showConnection(false);
}

function showConnection(ready) {
  online = ready;
  connectButton.dataset.online = String(ready);
  connectButton.querySelector("span").textContent = ready ? "Connected" : "Connect";
}

async function remember(id, kind, label) {
  if (!id || recentRuns.some(run => run.id === id)) return;
  recentRuns = [{ id, kind, label }, ...recentRuns].slice(0, 12);
  await chrome.storage.local.set({ recentRuns });
  populateRuns(id);
}

function populateRuns(preferred = runPicker.value) {
  runPicker.replaceChildren();
  for (const run of recentRuns) {
    const option = element("option", run.label + " · " + run.id.slice(0, 6));
    option.value = run.id;
    runPicker.append(option);
  }
  runPicker.disabled = !recentRuns.length;
  if (recentRuns.some(run => run.id === preferred)) runPicker.value = preferred;
}

function selectView(next) {
  page = next;
  for (const button of nav) {
    const active = button.dataset.view === page;
    button.setAttribute("aria-pressed", String(active));
    $(button.dataset.view).hidden = !active;
  }
  sayError();
  if (online && page === "cart" && !checkoutOpened) readCart();
  if (online && page === "graph") loadTrace();
}

function scrollChat() {
  const conversation = $("conversation");
  conversation.scrollTop = conversation.scrollHeight;
}

function chatBubble(message) {
  const bubble = element("article", undefined, "message " + message.role);
  if (message.role === "assistant") bubble.append(element("span", "The Specialist", "speaker"));
  bubble.append(element("p", message.text));
  if (message.turnId) {
    const trace = element("button", "View trace", "text-action");
    trace.type = "button";
    trace.addEventListener("click", async () => {
      await remember(message.turnId, "turn", message.label || "Conversation turn");
      populateRuns(message.turnId);
      selectView("graph");
    });
    bubble.append(trace);
  }
  for (const card of message.cards || []) bubble.append(productCard(card));
  if (message.unverified?.length) {
    const report = element("details", undefined, "unverified");
    report.append(element("summary", "Unconfirmed requirements"));
    const reasons = element("ul", undefined, "evidence");
    for (const text of message.unverified) reasons.append(element("li", text));
    report.append(reasons);
    bubble.append(report);
  }
  return bubble;
}

function refreshChat() {
  $("welcome").hidden = !!messages.length || !!caseState;
  $("send-message").disabled = sending || busy || !input.value.trim();
  $("new-chat").hidden = !messages.length && !caseState;
  $("new-chat").disabled = sending || busy;
}

async function appendMessage(role, text, key = crypto.randomUUID(), evidence = {}) {
  if (messages.some(message => message.key === key)) return;
  const message = { role, text, key, ...evidence };
  messages = [...messages, message].slice(-80);
  const thread = $("messages");
  thread.append(chatBubble(message));
  if (thread.childElementCount > 80) thread.firstElementChild.remove();
  refreshChat();
  scrollChat();
  await chrome.storage.local.set({ chatMessages: messages });
}

function labelFor(field) {
  const words = field.replace(/^spec_/, "").replaceAll("_", " ");
  return fieldLabels[field] || words.charAt(0).toUpperCase() + words.slice(1);
}

function factValue(fact) {
  if (fact.field === "price_millimes") {
    return (fact.value / 1000).toLocaleString("en-TN", {
      minimumFractionDigits: 3, maximumFractionDigits: 3,
    }) + " TND";
  }
  if (fact.field === "availability") {
    return { in_stock: "In stock", on_order: "On order", arriving: "Arriving", unavailable: "Unavailable" }[fact.value] || "Availability unknown";
  }
  if (fact.field === "in_stock") return fact.value ? "In stock" : "Out of stock";
  if (fact.field === "capacity_gb") return fact.value + " GB";
  return String(fact.value);
}

function productCard(card) {
  const product = element("article", undefined, "surface product-card");
  const title = element("h3");
  const link = retailerLink(card.url, card.title);
  title.append(link || document.createTextNode(card.title));
  product.append(title);

  const price = card.facts.find(fact => fact.field === "price_millimes");
  const stock = card.facts.find(fact => fact.field === "availability") ||
    card.facts.find(fact => fact.field === "in_stock");
  const meta = element("div", undefined, "product-state");
  if (price) meta.append(element("strong", factValue(price), "product-price"));
  if (stock) meta.append(element("span", factValue(stock), (stock.value === true || stock.value === "in_stock") ? "availability in-stock" : "availability"));
  if (meta.childElementCount) product.append(meta);

  const specs = card.facts.filter(fact => !["price_millimes", "in_stock", "availability"].includes(fact.field));
  if (specs.length) {
    const list = element("dl", undefined, "product-specs");
    for (const fact of specs.slice(0, 3)) {
      list.append(element("dt", labelFor(fact.field)), element("dd", factValue(fact)));
    }
    product.append(list);
  }
  if (card.facts.length) {
    const detail = element("details");
    detail.append(element("summary", "Listing evidence"));
    const evidence = element("ul", undefined, "evidence");
    for (const fact of card.facts) {
      const item = element("li", labelFor(fact.field) + " · " + fact.excerpt);
      const source = retailerLink(fact.url, "Source · " + new Date(fact.captured_at).toLocaleString());
      if (source) item.append(source);
      evidence.append(item);
    }
    detail.append(evidence);
    product.append(detail);
  }
  return product;
}

function resultEvidence(state) {
  const requested = new Set([
    ...(state.requirements.attributes || []).map(attr => "spec_" + attr.key),
    ...["capacity_gb", "interface", "form_factor"].filter(field => state.requirements[field] != null),
  ]);
  if (state.requirements.require_in_stock) requested.add("in_stock");
  if (state.requirements.max_price_millimes != null) requested.add("price_millimes");
  const offers = new Map(state.offers.map(offer => [offer.listing_id, offer]));
  const cards = state.match_ids.map(id => offers.get(id)).filter(Boolean).map(offer => {
    const evidence = new Map(offer.evidence.map(fact => [fact.id, fact]));
    const facts = state.findings.filter(item => item.listing_id === offer.listing_id &&
      item.verdict === "pass" && item.field !== "product_title")
      .sort((a, b) => Number(requested.has(b.field)) - Number(requested.has(a.field)))
      .map(item => evidence.get(item.evidence_ids[0])).filter(Boolean);
    return { title: offer.title, url: offer.url, facts: facts.slice(0, 20) };
  });
  const failed = new Set(state.findings.filter(item => item.verdict === "fail").map(item => item.listing_id));
  const relevant = new Set(state.findings.filter(item =>
    item.field === "product_title" && item.verdict === "pass").map(item => item.listing_id));
  const titles = new Map(state.offers.map(offer => [offer.listing_id, offer.title]));
  const unverified = [...new Set(state.findings.filter(item => item.verdict === "unknown" &&
    requested.has(item.field) && !failed.has(item.listing_id) && relevant.has(item.listing_id) && titles.has(item.listing_id))
    .map(item => titles.get(item.listing_id) + " · " + labelFor(item.field)))].slice(0, 5);
  return { cards, unverified };
}

function renderResearch() {
  const state = caseState;
  if (!state) return;
  refreshChat();
  const done = terminal.has(state.status);
  $("case-progress").hidden = done || state.pending?.kind === "clarification";
  $("case-status").textContent = busy ? "Checking Tunisianet…" : "Search paused";
  $("cancel").hidden = done;
  $("continue").hidden = busy || state.pending?.kind !== "page";
  if (done && !busy && !messages.some(message => message.key === state.case_id + ":" + state.revision + ":" + state.status)) {
    $("case-progress").hidden = false;
    $("case-status").textContent = "Reply pending";
    $("continue").hidden = false;
  }
  const pending = state.pending?.kind === "clarification" ? state.pending : null;
  if (pending) void appendMessage("assistant", pending.question, pending.action_id, { turnId: activeTurn });
}

async function finishResearch(state) {
  const version = state.case_id + ":" + state.revision + ":" + state.status;
  if (messages.some(message => message.key === version) || composingReply === version) return;
  composingReply = version;
  const turnId = activeTurn;
  try {
    const response = await send("response", { id: state.case_id, turnId });
    if (caseState?.case_id !== state.case_id) return;
    if (response.case) {
      await updateResearch(response.case, response.case.requirements.query || "Catalog inspection");
      return true;
    }
    const evidence = turnId ? { cards: response.answer?.cards || [] } : resultEvidence(state);
    await appendMessage("assistant", response.reply || response.text, version, { ...evidence, turnId });
  } finally {
    if (composingReply === version) composingReply = undefined;
  }
}

async function updateResearch(state, name) {
  caseState = state;
  if (name) {
    await chrome.storage.local.set({ researchId: state.case_id });
    await remember(state.case_id, "research", name);
  }
  renderResearch();
  if (page === "graph") loadTrace();
}

async function driveResearch() {
  if (busy || !caseState) return;
  busy = true;
  renderResearch();
  try {
    while (caseState) {
      const current = caseState;
      if (terminal.has(current.status)) {
        if (!await finishResearch(current)) break;
      } else if (current.pending?.kind === "page") {
        const result = await send("step", { id: current.case_id });
        if (caseState === current) await updateResearch(result);
      } else {
        break;
      }
    }
  } catch (error) {
    sayError(error);
  } finally {
    busy = false;
    renderResearch();
    refreshChat();
  }
}

function renderCart() {
  const state = cartState;
  const summary = $("cart-summary");
  const items = $("cart-items");
  const checkout = $("checkout");
  const help = $("checkout-guide");
  const snapshot = state?.snapshot;
  const itemCount = snapshot?.items.reduce((total, item) => total + item.quantity, 0) || 0;
  $("nav-quantity").textContent = String(itemCount);
  $("nav-quantity").hidden = !itemCount;
  $("refresh-cart").disabled = readingCart || compareInProgress;
  checkout.disabled = !state || !["review", "changed"].includes(state.status) || compareInProgress || readingCart;
  checkout.textContent = compareInProgress ? "Rechecking cart…" : "Continue to checkout";
  if (!state) {
    $("cart-status").textContent = readingCart ? "Reading your Tunisianet session…" : "Waiting for a cart read.";
    return;
  }
  const time = new Date(state.checked_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  $("cart-status").textContent = itemCount
    ? itemCount + (itemCount === 1 ? " item" : " items") + " · Checked at " + time
    : "Your cart is empty · Checked at " + time;
  items.replaceChildren();
  for (const item of snapshot.items) {
    const row = element("article", undefined, "cart-row");
    row.append(element("h3", item.name));
    if (item.variant) row.append(element("p", item.variant, "product-meta"));
    const info = [item.quantity + (item.quantity === 1 ? " unit" : " units")];
    if (item.unit_price) info.push(item.unit_price + " each");
    if (item.line_total && item.quantity > 1) info.push(item.line_total + " line total");
    row.append(element("p", info.join(" · "), "product-meta"));
    const link = retailerLink(item.url, "Product listing");
    if (link) row.append(link);
    items.append(row);
  }
  summary.replaceChildren();
  const totals = element("dl", undefined, "totals");
  for (const [title, value] of [["Subtotal", snapshot.subtotal], ["Delivery", snapshot.delivery], ["Cart total", snapshot.total]]) {
    if (!value) continue;
    const row = element("div", undefined, title === "Cart total" ? "grand" : undefined);
    row.append(element("dt", title), element("dd", value));
    totals.append(row);
  }
  summary.append(totals);
  summary.hidden = !totals.childElementCount;
  const guidance = {
    empty: "Add items on Tunisianet and the cart will update here.",
    changed: "Your cart changed during the recheck. Review the updated items and total before continuing.",
    unavailable: "Checkout is unavailable for this cart. Check the cart on Tunisianet.",
    handoff: "Checkout opened on Tunisianet. Enter your contact details and address there, choose delivery and payment, then review your order.",
  };
  help.textContent = guidance[state.status] || "";
  help.hidden = !help.textContent;
}

async function readCart(explicit = false) {
  if (!online || readingCart || compareInProgress || (checkoutOpened && !explicit)) return;
  readingCart = true;
  renderCart();
  try {
    const prior = cartState?.case_id || recentRuns.find(run => run.kind === "cart")?.id;
    cartState = await send("review", { prior });
    checkoutOpened = false;
    await remember(cartState.case_id, "cart", "Cart review");
    if (page === "graph") loadTrace();
    if (page === "cart") sayError();
  } catch (error) {
    cartState = undefined;
    $("cart-items").replaceChildren();
    $("cart-summary").hidden = true;
    $("checkout-guide").hidden = true;
    if (page === "cart") sayError(error);
  } finally {
    readingCart = false;
    renderCart();
  }
}

async function openCheckout() {
  if (!cartState || readingCart || compareInProgress) return;
  compareInProgress = true;
  sayError();
  renderCart();
  try {
    cartState = await send("checkout", { id: cartState.case_id, review: cartState.review_id });
    checkoutOpened = cartState.status === "handoff";
    if (page === "graph") loadTrace();
  } catch (error) {
    sayError(error);
  } finally {
    compareInProgress = false;
    renderCart();
  }
}

function renderStep() {
  if (!selectedTrace || !drawnGraph) return;
  const index = Number(slider.value);
  const step = selectedTrace.steps[index];
  const previous = selectedTrace.steps[index - 1];
  if (!step) return;
  drawnGraph.highlight(step.nodes, previous?.nodes || []);
  $("step-count").textContent = index + 1 + " / " + selectedTrace.steps.length;
  $("step-detail").textContent = stepCaption(step) + (step.duration_ms == null ? "" : " · " + step.duration_ms + " ms");
  slider.setAttribute("aria-valuetext", $("step-count").textContent + " · " + stepCaption(step));
}

async function loadTrace() {
  const run = recentRuns.find(item => item.id === runPicker.value);
  const version = ++traceVersion;
  if (!run) return;
  try {
    const result = await send("trace", { id: run.id, kind: run.kind });
    if (traceVersion !== version) return;
    const follow = !selectedTrace || selectedTrace.id !== run.id || Number(slider.value) === Number(slider.max);
    selectedTrace = { ...result, id: run.id };
    drawnGraph = buildGraph(selectedTrace, run.kind);
    $("topology").replaceChildren(drawnGraph.svg);
    if (result.timeline?.length) {
      const timeline = element("ol");
      for (const step of result.timeline) {
        timeline.append(element("li", step.reason + (step.duration_ms == null ? "" : " · " + step.duration_ms + " ms")));
      }
      $("topology").append(timeline);
    }
    if (result.catalog) {
      const expanded = element("details");
      expanded.append(element("summary", "Catalog steps"));
      const list = element("ol");
      let last;
      for (const step of result.catalog.steps) {
        const caption = stepCaption(step) + (step.duration_ms == null ? "" : " · " + step.duration_ms + " ms");
        if (caption !== last) list.append(element("li", caption));
        last = caption;
      }
      expanded.append(list);
      $("topology").append(expanded);
    }
    $("graph-empty").hidden = true;
    $("trace").hidden = !selectedTrace.steps.length;
    slider.max = Math.max(0, selectedTrace.steps.length - 1);
    if (follow) slider.value = slider.max;
    renderStep();
  } catch (error) {
    if (traceVersion !== version) return;
    $("trace").hidden = true;
    sayError(error);
  }
}

for (const button of nav) button.addEventListener("click", () => selectView(button.dataset.view));
slider.addEventListener("input", renderStep);
runPicker.addEventListener("change", loadTrace);
$("refresh-cart").addEventListener("click", () => readCart(true));
$("checkout").addEventListener("click", openCheckout);
$("open-cart").addEventListener("click", () => send("openCart").catch(sayError));
$("continue").addEventListener("click", driveResearch);
async function connect() {
  connectButton.disabled = true;
  connectButton.querySelector("span").textContent = "Connecting…";
  try {
    await send("connect");
    showConnection(true);
    await restoreResearch();
  } catch (error) {
    showConnection(false);
    throw error;
  } finally {
    connectButton.disabled = false;
  }
}

connectButton.addEventListener("click", async () => {
  sayError();
  try {
    await connect();
    selectView(page);
    if (page === "research") input.focus();
  } catch (error) { sayError(error); }
});

composer.addEventListener("submit", async event => {
  event.preventDefault();
  const text = input.value.trim();
  if (busy || sending || !text) return;
  sending = true;
  refreshChat();
  sayError();
  try {
    if (!online) await connect();
    const turn = await send("chat", { text, id: caseState?.case_id, turnId: lastTurn });
    input.value = "";
    resizeComposer();
    await appendMessage("user", text);
    lastTurn = turn.turn_id;
    await chrome.storage.local.set({ lastTurn });
    await remember(turn.turn_id, "turn", text.slice(0, 90));
    if (turn.reply) await appendMessage("assistant", turn.reply, turn.turn_id, { turnId: turn.turn_id, label: text.slice(0, 90), cards: turn.answer?.cards || [] });
    if (turn.view === "cart") selectView("cart");
    if (turn.case) {
      activeTurn = turn.turn_id;
      await chrome.storage.local.set({ activeTurn });
      await updateResearch(turn.case, turn.case.case_id !== caseState?.case_id ? turn.case.requirements.query || "Catalog inspection" : undefined);
      await driveResearch();
    }
  } catch (error) {
    sayError(error);
  } finally {
    sending = false;
    refreshChat();
  }
});

function resizeComposer() {
  input.style.height = "auto";
  input.style.height = Math.min(108, input.scrollHeight) + "px";
  refreshChat();
}

input.addEventListener("input", resizeComposer);
input.addEventListener("keydown", event => {
  if (event.key !== "Enter" || event.shiftKey || event.isComposing) return;
  event.preventDefault();
  if (!busy && !sending && input.value.trim()) composer.requestSubmit();
});
$("new-chat").addEventListener("click", async () => {
  if (busy || sending) return;
  messages = [];
  caseState = undefined;
  activeTurn = undefined;
  lastTurn = undefined;
  composingReply = undefined;
  $("messages").replaceChildren();
  $("case-progress").hidden = true;
  sayError();
  await chrome.storage.local.remove(["chatMessages", "researchId", "activeTurn", "lastTurn"]);
  refreshChat();
  input.focus();
});

$("cancel").addEventListener("click", async () => {
  if (!caseState) return;
  try {
    await updateResearch(await send("cancel", { id: caseState.case_id }));
    await driveResearch();
  } catch (error) { sayError(error); }
});

async function restoreResearch() {
  const { researchId, activeTurn: saved } = await chrome.storage.local.get(["researchId", "activeTurn"]);
  activeTurn = saved;
  if (researchId) {
    try {
      await updateResearch(await send("get", { id: researchId }));
      if (terminal.has(caseState.status)) await driveResearch();
    } catch (error) {
      if (error.status !== 404) throw error;
      await chrome.storage.local.remove("researchId");
    }
  }
}

async function bootstrap() {
  const saved = await chrome.storage.local.get(["chatMessages", "recentRuns", "lastTurn"]);
  messages = saved.chatMessages || [];
  lastTurn = saved.lastTurn;
  $("messages").replaceChildren(...messages.map(chatBubble));
  recentRuns = saved.recentRuns || [];
  populateRuns();
  refreshChat();
  scrollChat();
  try {
    await send("health");
    showConnection(true);
    await restoreResearch();
  } catch {
    showConnection(false);
  }
}

setInterval(() => {
  if (page === "cart" && !document.hidden) readCart();
}, 15000);
document.addEventListener("visibilitychange", () => {
  if (page === "cart" && !document.hidden) readCart();
});
bootstrap();
