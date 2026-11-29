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
const words = text => fold(text).match(/[a-z0-9]+/g) || [];

/**
 * The store page of the one product whose title holds every word of `name`
 * ("MSI Thin GF63" in "PC Portable Gamer MSI Thin GF63 i5 ..."), or null when
 * no product or more than one fits.
 */
export function productLink(name, products = []) {
  const wanted = words(name);
  if (!wanted.length) return null;
  const fits = products.filter(product => {
    const title = new Set(words(product?.title));
    return wanted.every(word => title.has(word));
  });
  const links = [...new Set(fits.map(product => storeLink(product.url)).filter(Boolean))];
  return links.length === 1 ? links[0] : null;
}

function anchor(doc, href, child) {
  const link = doc.createElement("a");
  link.setAttribute("href", href);
  link.setAttribute("target", "_blank");
  link.setAttribute("rel", "noopener noreferrer");
  link.append(child);
  return link;
}

function inline(doc, text, products = []) {
  const fragment = doc.createDocumentFragment();
  let last = 0;
  for (const match of text.matchAll(INLINE)) {
    if (match.index > last) fragment.append(doc.createTextNode(text.slice(last, match.index)));
    const [whole, bold, boldAlt, label, href, bare] = match;
    if (bold !== undefined || boldAlt !== undefined) {
      const strong = doc.createElement("strong");
      strong.append(doc.createTextNode(bold ?? boldAlt));
      // A product named in bold links to its page when exactly one card fits.
      const target = productLink(bold ?? boldAlt, products);
      fragment.append(target ? anchor(doc, target, strong) : strong);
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
  if (last < text.length) fragment.append(doc.createTextNode(text.slice(last)));
  return fragment;
}

/** Light Markdown (bold, lists, line breaks, store links) as DOM nodes. */
export function renderReply(doc, text, products = []) {
  const root = doc.createElement("div");
  root.className = "reply";
  root.setAttribute("dir", "auto");
  let list = null;
  let lines = [];
  const flush = () => {
    if (!lines.length) return;
    const paragraph = doc.createElement("p");
    lines.forEach((line, index) => {
      if (index) paragraph.append(doc.createElement("br"));
      paragraph.append(inline(doc, line, products));
    });
    root.append(paragraph);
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
    item.append(inline(doc, bullet[2], products));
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
    case "answer_check_failed": return "Double-checked the answer";
    case "model_answered": return "Wrote the answer";
    case "page_failed": return "A page could not be read";
    default: return null;
  }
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
