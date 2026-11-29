// Drive the actual capture function with deterministic DOM and fetch doubles.
import { captureInPage, catalogPatterns } from "../chrome-extension/retailer.js";

const url = "https://www.tunisianet.com.tn/maison/1041-fixture.html";

class FixtureElement {
  constructor(tag, attributes = {}, children = [], text = "") {
    this.tagName = tag.toUpperCase();
    this.attrs = { ...attributes };
    this.children = children;
    this.text = text;
  }
  get attributes() {
    return Object.entries(this.attrs).map(([name, value]) => ({ name, value }));
  }
  get outerHTML() {
    const attrs = Object.entries(this.attrs).map(([key, value]) => " " + key + '="' + value + '"').join("");
    const tag = this.tagName.toLowerCase();
    return "<" + tag + attrs + ">" + this.text + this.children.map(node => node.outerHTML).join("") + "</" + tag + ">";
  }
  hasAttribute(key) { return key in this.attrs; }
  getAttribute(key) { return this.attrs[key] ?? null; }
  removeAttribute(key) { delete this.attrs[key]; }
  setAttribute(key, value) { this.attrs[key] = String(value); }
  // The fixture pages have no product photo.
  querySelector() { return null; }
  cloneNode() {
    return new FixtureElement(this.tagName, this.attrs, this.children.map(child => child.cloneNode()), this.text);
  }
  querySelectorAll(selector) {
    if (selector === "*") return this.children.flatMap(child => [child, ...child.querySelectorAll("*")]);
    return [];
  }
}

function fixture(price, status) {
  const root = new FixtureElement("main", {}, [
    new FixtureElement("div", { "data-id-product": "1041", "data-secret-marker": "drop-this", itemtype: "https://schema.org/Product" }, [
      new FixtureElement("h1", { itemprop: "name" }, [], "Bouilloire Lirio"),
      new FixtureElement("div", { class: "current-price" }, [new FixtureElement("span", { itemprop: "price" }, [], price)]),
      new FixtureElement("span", { id: "product-availability" }, [], status),
      new FixtureElement("aside", { class: "arbitrary" }, [
        new FixtureElement("h2", {}, [], "Different offer"),
        new FixtureElement("span", { id: "stock_availability" }, [], "En stock"),
      ]),
    ]),
  ]);
  return { querySelector: selector => selector === "main" ? root : null };
}

globalThis.location = new URL(url);
globalThis.document = fixture("18 DT", "En stock");
globalThis.fetch = async (target, options) => {
  if (target !== url || options.cache !== "no-store") throw new Error("Expected fresh fetch");
  return { ok: true, text: async () => "fresh" };
};
globalThis.DOMParser = class {
  parseFromString(text, type) {
    if (text !== "fresh" || type !== "text/html") throw new Error("Wrong response");
    return fixture("80 DT", "Sur commande");
  }
};
const historical = await captureInPage(url, "catalog", true, catalogPatterns);
const current = await captureInPage(url, "catalog", false, catalogPatterns);
process.stdout.write(JSON.stringify({ url, historical, current }));
