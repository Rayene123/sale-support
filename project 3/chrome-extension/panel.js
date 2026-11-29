import { buildGraph, stepCaption } from "./graph-view.js";
import { dinars, fieldLabel, renderReply, stepText, storeLink, turnSteps } from "./chat-format.js";
import { TurnFlow } from "./turn-flow.js";
import { typeOut } from "./typewriter.js";

const $ = id => document.getElementById(id);
const composer = $("chat-form");
const input = $("chat-text");
const connectButton = $("show-connection");
const slider = $("graph-step");
const nav = [...document.querySelectorAll("[data-view]")];
// A chat left this long stays readable, but the next message starts fresh,
// so an old request never steers a new one.
const STALE_CHAT_MS = 2 * 60 * 60 * 1000;

let online = false;
let page = "research";
let messages = [];
let cartState;
let readingCart = false;
let compareInProgress = false;
let checkoutOpened = false;
let live;
let selectedTrace;
let drawnGraph;
let traceVersion = 0;
let cartDirty = false;
let lastCartRead = 0;
let profile = {};
let agentBusy = false;
const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");

async function send(type, data = {}) {
  const result = await chrome.runtime.sendMessage({ type, ...data });
  if (!result?.ok) {
    const error = new Error(result?.error || "The extension service did not answer.");
    error.status = result?.status;
    if (error.status === 401) showConnection(false);
    throw error;
  }
  return result.value;
}

function element(name, text, className) {
  const node = document.createElement(name);
  if (text !== undefined && text !== null) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function icon(path) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  const shape = document.createElementNS("http://www.w3.org/2000/svg", "path");
  shape.setAttribute("d", path);
  svg.append(shape);
  return svg;
}

function storeAnchor(url, label, className) {
  const href = storeLink(url);
  if (!href) return null;
  const link = element("a", label, className);
  link.href = href;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  return link;
}

// ---- connection ------------------------------------------------------------

function showConnection(ready, health) {
  online = ready;
  connectButton.dataset.online = String(ready);
  const model = health?.local_model;
  connectButton.querySelector("span").textContent = !ready ? "Connect" : model ? model : "Basic mode";
  connectButton.title = ready && health
    ? (model || "No local model") + ": " + health.model_status + (health.build ? " · build " + health.build : "")
    : "Connect to the local Specialist service";
}

async function connect() {
  connectButton.disabled = true;
  connectButton.querySelector("span").textContent = "Connecting…";
  try {
    showConnection(true, await send("connect"));
  } catch (error) {
    showConnection(false);
    throw error;
  } finally {
    connectButton.disabled = false;
  }
}

// ---- messages ----------------------------------------------------------------

function scrollChat(force = true) {
  const view = $("conversation");
  if (force || view.scrollHeight - view.scrollTop - view.clientHeight < 120) view.scrollTop = view.scrollHeight;
}

function toast(text) {
  const node = $("toast");
  node.textContent = text;
  node.hidden = false;
  node.classList.remove("leaving");
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => {
    node.classList.add("leaving");
    toast.timer = setTimeout(() => { node.hidden = true; }, 250);
  }, 2400);
}

async function save() {
  const kept = messages.filter(message => message.role === "user" || message.role === "assistant");
  await chrome.storage.local.set({ chatMessages: kept.slice(-80) });
}

function workSummary(work) {
  const details = element("details", undefined, "work");
  const count = work.steps.length;
  details.append(element("summary", "Worked for " + work.seconds + " s, " + count + (count === 1 ? " step" : " steps")));
  const list = element("ol");
  for (const step of work.steps) list.append(element("li", step));
  details.append(list);
  return details;
}

