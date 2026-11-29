// Turn model text and backend events into what the panel shows.
// Everything here builds DOM nodes from text: no HTML string is ever parsed,
// so nothing a reply contains can become markup or script.

import { STORE } from "./retailer.js";

const LABELS = {
  price_millimes: "Price",
  availability: "Stock",
  in_stock: "Stock",
  capacity_gb: "Capacity",
  interface: "Interface",
  form_factor: "Form factor",
};

/** "spec_carte_graphique" -> "Carte graphique". */
export function fieldLabel(field) {
  if (LABELS[field]) return LABELS[field];
  const words = String(field).replace(/^spec_/, "").replaceAll("_", " ").trim();
  return words.charAt(0).toUpperCase() + words.slice(1);
}

/** 1299000 millimes -> "1 299 DT"; 176500 -> "176,500 DT". */
export function dinars(millimes) {
  const whole = Math.floor(millimes / 1000);
  const rest = millimes % 1000;
  const grouped = String(whole).replace(/\B(?=(\d{3})+(?!\d))/g, " ");
  return grouped + (rest ? "," + String(rest).padStart(3, "0") : "") + " DT";
}

/** A link is kept only when it points to the store over HTTPS. */
export function storeLink(value) {
  try {
    const url = new URL(value);
    if (url.origin !== STORE || url.username || url.password) return null;
    return url.href;
  } catch {
    return null;
  }
}

