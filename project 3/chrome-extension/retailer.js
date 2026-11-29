export const STORE = "https://www.tunisianet.com.tn";
export const CART = STORE + "/panier?action=show";
export const CHECKOUT = STORE + "/commande";
export const catalogPatterns = {
  product: String.raw`^/(?:[a-z0-9_%.-]+/)*([1-9][0-9]*)-[a-z0-9_%.-]+\.html$`,
  listing: String.raw`^/(?:[1-9][0-9]*[-_][a-z0-9_%.-]+|recherche|fabricants|fournisseurs|nouveaux-produits|promotions|meilleures-ventes)$`,
  unsafe: String.raw`%2f|%5c|%2e|%25`,
};

export function catalogUrl(value) {
  let url;
  try {
    url = new URL(value);
  } catch {
    return null;
  }
  if (url.origin !== STORE || url.username || url.password) return null;
  if (new RegExp(catalogPatterns.unsafe, "i").test(url.pathname)) return null;
  if (new RegExp(catalogPatterns.product, "i").test(url.pathname)) return STORE + url.pathname;
  if (url.pathname === "/") url.pathname = "/2-accueil";
  if (!new RegExp(catalogPatterns.listing, "i").test(url.pathname)) return null;
  const original = url.searchParams;
  const query = [];
  if (url.pathname === "/recherche") {
    const search = (original.get("s") || "").trim().replace(/\s+/g, " ");
    if (!search || [...search].length > 120) return null;
    query.push(["s", search]);
  }
  const order = original.get("order");
  if (/^product\.(?:price|name|position|date_add|quantity|random|sales)\.(?:asc|desc)$/.test(order)) query.push(["order", order]);
  const facets = original.get("q");
  if (facets && [...facets].length <= 500 && !/[\x00-\x1f]/.test(facets)) query.push(["q", facets]);
  const page = original.get("page");
  if (page && page !== "1" && /^[1-9]\d{0,3}$/.test(page)) query.push(["page", page]);
  const encode = text => encodeURIComponent(text).replace(/[!'()*]/g, char => "%" + char.charCodeAt(0).toString(16).toUpperCase()).replaceAll("%20", "+");
  return STORE + url.pathname + (query.length ? "?" + query.map(([key, value]) => key + "=" + encode(value)).join("&") : "");
}

// Chrome serializes this function for the isolated world. It uses only its arguments and DOM APIs.
export async function captureInPage(target, kind, useCurrent, patterns) {
  const url = new URL(target);
  if (location.origin !== "https://www.tunisianet.com.tn" || url.origin !== location.origin) {
    return { error: "unavailable" };
  }
  const current = new URL(location.href);
  const productPath = new RegExp(patterns.product, "i");
  const catalogPath = new RegExp(patterns.listing, "i");
  const unsafePath = new RegExp(patterns.unsafe, "i");
  const samePage = current.pathname === url.pathname &&
    ["s", "order", "q", "page"].every(key => (current.searchParams.get(key) || "") === (url.searchParams.get(key) || ""));
  let doc = document;
  if (!useCurrent || !samePage) {
    try {
      const response = await fetch(url.href, {
        method: "GET", credentials: "same-origin", cache: "no-store",
        redirect: "error", signal: AbortSignal.timeout(9000),
      });
      if ([401, 403, 429].includes(response.status)) return { error: "blocked" };
      if (!response.ok) return { error: "unavailable" };
      doc = new DOMParser().parseFromString(await response.text(), "text/html");
    } catch (error) {
      return { error: error.name === "TimeoutError" ? "timeout" : "unavailable" };
    }
  }
  if (doc.querySelector("#challenge-form, #cf-challenge-running")) return { error: "blocked" };
  const area = kind === "cart"
    ? doc.querySelector(".cart-grid")
    : doc.querySelector("#main") || doc.querySelector("main");
  if (!area) return { error: "unsupported_page" };

  const copy = area.cloneNode(true);
  for (const field of copy.querySelectorAll("input.js-cart-line-product-quantity")) {
    field.setAttribute("value", field.value);
  }
  if (kind === "catalog") {
    // Images are removed below; each product keeps one checked address of its
    // own photo (same store, image file) so the panel can show it on a card.
    const photo = node => {
      const image = node.querySelector(".product-cover img, #product-images img, .thumbnail img, img");
      const raw = image && (image.getAttribute("data-full-size-image-url") || image.getAttribute("data-src") || image.getAttribute("src"));
      if (!raw) return null;
      try {
        const link = new URL(raw, target);
        const safe = link.origin === url.origin && !link.username && !link.password &&
          !unsafePath.test(link.pathname) && /\.(?:jpe?g|png|webp)$/i.test(link.pathname);
        return safe ? link.origin + link.pathname : null;
      } catch {
        return null;
      }
    };
    for (const card of copy.querySelectorAll("[data-id-product]")) {
      const address = photo(card);
      if (address) card.setAttribute("data-specialist-image", address);
    }
    if (productPath.test(url.pathname)) {
      const address = photo(copy);
      if (address) copy.setAttribute("data-specialist-image", address);
    }
  }
  copy.querySelectorAll("script, style, noscript, iframe, svg, img, picture, button, input:not(.js-cart-line-product-quantity)")
    .forEach(element => element.remove());
  const attributes = new Set(["id", "class", "itemprop", "itemtype", "href", "content", "rel", "data-id-product", "data-id-product-attribute", "data-product-type", "value", "aria-disabled", "data-specialist-image"]);
  for (const element of [copy, ...copy.querySelectorAll("*")]) {
    for (const attribute of [...element.attributes]) {
      if (!attributes.has(attribute.name)) element.removeAttribute(attribute.name);
    }
    if (element.tagName === "A" && element.hasAttribute("href")) {
      // Drop cart mutation links, tokens, and external links before forwarding markup.
      const href = element.getAttribute("href");
      try {
        const link = new URL(href, target);
        const listing = catalogPath.test(link.pathname);
        const product = productPath.test(link.pathname);
        const readable = kind === "cart" ? (product || link.pathname === "/commande") : (product || listing);
        if (link.origin !== url.origin || link.username || link.password || unsafePath.test(link.pathname) || !readable) {
          element.removeAttribute("href");
        } else {
          const parameters = new URLSearchParams();
          if (listing) {
            for (const key of ["s", "order", "q", "page"]) {
              if (link.searchParams.has(key)) parameters.set(key, link.searchParams.get(key));
            }
          }
          // A checkout action with parameters is different from the verified native link.
          if (link.pathname === "/commande" && (link.search || link.hash)) element.removeAttribute("href");
          else element.setAttribute("href", link.origin + link.pathname + (parameters.size ? "?" + parameters : ""));
        }
      } catch {
        element.removeAttribute("href");
      }
    }
  }
  let html = kind === "cart" || copy.tagName === "MAIN" ? copy.outerHTML : "<main>" + copy.outerHTML + "</main>";
  if (kind === "catalog" && url.pathname === "/recherche") {
    const routes = new Map();
    for (const anchor of doc.querySelectorAll("header a[href], #header a[href], .breadcrumb a[href]")) {
      try {
        const link = new URL(anchor.getAttribute("href"), url);
        const title = anchor.textContent.trim().replace(/\s+/g, " ");
        if (link.origin === url.origin && !link.username && !link.password &&
            !unsafePath.test(link.pathname) && /^\/[1-9][0-9]*-[a-z0-9_%.-]+$/i.test(link.pathname)
            && title && title.length <= 120) routes.set(link.pathname, title);
      } catch {
        continue;
      }
    }
    if (routes.size) {
      const nav = document.createElement("nav");
      nav.setAttribute("data-specialist-categories", "");
      for (const [path, title] of [...routes].slice(0, 300)) {
        const anchor = document.createElement("a");
        anchor.href = url.origin + path;
        anchor.textContent = title;
        nav.append(anchor);
      }
      if (html.length + nav.outerHTML.length <= 500000) html += nav.outerHTML;
    }
  }
  if (kind === "catalog" && !productPath.test(url.pathname)) {
    // Pass the store's own price slider so the assistant can filter by price.
    const slider = doc.querySelector("[data-slider-label][data-slider-unit]");
    if (slider) {
      const nav = document.createElement("nav");
      nav.setAttribute("data-specialist-price", "");
      for (const key of ["label", "unit", "min", "max"]) {
        const value = (slider.getAttribute("data-slider-" + key) || "").trim().slice(0, 40);
        if (value) nav.setAttribute("data-" + key, value);
      }
      if (html.length + nav.outerHTML.length <= 500000) html += nav.outerHTML;
    }
  }
  if (kind === "catalog") {
    const canonical = doc.querySelector("link[rel=canonical][href]");
    if (canonical) {
      try {
        const link = new URL(canonical.getAttribute("href"), target);
        if (link.origin === url.origin && !link.username && !link.password &&
            !unsafePath.test(link.pathname) && productPath.test(link.pathname)) {
          const marker = document.createElement("link");
          marker.rel = "canonical";
          marker.href = link.origin + link.pathname;
          html = marker.outerHTML + html;
        } else if (productPath.test(url.pathname)) {
          return { error: "unsupported_page" };
        }
      } catch {
        return { error: "unsupported_page" };
      }
    }
  }
  if (html.length > 500000) return { error: "unsupported_page" };
  return { html, ...(kind === "catalog" && useCurrent && samePage ? { historical: true } : {}) };
}

// Chrome serializes this function into a Tunisianet tab, like captureInPage.
// It adds or removes the products the assistant asked for, the way the store's
// own buttons do: the product page's add-to-cart form (with its own token) and
// the cart page's remove link. Only product pages of the store are accepted.
export async function cartChangeInPage(items, patterns) {
  if (location.origin !== "https://www.tunisianet.com.tn") return items.map(item => ({ id: String(item.id), ok: false, error: "unavailable" }));
  const productPath = new RegExp(patterns.product, "i");
  const read = async path => {
    const response = await fetch(path, { credentials: "same-origin", cache: "no-store", redirect: "error", signal: AbortSignal.timeout(9000) });
    if (!response.ok) throw new Error("page " + response.status);
    return new DOMParser().parseFromString(await response.text(), "text/html");
  };
  const results = [];
  for (const item of items.slice(0, 5)) {
    const id = String(item.id);
    try {
      const url = new URL(item.url);
      if (url.origin !== location.origin || !productPath.test(url.pathname) || !url.pathname.includes("/" + id + "-")) {
        results.push({ id, ok: false, error: "not a store product page" });
        continue;
      }
      if (item.action === "remove") {
        const cart = await read("/panier?action=show");
        const link = [...cart.querySelectorAll("a.remove-from-cart[href]")]
          .map(anchor => new URL(anchor.getAttribute("href"), location.origin))
          .find(link => link.origin === location.origin && link.searchParams.get("id_product") === id);
        if (!link) {
          results.push({ id, ok: false, error: "not in the cart" });
          continue;
        }
        link.searchParams.set("ajax", "1");
        link.searchParams.set("action", "update");
        const response = await fetch(link.href, { credentials: "same-origin", headers: { Accept: "application/json" } });
        results.push(response.ok ? { id, ok: true } : { id, ok: false, error: "the store refused (" + response.status + ")" });
        continue;
      }
      const page = await read(url.pathname);
      const form = page.querySelector("#add-to-cart-or-refresh");
      const button = form?.querySelector("[data-button-action='add-to-cart']");
      if (!form || !button) {
        results.push({ id, ok: false, error: "the page has no add-to-cart button" });
        continue;
      }
      if (button.disabled || button.hasAttribute("disabled")) {
        results.push({ id, ok: false, error: "out of stock or not orderable" });
        continue;
      }
      const action = new URL(form.getAttribute("action") || "/panier", location.origin);
      if (action.origin !== location.origin) {
        results.push({ id, ok: false, error: "unexpected form" });
        continue;
      }
      const body = new URLSearchParams();
      for (const field of form.querySelectorAll("input[name], select[name]")) {
        if ((field.type === "radio" || field.type === "checkbox") && !field.checked) continue;
        body.set(field.name, field.value);
      }
      body.set("qty", String(Math.min(10, Math.max(1, Number(item.quantity) || 1))));
      body.set("add", "1");
      body.set("action", "update");
      body.set("ajax", "1");
      const response = await fetch(action.href, {
        method: "POST", credentials: "same-origin", body,
        headers: { Accept: "application/json", "Content-Type": "application/x-www-form-urlencoded" },
      });
      const reply = await response.json().catch(() => null);
      const problem = reply && (reply.hasError || reply.success === false) ? [].concat(reply.errors || []).join(" ").slice(0, 160) || "the store refused" : null;
      results.push(response.ok && reply && !problem ? { id, ok: true } : { id, ok: false, error: problem || "the store refused (" + response.status + ")" });
    } catch (error) {
      results.push({ id, ok: false, error: String(error.message || error).slice(0, 160) });
    }
  }
  return results;
}