function productCard(card, language, index = 0) {
  const node = element("article", undefined, "card");
  node.style.setProperty("--i", String(index));
  if (index === 0) node.append(element("span", language === "fr" ? "Meilleur choix" : "Top pick", "badge"));
  const image = storeLink(card.image || "");
  if (image) {
    const picture = element("img", undefined, "card-image");
    picture.src = image;
    picture.alt = "";
    picture.loading = "lazy";
    picture.addEventListener("error", () => picture.replaceWith(element("div", undefined, "card-image empty")));
    node.append(picture);
  } else {
    node.append(element("div", undefined, "card-image empty"));
  }
  const title = element("h3", undefined, "card-title");
  const titleLink = storeAnchor(card.url, card.title);
  title.append(titleLink || card.title);
  node.append(title);
  const facts = card.facts || [];
  const pills = element("div", undefined, "pills");
  const price = facts.find(fact => fact.field === "price_millimes");
  const priceText = price ? dinars(price.value) : card.price;
  if (priceText) pills.append(element("span", priceText, "pill price"));
  const stock = stockText(facts, card.stock, language);
  if (stock) pills.append(element("span", stock.text, "pill " + (stock.available ? "stock" : "muted")));
  node.append(pills);
  const view = storeAnchor(card.url, "View on Tunisianet", "card-link");
  if (view) node.append(view);
  return node;
}

/** The photo, price and stock shown right under a product's name in a reply. */
function productPhoto(card, language) {
  const node = element("div", undefined, "product-inline");
  const image = storeLink(card.image || "");
  if (image) {
    const picture = element("img", undefined, "product-photo");
    picture.src = image;
    picture.alt = card.title;
    picture.loading = "lazy";
    picture.addEventListener("error", () => picture.remove());
    const link = storeAnchor(card.url, undefined, "photo-link");
    if (link) {
      link.append(picture);
      node.append(link);
    } else {
      node.append(picture);
    }
  }
  const facts = card.facts || [];
  const pills = element("div", undefined, "pills");
  const price = facts.find(fact => fact.field === "price_millimes");
  const priceText = price ? dinars(price.value) : card.price;
  if (priceText) pills.append(element("span", priceText, "pill price"));
  const stock = stockText(facts, card.stock, language);
  if (stock) pills.append(element("span", stock.text, "pill " + (stock.available ? "stock" : "muted")));
  node.append(pills);
  return node;
}

function stockText(facts, fallback, language) {
  const fact = facts.find(item => item.field === "availability" || item.field === "in_stock");
  const french = language === "fr";
  const words = {
    in_stock: french ? "En stock" : "In stock",
    on_order: french ? "Sur commande" : "On order",
    arriving: french ? "En arrivage" : "Arriving",
    unavailable: french ? "Indisponible" : "Unavailable",
  };
  if (fact) {
    const value = fact.value === true ? "in_stock" : fact.value === false ? "unavailable" : fact.value;
    return { text: words[value] || String(value).replaceAll("_", " "), available: value === "in_stock" };
  }
  if (!fallback) return null;
  const key = String(fallback).replaceAll(" ", "_");
  return { text: words[key] || fallback, available: key === "in_stock" };
}

function sources(cards) {
  const rows = [];
  for (const card of cards) {
    for (const fact of card.facts || []) rows.push({ card, fact });
  }
  if (!rows.length) return null;
  const details = element("details", undefined, "sources");
  details.append(element("summary", "Sources (" + rows.length + ")"));
  const list = element("ul");
  for (const { card, fact } of rows) {
    const item = element("li");
    item.append(element("span", card.title.split(" ").slice(0, 6).join(" ") + " · ", "source-product"));
    const label = fieldLabel(fact.field);
    // The page's own line often starts with the label already ("Mémoire : 16 Go").
    const plain = text => text.normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase();
    const excerpt = String(fact.excerpt || "");
    item.append(element("span", plain(excerpt).startsWith(plain(label)) ? excerpt : label + ": " + excerpt));
    const link = storeAnchor(fact.url, "page", "source-link");
    if (link) item.append(" ", link);
    list.append(item);
  }
  details.append(list);
  return details;
}

