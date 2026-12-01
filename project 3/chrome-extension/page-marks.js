// Marks the agent's picks on the Tunisianet listing the shopper is looking
// at. Purely visual and reversible: it dims the other product tiles, pins a
// small badge on the picks, and can scroll to one tile. It never clicks or
// changes anything on the site. Tiles are matched by product id or product
// URL, never by name.

const PRODUCT = /\/([1-9][0-9]*)-[^/]+\.html$/;

/** The product id in a store product URL, or null. */
export function productId(url) {
  try {
    const link = new URL(url);
    if (link.origin !== "https://www.tunisianet.com.tn") return null;
    const match = link.pathname.match(PRODUCT);
    return match ? match[1] : null;
  } catch {
    return null;
  }
}

/**
 * Which tiles to mark: `tiles` are [{id, url}] read from the page, `picks`
 * the reply's products in order ({url}). Returns {id: "best" | "alt"} for
 * tiles that are picks; every other tile is dimmed.
 */
export function tileMarks(tiles, picks) {
  const wanted = picks.map(pick => ({ id: productId(pick.url), path: pathOf(pick.url) })).filter(pick => pick.id || pick.path);
  const marks = {};
  for (const tile of tiles) {
    const rank = wanted.findIndex(pick => (pick.id && pick.id === String(tile.id)) || (pick.path && pick.path === pathOf(tile.url)));
    if (rank >= 0) marks[tile.id] = rank === 0 ? "best" : "alt";
  }
  return marks;
}

function pathOf(url) {
  try {
    const link = new URL(url);
    return link.origin === "https://www.tunisianet.com.tn" ? link.pathname : null;
  } catch {
    return null;
  }
}

// ---- functions Chrome runs in the page (they use only their arguments) ----

/** The product tiles on the page: their id and product link. */
export function readTilesInPage() {
  return [...document.querySelectorAll("[data-id-product]")]
    .filter(tile => tile.querySelector("a[href]") && !tile.closest("[data-id-product] [data-id-product]"))
    .map(tile => ({
      id: tile.getAttribute("data-id-product"),
      url: (tile.querySelector(".product-title a[href], a[href*='.html']") || tile.querySelector("a[href]")).href,
    }))
    .slice(0, 200);
}

/** Apply (marks is {id: "best"|"alt"}), clear (marks null), or show one tile. */
export function marksInPage(marks, labels, showId) {
  const STYLE = "specialist-marks-style";
  const root = document.documentElement;
  const tiles = [...document.querySelectorAll("[data-id-product]")];
  const clear = () => {
    document.getElementById(STYLE)?.remove();
    for (const badge of document.querySelectorAll(".specialist-badge")) badge.remove();
    for (const tile of tiles) tile.classList.remove("specialist-dim", "specialist-pick", "specialist-pulse");
    root.removeAttribute("data-specialist-marks");
  };
  if (showId) {
    const tile = tiles.find(node => node.getAttribute("data-id-product") === String(showId));
    if (!tile) return { found: false };
    tile.scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "center" });
    tile.classList.remove("specialist-pulse");
    void tile.offsetWidth;
    tile.classList.add("specialist-pulse");
    return { found: true };
  }
  clear();
  if (!marks) return { cleared: true };
  const style = document.createElement("style");
  style.id = STYLE;
  style.textContent = [
    ".specialist-dim{opacity:.35;filter:grayscale(.6);transition:opacity .3s,filter .3s}",
    ".specialist-dim:hover{opacity:.8;filter:none}",
    ".specialist-pick{position:relative;outline:2px solid #4f46e5;outline-offset:3px;border-radius:6px}",
    ".specialist-badge{position:absolute;top:6px;left:6px;z-index:5;padding:2px 8px;border-radius:999px;",
    "font:700 11px/1.6 system-ui,sans-serif;color:#fff;background:linear-gradient(135deg,#4f46e5,#7c3aed);",
    "box-shadow:0 2px 6px rgba(0,0,0,.25);pointer-events:none}",
    ".specialist-badge.alt{background:#4b5563}",
    "@keyframes specialist-pulse{0%,100%{box-shadow:0 0 0 0 rgba(79,70,229,0)}40%{box-shadow:0 0 0 10px rgba(79,70,229,.35)}}",
    ".specialist-pulse{animation:specialist-pulse .9s ease-out 2}",
  ].join("");
  document.head.append(style);
  let marked = 0;
  for (const tile of tiles) {
    const kind = marks[tile.getAttribute("data-id-product")];
    if (!kind) {
      tile.classList.add("specialist-dim");
      continue;
    }
    tile.classList.add("specialist-pick");
    const badge = document.createElement("span");
    badge.className = "specialist-badge " + kind;
    badge.textContent = kind === "best" ? labels.best : labels.alt;
    tile.append(badge);
    marked += 1;
  }
  root.setAttribute("data-specialist-marks", "");
  return { marked };
}
