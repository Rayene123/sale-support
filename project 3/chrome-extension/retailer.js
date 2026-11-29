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
  copy.querySelectorAll("script, style, noscript, iframe, svg, img, picture, button, input:not(.js-cart-line-product-quantity)")
    .forEach(element => element.remove());
  const attributes = new Set(["id", "class", "itemprop", "itemtype", "href", "content", "rel", "data-id-product", "data-id-product-attribute", "data-product-type", "value", "aria-disabled"]);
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