function messageNode(message) {
  if (message.role === "divider") return element("p", message.text, "divider");
  if (message.role === "error") {
    const row = element("div", undefined, "inline-error");
    row.setAttribute("role", "alert");
    row.append(element("span", message.text));
    if (message.retry) {
      const retry = element("button", "Retry", "text-action");
      retry.type = "button";
      retry.addEventListener("click", () => submit(message.retry));
      row.append(retry);
    }
    return row;
  }
  if (message.role === "user") {
    const bubble = element("article", undefined, "message user" + (message.failed ? " failed" : ""));
    const text = element("p", message.text);
    text.dir = "auto";
    bubble.append(text);
    return bubble;
  }
  const bubble = element("article", undefined, "message assistant");
  if (message.work?.steps?.length) bubble.append(workSummary(message.work));
  const cards = message.cards || [];
  const reply = renderReply(document, message.text, cards, { productBlock: card => productPhoto(card, message.language) });
  bubble.append(reply);
  // A product the reply names shows its photo under its name; the others keep a card.
  const shown = new Set(reply.shownCards || []);
  const rest = cards.filter((_, index) => !shown.has(index));
  if (rest.length) {
    const row = element("div", undefined, "cards");
    rest.forEach((card, index) => row.append(productCard(card, message.language, shown.size ? 1 : index)));
    bubble.append(row);
  }
  if (cards.length) {
    const evidence = sources(cards);
    if (evidence) bubble.append(evidence);
  }
  if (message.turnId) {
    const trace = element("button", undefined, "trace-icon");
    trace.type = "button";
    trace.title = "View the steps of this answer";
    trace.setAttribute("aria-label", "View the steps of this answer");
    trace.append(icon("M4 6h16M4 12h10M4 18h6"));
    trace.addEventListener("click", () => {
      selectView("graph");
      openTrace(message.turnId, message.label);
    });
    bubble.append(trace);
  }
  return bubble;
}

async function addMessage(message, { animate = false } = {}) {
  messages = [...messages, { key: crypto.randomUUID(), ...message }];
  const node = messageNode(messages[messages.length - 1]);
  node.classList.add("entering");
  $("messages").append(node);
  refreshChat();
  scrollChat();
  const reply = node.querySelector(".reply");
  if (animate && reply && !reducedMotion.matches) {
    // The reply is complete; it is shown as if typed, then its cards rise in.
    node.classList.add("typing-reply");
    const typing = typeOut(reply, { onFrame: () => scrollChat(false) });
    node.addEventListener("click", () => typing.skip(), { once: true });
    void typing.done.then(() => {
      node.classList.remove("typing-reply");
      scrollChat(false);
    });
  }
  await save();
}

function clearErrors() {
  messages = messages.filter(message => message.role !== "error");
  for (const node of $("messages").querySelectorAll(".inline-error")) node.remove();
}

function refreshChat() {
  const running = flow.running;
  $("welcome").hidden = messages.length > 0 || running;
  $("send-message").hidden = running;
  $("send-message").disabled = running || !input.value.trim();
  $("stop").hidden = !running;
  $("new-chat").hidden = !messages.length;
  $("new-chat").disabled = running;
}

// ---- the running turn ----------------------------------------------------------

function showLive() {
  const bubble = element("article", undefined, "message assistant live");
  const steps = element("ol", undefined, "live-steps");
  const now = element("div", undefined, "live-now");
  const dots = element("span", undefined, "dots");
  dots.setAttribute("aria-hidden", "true");
  dots.append(element("i"), element("i"), element("i"));
  const label = element("span", "Understanding your request…");
  const time = element("span", "0 s", "count");
  now.append(dots, label, time);
  const shimmer = element("div", undefined, "skeleton");
  shimmer.hidden = true;
  for (const width of [92, 78, 60]) {
    const line = element("i");
    line.style.width = width + "%";
    shimmer.append(line);
  }
  bubble.append(now, steps, shimmer);
  $("messages").append(bubble);
  const started = Date.now();
  const timer = setInterval(() => { time.textContent = Math.round((Date.now() - started) / 1000) + " s"; }, 1000);
  live = { bubble, steps, label, timer, shimmer };
  scrollChat();
}

function hideLive() {
  if (!live) return;
  clearInterval(live.timer);
  live.bubble.remove();
  live = undefined;
}

