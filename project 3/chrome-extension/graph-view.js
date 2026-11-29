const SVG_NS = "http://www.w3.org/2000/svg";
const labels = {
  interpret: "Understand", route: "Choose action", collect: "Read evidence", reply: "Write reply",
  __start__: "Start", __end__: "Finish", step: "Route", clarify: "Clarify",
  research: "Research", verify: "Verify", wait: "Pause", consume: "Apply reply",
  review: "Review cart", wait_for_checkout: "Wait for click", recheck: "Recheck",
  think: "Model step", act: "Run tool", finish: "Send reply",
};

// The assistant's loop: the model thinks, a tool runs, a page read pauses
// for the browser (collect), and the loop returns to the model until it answers.
const assistantLayout = {
  __start__: [70, 30], think: [70, 100], act: [230, 100], collect: [230, 180],
  finish: [70, 180], __end__: [70, 250],
};
const assistantPaths = {
  "__start__:think": "M70 46 V83",
  "think:act": "M114 100 H185",
  "think:finish": "M70 116 V163",
  "think:think": "M26 100 H8 V70 H50 V83",
  "act:think": "M185 108 H114",
  "act:act": "M274 100 H300 V70 H250 V83",
  "act:collect": "M230 116 V163",
  "collect:think": "M186 172 L104 116",
  "collect:act": "M250 163 V116",
  "collect:collect": "M274 180 H300 V210 H250 V197",
  "finish:__end__": "M70 196 V233",
};

const researchLayout = {
  __start__: [42, 30], step: [176, 30], __end__: [307, 30], clarify: [52, 119],
  research: [176, 119], verify: [298, 119], wait: [52, 219], consume: [176, 219],
};
const cartLayout = {
  __start__: [50, 39], review: [170, 39], __end__: [292, 39],
  wait_for_checkout: [170, 115], recheck: [292, 115],
};
const researchPaths = {
  "__start__:step": "M85 30 H131",
  "step:__end__": "M220 30 H262",
  "step:clarify": "M153 46 V70 H52 V102",
  "step:research": "M176 46 V102",
  "step:verify": "M198 46 V58 H321 V102",
  "verify:step": "M268 102 V84 H211 V46",
  "research:__end__": "M220 119 H235 V165 H352 V53 H324 V46",
  "research:wait": "M158 135 V177 H66 V202",
  "clarify:wait": "M39 135 V202",
  "wait:consume": "M96 219 H131",
  "consume:step": "M176 235 V258 H4 V57 H138 V46",
};
const cartPaths = {
  "__start__:review": "M94 39 H125",
  "review:__end__": "M214 39 H247",
  "review:wait_for_checkout": "M170 55 V98",
  "wait_for_checkout:recheck": "M214 107 H247",
  "recheck:wait_for_checkout": "M247 124 H214",
  "recheck:__end__": "M292 98 V55",
};

const turnLayout = {
  __start__: [68, 32], interpret: [68, 91], route: [68, 150],
  collect: [244, 150], reply: [68, 219], __end__: [68, 278],
};
const turnPaths = {
  "__start__:interpret": "M68 48 V74", "interpret:route": "M68 107 V133",
  "route:collect": "M112 150 H199", "route:reply": "M68 166 V202",
  "collect:reply": "M244 166 V219 H113", "reply:__end__": "M68 235 V261",
  "collect:collect": "M288 150 H317 V114 H244 V133",
};

function svgNode(name, attributes = {}) {
  const node = document.createElementNS(SVG_NS, name);
  for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
  return node;
}