const INLINE = /\*\*(.+?)\*\*|__(.+?)__|\[([^\]\n]{1,200})\]\((https?:\/\/[^\s)]+)\)|(https:\/\/www\.tunisianet\.com\.tn\/[^\s)<>"]+)/g;

const fold = text => String(text ?? "").normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase();
const WORD = /[\p{L}\p{N}]+/gu;

/**
 * What the reply's product names are matched against: each card's title
 * words, and the words no other card's title has.
 */
export function nameIndex(products = []) {
  const titles = products.map(product => new Set((fold(product?.title).match(WORD) || [])));
  const counts = new Map();
  for (const title of titles) for (const word of title) counts.set(word, (counts.get(word) || 0) + 1);
  return products.map((product, index) => ({
    index,
    href: storeLink(product?.url || ""),
    words: titles[index],
    own: new Set([...titles[index]].filter(word => counts.get(word) === 1 && word.length > 1)),
  }));
}

/**
 * Where `text` names a product: runs of words that are all in one card's
 * title, joined only by spaces or hyphens, holding at least one word no
 * other card has, and two words or more unless that word mixes letters and
 * digits ("G15", "GF63"). Returns non-overlapping spans, in order.
 */
export function findNames(text, index) {
  const tokens = [...String(text).matchAll(WORD)].map(match => ({
    start: match.index, end: match.index + match[0].length, word: fold(match[0]),
  }));
  const spans = [];
  for (const card of index) {
    if (!card.href) continue;
    let i = 0;
    while (i < tokens.length) {
      if (!card.words.has(tokens[i].word)) {
        i += 1;
        continue;
      }
      let j = i;
      while (j + 1 < tokens.length && card.words.has(tokens[j + 1].word) && /^[\s\-]{1,2}$/.test(text.slice(tokens[j].end, tokens[j + 1].start))) j += 1;
      const run = tokens.slice(i, j + 1);
      const own = run.filter(token => card.own.has(token.word));
      const coded = own.some(token => /\p{L}/u.test(token.word) && /\p{N}/u.test(token.word));
      if (own.length && (run.length >= 2 || coded)) spans.push({ start: run[0].start, end: run[run.length - 1].end, card: card.index, href: card.href });
      i = j + 1;
    }
  }
  spans.sort((a, b) => a.start - b.start || b.end - a.end);
  const kept = [];
  for (const span of spans) if (!kept.length || span.start >= kept[kept.length - 1].end) kept.push(span);
  return kept;
}

function anchor(doc, href, child) {
  const link = doc.createElement("a");
  link.setAttribute("href", href);
  link.setAttribute("target", "_blank");
  link.setAttribute("rel", "noopener noreferrer");
  link.append(child);
  return link;
}

// Text with every product name in it as a link to that product's page; the
// cards named for the first time are noted so their photo goes under the line.
function named(doc, text, context) {
  const fragment = doc.createDocumentFragment();
  if (!context) {
    fragment.append(doc.createTextNode(text));
    return fragment;
  }
  let last = 0;
  for (const span of findNames(text, context.index)) {
    if (span.start > last) fragment.append(doc.createTextNode(text.slice(last, span.start)));
    const link = anchor(doc, span.href, doc.createTextNode(text.slice(span.start, span.end)));
    link.className = "product-name";
    fragment.append(link);
    if (!context.shown.has(span.card)) {
      context.shown.add(span.card);
      context.fresh.push(span.card);
    }
    last = span.end;
  }
  if (last < text.length) fragment.append(doc.createTextNode(text.slice(last)));
  return fragment;
}

function inline(doc, text, context = null) {
  const fragment = doc.createDocumentFragment();
  let last = 0;
  for (const match of text.matchAll(INLINE)) {
    if (match.index > last) fragment.append(named(doc, text.slice(last, match.index), context));
    const [whole, bold, boldAlt, label, href, bare] = match;
    if (bold !== undefined || boldAlt !== undefined) {
      const strong = doc.createElement("strong");
      strong.append(named(doc, bold ?? boldAlt, context));
      fragment.append(strong);
    } else {
      const target = storeLink(href ?? bare);
      if (target) {
        fragment.append(anchor(doc, target, doc.createTextNode(label ?? bare)));
      } else {
        // A link anywhere else stays plain text.
        fragment.append(doc.createTextNode(label ?? whole));
      }
    }
    last = match.index + whole.length;
  }
  if (last < text.length) fragment.append(named(doc, text.slice(last), context));
  return fragment;
}

/**
 * Light Markdown (bold, lists, line breaks, store links) as DOM nodes. With
 * `products` (the reply's cards), every product name becomes a link to its
 * page, and `productBlock(card)` (a photo, price and stock) goes under the
 * line that first names it. `root.shownCards` lists the cards placed so.
 */
export function renderReply(doc, text, products = [], { productBlock = null } = {}) {
  const root = doc.createElement("div");
  root.className = "reply";
  root.setAttribute("dir", "auto");
  const context = products.length ? { index: nameIndex(products), shown: new Set(), fresh: [] } : null;
  // The photos of products first named in a block go right under that block.
  const photos = () => {
    if (!context || !productBlock) return [];
    const blocks = context.fresh.map(index => productBlock(products[index])).filter(Boolean);
    context.fresh = [];
    return blocks;
  };
  let list = null;
  let lines = [];
  const flush = () => {
    if (!lines.length) return;
    const paragraph = doc.createElement("p");
    lines.forEach((line, index) => {
      if (index) paragraph.append(doc.createElement("br"));
      paragraph.append(inline(doc, line, context));
    });
    root.append(paragraph, ...photos());
    lines = [];
  };
  for (const raw of String(text ?? "").replace(/\r/g, "").split("\n")) {
    const line = raw.trim();
    if (!line || /^[-*_]{3,}$/.test(line)) {
      flush();
      if (!line) list = null;
      continue;
    }
    const bullet = line.match(/^(?:[-*•]|(\d{1,2})[.)])\s+(.*)$/);
    if (!bullet) {
      list = null;
      lines.push(line.replace(/^#{1,6}\s+/, ""));
      continue;
    }
    flush();
    const ordered = bullet[1] !== undefined;
    const item = doc.createElement("li");
    item.append(inline(doc, bullet[2], context));
    item.append(...photos());
    // An indented bullet under an item stays inside that item.
    const parent = /^\s{2,}/.test(raw) && list ? list.lastChild : null;
    if (parent) {
      let nested = parent.lastChild && parent.lastChild.tagName === "UL" ? parent.lastChild : null;
      if (!nested) {
        nested = doc.createElement("ul");
        parent.append(nested);
      }
      nested.append(item);
      continue;
    }
    if (!list || (list.tagName === "OL") !== ordered) {
      list = doc.createElement(ordered ? "ol" : "ul");
      root.append(list);
    }
    list.append(item);
  }
  flush();
  root.shownCards = context ? [...context.shown] : [];
  return root;
}

function searchedFor(path) {
  try {
    const url = new URL(path, STORE);
    const query = url.searchParams.get("s");
    if (query) return "Searching Tunisianet for " + query;
    const name = url.pathname.replace(/^\/\d+-/, "").replaceAll("-", " ").replace(/\.html$/, "");
    return /^\/\d+-/.test(url.pathname) ? "Opening the " + name + " category" : "Opening a Tunisianet page";
  } catch {
    return "Reading Tunisianet";
  }
}

/** One agent event in plain words, or null for internal bookkeeping. */
export function stepText(event) {
  const reason = String(event?.reason ?? "");
  switch (event?.name) {
    case "tool": {
      if (reason === "read_cart") return "Reading your cart";
      if (reason.startsWith("add_to_cart")) return "Adding to your cart";
      if (reason.startsWith("remove_from_cart")) return "Removing from your cart";
      const [tool, path = ""] = reason.split(" → ");
      if (tool === "open_product") return "Opening a product page";
      return searchedFor(path.trim());
    }
    case "model_planned": {
      const plan = reason.replace(/\s*\([\d.]+ s[^)]*\)\s*$/, "").replace(/Part \d+: /g, "");
      return plan && plan !== "no product to find" ? "Planned: " + plan : "Understood the request";
    }
    case "product_read": return "Read " + reason.split(": ")[0];
    case "listing_reported": {
      const pages = reason.match(/from (\d+) pages?/);
      return pages ? "Checked " + pages[1] + (pages[1] === "1" ? " result page" : " result pages") : "Checked the results";
    }
    case "cart_read": return "Read your cart";
    case "cart_changed": return /failed/.test(reason) ? "Tried to change your cart" : "Updated your cart";
    case "answer_check_failed": return "Double-checked the answer";
    case "model_answered": return "Wrote the answer";
    case "page_failed": return "A page could not be read";
    default: return null;
  }
}

/** The quiet line a finished turn folds into: "Worked for 24 s · 7 steps". */
export function workLine(seconds, count) {
  return "Worked for " + seconds + " s · " + count + (count === 1 ? " step" : " steps");
}

/** The plain-word steps of a turn, in order, without repeats in a row. */
export function turnSteps(events) {
  const steps = [];
  for (const event of events || []) {
    const text = stepText(event);
    if (text && steps[steps.length - 1] !== text) steps.push(text);
  }
  return steps;
}