/** What the agent is doing now, in a few words, from its latest event. */
function livePhase(event) {
  switch (event?.name) {
    case "model_planned": return "Planning the search…";
    case "tool": {
      const reason = String(event.reason);
      if (reason.startsWith("read_cart")) return "Reading your cart…";
      if (/^(add_to|remove_from)_cart/.test(reason)) return "Updating your cart…";
      return "Reading Tunisianet…";
    }
    case "cart_changed": return "Checking your cart…";
    case "listing_reported": case "product_read": case "cart_read": return "Comparing what I found…";
    case "answer_check_failed": return "Double-checking the answer…";
    case "model_chose": return "Choosing the next step…";
    default: return null;
  }
}

const ui = {
  started(text) {
    clearErrors();
    if (text) void addMessage({ role: "user", text });
    showLive();
    refreshChat();
  },
  progress(events) {
    if (!live) return;
    const steps = turnSteps(events);
    live.steps.replaceChildren(...steps.slice(-4).map((step, index, shown) => {
      const item = element("li", step);
      if (index === shown.length - 1) item.className = "current";
      return item;
    }));
    const last = [...(events || [])].reverse().find(event => livePhase(event));
    if (last) live.label.textContent = livePhase(last);
    live.shimmer.hidden = !(events || []).some(event => ["listing_reported", "product_read", "cart_read"].includes(event.name));
    scrollChat(false);
  },
  finished(turn, { seconds, stopped }) {
    hideLive();
    const steps = turnSteps(turn.events);
    const label = flow.runs.find(run => run.id === turn.turn_id)?.label;
    void addMessage({
      role: "assistant",
      text: turn.reply || turn.text || (stopped ? "Stopped." : ""),
      cards: turn.answer?.cards || [],
      language: turn.answer?.language,
      turnId: turn.turn_id,
      label,
      work: steps.length ? { seconds, steps } : undefined,
    }, { animate: !stopped });
    if (turn.view === "cart") selectView("cart");
    // The agent changed the cart: read it again so the count and the Cart tab follow.
    if ((turn.events || []).some(event => event.name === "cart_changed")) cartDirty = true;
  },
  failed(text, error) {
    hideLive();
    const last = [...$("messages").querySelectorAll(".message.user")].pop();
    if (text && last) {
      last.classList.add("failed");
      messages = messages.map(message => message.role === "user" && message.text === text ? { ...message, failed: true } : message);
    }
    void addMessage({ role: "error", text: error?.message || "Something went wrong.", retry: text || undefined });
  },
  idle() {
    hideLive();
    refreshChat();
    // After a turn the cart may have changed (the agent may have read it).
    if (online && (cartDirty || page === "cart")) void readCart(true);
    if (page === "graph") renderTurnList();
  },
};

const flow = new TurnFlow({ call: send, storage: chrome.storage.local, ui });

async function submit(text) {
  const message = String(text || "").trim();
  if (!message || flow.running) return;
  input.value = "";
  resizeComposer();
  if (!online) {
    try {
      await connect();
    } catch (error) {
      ui.started(message);
      ui.failed(message, error);
      return;
    }
  }
  await flow.send(message);
}

composer.addEventListener("submit", event => {
  event.preventDefault();
  void submit(input.value);
});

function resizeComposer() {
  input.style.height = "auto";
  input.style.height = Math.min(140, input.scrollHeight) + "px";
  refreshChat();
}

input.addEventListener("input", resizeComposer);
input.addEventListener("keydown", event => {
  if (event.key !== "Enter" || event.shiftKey || event.isComposing) return;
  event.preventDefault();
  if (!flow.running) composer.requestSubmit();
});
$("stop").addEventListener("click", () => flow.stop());

for (const chip of document.querySelectorAll("#suggestions .chip")) {
  chip.addEventListener("click", () => {
    input.value = chip.textContent;
    resizeComposer();
    input.focus();
  });
}

$("new-chat").addEventListener("click", async () => {
  if (flow.running) return;
  messages = [];
  $("messages").replaceChildren();
  await flow.reset();
  await chrome.storage.local.remove(["chatMessages"]);
  refreshChat();
  input.focus();
});

// ---- views ---------------------------------------------------------------------