export function buildGraph(topology, kind) {
  // A turn answered by the local model has its own loop; an older rule turn
  // keeps the interpret / route / reply layout.
  const assistant = kind === "turn" && topology.nodes.includes("think");
  const layout = assistant ? assistantLayout : kind === "turn" ? turnLayout : kind === "cart" ? cartLayout : researchLayout;
  const paths = assistant ? assistantPaths : kind === "turn" ? turnPaths : kind === "cart" ? cartPaths : researchPaths;
  const nodes = new Map();
  const links = new Map();
  const unknown = topology.nodes.filter(node => !layout[node]);
  const baseHeight = assistant ? 275 : kind === "turn" ? 303 : kind === "cart" ? 145 : 267;
  const positions = { ...layout };
  unknown.forEach((node, index) => { positions[node] = [55 + index % 3 * 120, baseHeight + 24 + Math.floor(index / 3) * 40]; });
  const svg = svgNode("svg", {
    viewBox: "0 0 358 " + (baseHeight + Math.ceil(unknown.length / 3) * 41),
    role: "img", "aria-label": "Compiled LangGraph workflow",
  });
  const marker = svgNode("marker", { id: "arrow", viewBox: "0 0 9 9", refX: 8, refY: 4.5, markerWidth: 6, markerHeight: 6, orient: "auto" });
  marker.append(svgNode("path", { d: "M0 0 L9 4.5 L0 9 Z" }));
  const defs = svgNode("defs");
  defs.append(marker);
  svg.append(defs);
  for (const edge of topology.edges) {
    const key = edge.source + ":" + edge.target;
    const [x, y] = positions[edge.source];
    const [tx, ty] = positions[edge.target];
    const path = svgNode("path", {
      d: paths[key] || "M" + x + " " + (y + 17) + " L" + tx + " " + (ty - 17),
      class: edge.conditional ? "edge conditional" : "edge",
      "marker-end": "url(#arrow)",
    });
    links.set(key, path);
    svg.append(path);
  }
  for (const name of topology.nodes) {
    const [x, y] = positions[name];
    const group = svgNode("g");
    group.append(svgNode("rect", { x: x - 44, y: y - 16, width: 88, height: 32, rx: 7 }));
    const text = svgNode("text", { x, y });
    text.textContent = labels[name] || name;
    group.append(text);
    nodes.set(name, group);
    svg.append(group);
  }
  return {
    svg,
    highlight(current, previous) {
      for (const [name, element] of nodes) element.classList.toggle("active", current.includes(name));
      for (const [key, element] of links) {
        element.classList.toggle("active-edge", previous.some(from => current.some(to => key === from + ":" + to)));
      }
    },
  };
}

const reasonLabels = {
  new_request: "Started a new research case.",
  search_catalog: "Searched the Tunisianet catalog.",
  browse_ssds_by_price: "Opened the SSD catalog sorted by price.",
  inspect_fresh_listing: "Fetched a fresh product page for current price or availability.",
  search_by_requested_product: "Tried searching with the requested product name.",
  product_identity_unresolved: "The detail page did not establish the product identity.",
  partial_verified: "Returned verified matches from a partial search.",
  below_budget: "The price is below the requested range.",
  inspect_current_page: "Asked to inspect the current product page.",
  refine_search_by_requirements: "Refined the catalog search using your requirements.",
  verified_match: "A product met every required check.",
  no_matching_offer: "The checked pages yielded no matching offer.",
  evidence_unresolved: "The available evidence did not resolve every requirement.",
  parsed: "Read the retailer page.",
  page_budget_exhausted: "Stopped at the page limit.",
  review: "The cart is ready to review.",
  empty: "The retailer reported an empty cart.",
  unavailable: "The retailer did not expose an available checkout.",
  cart_unchanged: "The cart was unchanged. Authorized the native checkout link.",
  cart_changed: "The cart changed. A new review is required.",
  checkout_no_longer_available: "Checkout is no longer available for this cart.",
  interface_mismatch: "The interface doesn’t match.",
  form_factor_mismatch: "The form factor doesn’t match.",
  below_minimum_capacity: "The capacity is below your minimum.",
  product_query_mismatch: "The listing sells a different kind of product.",
  over_budget: "The price is over budget.",
  out_of_stock: "The listing is out of stock.",
};

export function stepCaption(step) {
  if (!step) return "";
  const stage = step.nodes.map(name => labels[name] || name).join(", ");
  const reason = step.reason || "";
  const detail = reasonLabels[reason]
    || (reason.startsWith("inspect_to_resolve_") ? "Asked for the detail page to verify missing facts." : reason.replaceAll("_", " "));
  const failures = (step.failed_checks || []).map(check => reasonLabels[check] || check.replaceAll("_", " "));
  return [stage, detail, ...failures].filter(Boolean).join(" · ");
}