function selectView(next) {
  page = next;
  for (const button of nav) {
    const active = button.dataset.view === page;
    button.setAttribute("aria-pressed", String(active));
    $(button.dataset.view).hidden = !active;
  }
  if (online && page === "cart" && !checkoutOpened && Date.now() - lastCartRead > 15000) void readCart();
  if (page === "graph") renderTurnList();
}

for (const button of nav) button.addEventListener("click", () => selectView(button.dataset.view));

connectButton.addEventListener("click", async () => {
  try {
    await connect();
    if (page === "research") input.focus();
  } catch (error) {
    void addMessage({ role: "error", text: error.message });
  }
});

// ---- cart ------------------------------------------------------------------------

function cartError(error) {
  $("cart-error").textContent = error?.message || "";
  $("cart-error").hidden = !error;
}

function renderCart() {
  const state = cartState;
  const snapshot = state?.snapshot;
  const itemCount = snapshot?.items.reduce((total, item) => total + item.quantity, 0) || 0;
  $("nav-quantity").textContent = String(itemCount);
  $("nav-quantity").hidden = !itemCount;
  $("refresh-cart").disabled = readingCart || compareInProgress || agentBusy;
  $("refresh-cart").classList.toggle("spinning", readingCart);
  const ready = Boolean(state) && ["review", "changed"].includes(state.status) && !compareInProgress && !readingCart && !agentBusy;
  $("checkout").disabled = !ready;
  $("agent-buy").disabled = !ready;
  $("checkout").textContent = compareInProgress && !agentBusy ? "Rechecking cart…" : "Checkout myself";
  if (!state) {
    $("cart-status").textContent = readingCart ? "Reading your Tunisianet cart…" : "Open this tab to read your cart.";
    return;
  }
  const time = new Date(state.checked_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  $("cart-status").textContent = itemCount
    ? itemCount + (itemCount === 1 ? " item" : " items") + " · checked at " + time
    : "Your cart is empty · checked at " + time;
  const items = $("cart-items");
  items.replaceChildren();
  for (const item of snapshot.items) {
    const row = element("article", undefined, "cart-row");
    row.append(element("h3", item.name));
    if (item.variant) row.append(element("p", item.variant, "meta"));
    const info = [item.quantity + (item.quantity === 1 ? " unit" : " units")];
    if (item.unit_price) info.push(item.unit_price + " each");
    if (item.line_total && item.quantity > 1) info.push(item.line_total + " in total");
    row.append(element("p", info.join(" · "), "meta"));
    const link = storeAnchor(item.url, "View on Tunisianet", "card-link");
    if (link) row.append(link);
    items.append(row);
  }
  const summary = $("cart-summary");
  summary.replaceChildren();
  const totals = element("dl", undefined, "totals");
  for (const [title, value] of [["Subtotal", snapshot.subtotal], ["Delivery", snapshot.delivery], ["Total", snapshot.total]]) {
    if (!value) continue;
    const row = element("div", undefined, title === "Total" ? "grand" : undefined);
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
  $("checkout-guide").textContent = guidance[state.status] || "";
  // While the agent checks out, its own panel tells the story.
  $("checkout-guide").hidden = !$("checkout-guide").textContent || !$("agent").hidden;
}

// The cart is read when its tab opens, when Tunisianet announces a change
// (add to cart, remove, quantity), after a turn that may have changed it, and
// on Refresh: never on a timer, which used to compete with the agent's reads.
async function readCart(explicit = false) {
  if (!online || readingCart || compareInProgress || agentBusy || (checkoutOpened && !explicit)) return;
  if (flow.running) {
    cartDirty = true;
    return;
  }
  readingCart = true;
  cartDirty = false;
  renderCart();
  const before = cartCount();
  try {
    cartState = await send("review", { prior: cartState?.case_id || null });
    lastCartRead = Date.now();
    checkoutOpened = false;
    cartError();
    const after = cartCount();
    if (before !== null && after !== before) toast(after > before ? "Cart updated · " + after + (after === 1 ? " item" : " items") : "Cart updated");
  } catch (error) {
    if (page === "cart") cartError(error);
  } finally {
    readingCart = false;
    renderCart();
  }
}

async function openCheckout() {
  if (!cartState || readingCart || compareInProgress) return;
  compareInProgress = true;
  cartError();
  renderCart();
  try {
    cartState = await send("checkout", { id: cartState.case_id, review: cartState.review_id });
    checkoutOpened = cartState.status === "handoff";
  } catch (error) {
    cartError(error);
  } finally {
    compareInProgress = false;
    renderCart();
  }
}

function cartCount() {
  return cartState?.snapshot ? cartState.snapshot.items.reduce((total, item) => total + item.quantity, 0) : null;
}

$("refresh-cart").addEventListener("click", () => readCart(true));

// Tunisianet tabs tell the panel when the cart changes (cart-relay.js).
chrome.runtime.onMessage.addListener((message, sender) => {
  if (message?.type !== "cartChanged" || sender.id !== chrome.runtime.id) return;
  if (!sender.tab?.url?.startsWith("https://www.tunisianet.com.tn/")) return;
  void readCart(true);
});
$("checkout").addEventListener("click", openCheckout);
$("open-cart").addEventListener("click", () => send("openCart").catch(cartError));

// ---- the agent's checkout ------------------------------------------------------------
// The agent rechecks the cart, opens Tunisianet's checkout, fills each step
// from the saved details and stops at payment. The order is placed only when
// the shopper presses Place order; card details are typed on the bank's page.

const PROFILE_FIELDS = ["firstName", "lastName", "email", "phone", "address", "city", "postcode", "state"];
const REQUIRED_PROFILE = ["firstName", "lastName", "email", "phone", "address", "city"];
const STEP_NAMES = {
  "personal-information": "Contact details filled",
  addresses: "Delivery address filled",
  delivery: "Delivery method chosen",
  payment: "Payment",
};

function profileComplete() {
  return REQUIRED_PROFILE.every(key => String(profile[key] || "").trim());
}

function showProfile() {
  const form = $("profile");
  for (const key of PROFILE_FIELDS) form.elements[key].value = profile[key] || "";
  form.elements.consent.checked = Boolean(profile.consent);
  $("profile-state").textContent = profileComplete() ? "Saved" : "Needed for Buy it for me";
}

async function loadProfile() {
  const saved = await chrome.storage.local.get(["checkoutProfile"]);
  profile = saved.checkoutProfile || {};
  showProfile();
}

$("profile").addEventListener("submit", async event => {
  event.preventDefault();
  const form = event.currentTarget;
  const next = { consent: form.elements.consent.checked };
  for (const key of PROFILE_FIELDS) next[key] = form.elements[key].value.trim();
  profile = next;
  await chrome.storage.local.set({ checkoutProfile: profile });
  showProfile();
  $("profile-saved").textContent = "Saved ✓";
  setTimeout(() => { $("profile-saved").textContent = ""; }, 2000);
});

function agentStep(text, state = "done") {
  const item = element("li", text, state);
  $("agent-steps").append(item);
  return item;
}

function agentNeeds(text, canContinue = true) {
  $("agent-needs").textContent = text;
  $("agent-needs").hidden = !text;
  $("agent-continue").hidden = !text || !canContinue;
}

function checkoutProblem(result) {
  const words = {
    no_form: "I could not find the form of this step.",
    no_button: "I could not find this step's Continue button.",
    no_step: "The checkout page did not show its steps.",
    button_disabled: "Tunisianet has not enabled the order button yet.",
    no_payment: "That payment method is no longer offered.",
    no_consent: "Tick the terms consent in the delivery details first.",
  };
  return words[result.error] || (result.errors?.length ? result.errors.join(" ") : "This step needs you.");
}

function showReview(result) {
  $("agent-title").textContent = "Ready to order";
  const facts = $("review-facts");
  facts.replaceChildren();
  for (const [title, value] of [["Address", result.address], ["Delivery", result.delivery], ["Total", result.total]]) {
    if (!value) continue;
    const row = element("div", undefined, title === "Total" ? "grand" : undefined);
    row.append(element("dt", title), element("dd", value));
    facts.append(row);
  }
  const options = $("payment-options");
  options.replaceChildren(element("legend", "Payment"));
  for (const option of result.payments || []) {
    const label = element("label", undefined, "payment");
    const radio = element("input");
    radio.type = "radio";
    radio.name = "payment";
    radio.value = option.id;
    label.append(radio, element("span", option.label));
    options.append(label);
  }
  if (!result.payments?.length) options.append(element("p", "Tunisianet showed no payment method yet.", "meta"));
  $("payment-note").textContent = "Nothing is ordered until you press Place order. For a card payment, your bank's secure page opens next: type your card details there yourself.";
  $("place-order").textContent = "Place order" + (result.total ? " · " + result.total : "");
  $("place-order").disabled = false;
  $("agent-review").hidden = false;
  if (!profile.consent) agentNeeds("To place the order, accept Tunisianet's terms in the delivery details above, save, and press Continue.");
}

async function fillCheckout() {
  agentNeeds("");
  const working = agentStep("Filling Tunisianet's checkout…", "active");
  try {
    const result = await send("checkoutFill", { profile, consent: Boolean(profile.consent) });
    working.remove();
    for (const step of result.done || []) agentStep(STEP_NAMES[step] || step);
    if (result.step === "payment") {
      agentStep("Payment: your choice", "wait");
      showReview(result);
    } else {
      agentStep((STEP_NAMES[result.step] || "This step").replace(/ (filled|chosen)$/, "") + ": needs you", "wait");
      agentNeeds((result.needs?.length ? "The page needs: " + result.needs.join(", ") + "." : checkoutProblem(result)) +
        " Fill it in the Tunisianet tab, then press Continue.");
    }
  } catch (error) {
    working.remove();
    agentNeeds(error.message + " Press Continue to try again.");
  }
}

async function agentBuy() {
  if (!cartState || agentBusy) return;
  if (!profileComplete()) {
    $("profile-box").open = true;
    cartError(new Error("Add your delivery details below, so the agent can fill the checkout for you."));
    $("profile").elements.firstName.focus();
    return;
  }
  cartError();
  agentBusy = true;
  $("agent").hidden = false;
  $("agent-review").hidden = true;
  $("agent-steps").replaceChildren();
  $("agent-title").textContent = "The agent is checking out";
  agentNeeds("");
  renderCart();
  const recheck = agentStep("Rechecking your cart…", "active");
  try {
    cartState = await send("checkout", { id: cartState.case_id, review: cartState.review_id });
    if (cartState.status !== "handoff") {
      recheck.className = "wait";
      recheck.textContent = "Your cart changed: review it above, then press Buy it for me again";
      return;
    }
    checkoutOpened = true;
    recheck.className = "done";
    recheck.textContent = "Cart checked and checkout opened";
    await fillCheckout();
  } catch (error) {
    recheck.className = "wait";
    agentNeeds(error.message, false);
  } finally {
    agentBusy = false;
    renderCart();
  }
}

async function placeOrder() {
  const chosen = $("payment-options").querySelector("input[name=payment]:checked");
  if (!chosen) {
    agentNeeds("Choose a payment method first.", false);
    return;
  }
  if (!profile.consent) {
    agentNeeds("Accept Tunisianet's terms in the delivery details above first.", false);
    return;
  }
  agentNeeds("");
  $("place-order").disabled = true;
  const placing = agentStep("Placing the order…", "active");
  try {
    const result = await send("checkoutPlace", { payment: chosen.value, consent: true });
    if (result.status === "placed") {
      placing.className = "done";
      placing.textContent = "Order placed";
      $("agent-title").textContent = "Order placed";
      $("agent-review").hidden = true;
      toast("Order placed on Tunisianet");
      checkoutOpened = false;
      cartState = undefined;
      void readCart(true);
    } else if (result.status === "payment") {
      placing.className = "wait";
      placing.textContent = "Finish the payment on your bank's page in the Tunisianet tab";
      $("agent-title").textContent = "Almost done";
      $("agent-review").hidden = true;
    } else {
      placing.className = "wait";
      placing.textContent = "The order needs you";
      agentNeeds(checkoutProblem(result) + " Check the Tunisianet tab.", false);
      $("place-order").disabled = false;
    }
  } catch (error) {
    placing.className = "wait";
    agentNeeds(error.message, false);
    $("place-order").disabled = false;
  }
}

$("agent-buy").addEventListener("click", agentBuy);
$("place-order").addEventListener("click", placeOrder);
$("agent-continue").addEventListener("click", async () => {
  if (agentBusy) return;
  agentBusy = true;
  $("agent-review").hidden = true;
  try {
    await fillCheckout();
  } finally {
    agentBusy = false;
  }
});
$("agent-close").addEventListener("click", () => { $("agent").hidden = true; });

// ---- trace -------------------------------------------------------------------------

function renderTurnList() {
  const list = $("turn-list");
  list.replaceChildren();
  $("graph-empty").hidden = flow.runs.length > 0;
  $("trace").hidden = true;
  list.hidden = false;
  for (const run of flow.runs) {
    const item = element("li");
    const button = element("button", undefined, "turn-row");
    button.type = "button";
    button.append(element("span", run.label, "turn-label"));
    if (run.at) button.append(element("span", new Date(run.at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }), "count"));
    button.addEventListener("click", () => openTrace(run.id, run.label));
    item.append(button);
    list.append(item);
  }
}

function renderStep() {
  if (!selectedTrace || !drawnGraph) return;
  const index = Number(slider.value);
  const step = selectedTrace.steps[index];
  if (!step) return;
  drawnGraph.highlight(step.nodes, selectedTrace.steps[index - 1]?.nodes || []);
  $("step-count").textContent = index + 1 + " / " + selectedTrace.steps.length;
  $("step-detail").textContent = stepCaption(step) + (step.duration_ms == null ? "" : " · " + step.duration_ms + " ms");
}

async function openTrace(turnId, label) {
  const version = ++traceVersion;
  $("trace-error").hidden = true;
  try {
    const result = await send("trace", { id: turnId, kind: "turn" });
    if (traceVersion !== version) return;
    $("turn-list").hidden = true;
    $("graph-empty").hidden = true;
    $("trace").hidden = false;
    $("trace-title").textContent = label || "Turn";
    const timeline = $("timeline");
    timeline.replaceChildren();
    for (const event of result.timeline || []) {
      const text = stepText(event);
      if (!text) continue;
      const item = element("li", text);
      if (event.duration_ms != null && event.duration_ms >= 100) item.append(element("span", " · " + (event.duration_ms / 1000).toFixed(1) + " s", "count"));
      timeline.append(item);
    }
    if (!timeline.childElementCount) timeline.append(element("li", "No steps were recorded for this turn."));
    selectedTrace = result;
    drawnGraph = buildGraph(result, "turn");
    $("topology").replaceChildren(drawnGraph.svg);
    slider.max = Math.max(0, result.steps.length - 1);
    slider.value = slider.max;
    renderStep();
  } catch (error) {
    if (traceVersion !== version) return;
    $("trace-error").textContent = error.message;
    $("trace-error").hidden = false;
  }
}

slider.addEventListener("input", renderStep);
$("trace-back").addEventListener("click", renderTurnList);

// ---- start ---------------------------------------------------------------------------

document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible" && online && page === "cart" && Date.now() - lastCartRead > 60000) void readCart();
});

async function bootstrap() {
  void loadProfile();
  const saved = await chrome.storage.local.get(["chatMessages", "lastTurnAt"]);
  await flow.load();
  messages = saved.chatMessages || [];
  if (messages.length && (!saved.lastTurnAt || Date.now() - saved.lastTurnAt > STALE_CHAT_MS)) {
    await flow.reset();
    messages = [...messages, { key: "divider", role: "divider", text: "Earlier conversation" }];
  }
  $("messages").replaceChildren(...messages.map(messageNode));
  refreshChat();
  scrollChat();
  try {
    showConnection(true, await send("health"));
  } catch {
    showConnection(false);
    return;
  }
  await flow.resume();
}

void bootstrap();
