// Draws the technical view: flow graph, profiler timeline, inspector and
// decision tree, all inline SVG built node by node (text only through
// textContent). The scrubber's checkpoint drives all of them together.

import { AGENTS, agentView, boxOf, checkpoints, decisionTree, edgeCounts, inspect, isTeam, nodeTimes, overlaps, teamBoxes, timelineBars } from "./dashboard.js";

const SVG = "http://www.w3.org/2000/svg";
const reduced = () => matchMedia("(prefers-reduced-motion: reduce)").matches;

function svg(name, attributes = {}, text) {
  const node = document.createElementNS(SVG, name);
  for (const [key, value] of Object.entries(attributes)) if (value !== undefined && value !== null) node.setAttribute(key, value);
  if (text !== undefined) node.textContent = text;
  return node;
}

function html(name, className, text) {
  const node = document.createElement(name);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

const seconds = ms => (ms / 1000).toFixed(ms < 10000 ? 1 : 0) + " s";

// ---- flow graph ----------------------------------------------------------------

const BOX = { w: 132, h: 54 };
const PLACES = {
  __start__: [64, 160], think: [250, 160], act: [490, 80], collect: [490, 252], finish: [730, 160], __end__: [870, 160],
};
const LABELS = { __start__: "start", think: "Think", act: "Act", collect: "Read page", finish: "Finish", __end__: "end" };
const NOTES = { think: "model", act: "tools", collect: "browser", finish: "answer" };
const PATHS = {
  "__start__>think": "M76,160 L184,160",
  "think>act": "M286,133 C310,88 360,74 424,76",
  "act>think": "M424,96 C372,104 330,118 300,133",
  "act>collect": "M478,107 L478,225",
  "collect>act": "M502,225 L502,107",
  "collect>think": "M424,256 C346,258 286,232 266,187",
  "think>finish": "M316,160 C430,160 556,160 664,160",
  "finish>__end__": "M796,160 L858,160",
  "think>think": "M234,133 C212,92 288,92 266,133",
  "act>act": "M474,53 C452,12 528,12 506,53",
  "collect>collect": "M474,279 C452,320 528,320 506,279",
};

// ---- the team's flow graph -------------------------------------------------------

const TEAM_BOX = { w: 116, h: 58 };
const HUB = 7;
// Left to right: where each kind of node stands.
const TEAM_X = { __start__: 30, planner: 128, dispatch: 240, researcher: 356, collect: 472, optimizer: 588, writer: 716, critic: 844, __end__: 962 };
const STAGE = { __start__: 0, planner: 1, dispatch: 2, researcher: 3, collect: 4, optimizer: 5, writer: 6, critic: 7, __end__: 8 };
const kindOf = key => key.split(":")[0];

/** Where the team's nodes stand: researchers stacked, one per objective. */
export function teamLayout(boxes) {
  const researchers = boxes.filter(box => kindOf(box.key) === "researcher");
  const gap = 70;
  const top = 92;
  const stack = Math.max(1, researchers.length) * gap;
  const mid = top + stack / 2;
  const places = {};
  for (const key of ["__start__", "planner", "dispatch", "collect", "optimizer", "writer", "critic", "__end__"]) places[key] = [TEAM_X[key], mid];
  researchers.forEach((box, n) => { places[box.key] = [TEAM_X.researcher, top + gap / 2 + n * gap]; });
  return { places, height: top + stack + 96, top: top - 6, bottom: Math.max(top + stack - gap / 2 + TEAM_BOX.h / 2, mid + TEAM_BOX.h / 2) };
}

function half(key) {
  if (key.startsWith("__")) return [11, 11];
  if (key === "dispatch" || key === "collect") return [HUB, HUB];
  return [TEAM_BOX.w / 2, TEAM_BOX.h / 2];
}

/** One edge of the team graph: straight on to the next stage, arched over or under otherwise. */
export function teamPath(from, to, layout, lane = 0) {
  const [ax, ay] = layout.places[from];
  const [bx, by] = layout.places[to];
  const [aw, ah] = half(from);
  const [bw, bh] = half(to);
  const step = STAGE[kindOf(to)] - STAGE[kindOf(from)];
  if (step === 1) {
    const x1 = ax + aw;
    const x2 = bx - bw;
    const middle = (x1 + x2) / 2;
    return `M${x1},${ay} C${middle},${ay} ${middle},${by} ${x2},${by}`;
  }
  if (step > 1) {
    const y = layout.top - 34 - 14 * lane;
    return `M${ax},${ay - ah} C${ax},${y} ${bx},${y} ${bx},${by - bh}`;
  }
  const y = layout.bottom + 26 + 16 * lane;
  return `M${ax},${ay + ah} C${ax},${y} ${bx},${y} ${bx},${by + bh}`;
}

/** The team's edges to draw: the graph's own, each researcher edge once per objective box. */
export function teamEdges(trace, boxes, counts) {
  const researchers = boxes.filter(box => kindOf(box.key) === "researcher").map(box => box.key);
  const edges = [];
  const seen = new Set();
  const add = (source, target) => {
    const key = source + ">" + target;
    if (!seen.has(key)) {
      seen.add(key);
      edges.push(key);
    }
  };
  for (const edge of trace.team.edges || []) {
    const sources = edge.source === "researcher" ? researchers : [edge.source];
    const targets = edge.target === "researcher" ? researchers : [edge.target];
    for (const source of sources) {
      for (const target of targets) {
        const key = source + ">" + target;
        // A back edge or a stop into one researcher box shows only when it was taken.
        const quiet = (edge.target === "researcher" && STAGE[kindOf(source)] > STAGE.researcher) || (edge.source === "researcher" && target === "__end__");
        if (!quiet || counts[key]) add(source, target);
      }
    }
  }
  for (const key of Object.keys(counts)) add(...key.split(">"));
  return edges.filter(key => key.split(">").every(node => node in STAGE || node.startsWith("researcher")));
}

function chartSvg(part) {
  const width = 296;
  const height = 150;
  const pad = { left: 30, right: 12, top: 24, bottom: 30 };
  const chart = svg("svg", { viewBox: `0 0 ${width} ${height}`, class: "pareto", role: "img", "aria-label": `${part.need}: price against must-haves missed` });
  // From a little under the cheapest to a little over the dearest, so close prices stay apart.
  const spread = Math.max(part.maxPrice - part.minPrice, part.maxPrice * 0.1);
  const low = Math.max(0, part.minPrice - spread * 0.12);
  const high = part.maxPrice + spread * 0.12;
  const x = price => pad.left + ((price - low) / (high - low)) * (width - pad.left - pad.right);
  const y = misses => pad.top + (misses / part.maxMisses) * (height - pad.top - pad.bottom);
  chart.append(svg("line", { x1: pad.left, x2: width - pad.right, y1: height - pad.bottom, y2: height - pad.bottom, class: "axis" }));
  chart.append(svg("line", { x1: pad.left, x2: pad.left, y1: pad.top, y2: height - pad.bottom, class: "axis" }));
  for (let misses = 0; misses <= part.maxMisses; misses += 1) {
    chart.append(svg("line", { x1: pad.left, x2: width - pad.right, y1: y(misses), y2: y(misses), class: "grid" }));
    chart.append(svg("text", { x: pad.left - 8, y: y(misses) + 4, class: "tick-y" }, String(misses)));
  }
  chart.append(svg("text", { x: pad.left, y: height - 10, class: "tick-x" }, (Math.round(low / 1000)).toLocaleString("fr-FR") + " DT"));
  chart.append(svg("text", { x: width - pad.right, y: height - 10, class: "tick-x end" }, (Math.round(high / 1000)).toLocaleString("fr-FR") + " DT"));
  chart.append(svg("text", { x: (pad.left + width - pad.right) / 2, y: height - 10, class: "axis-label" }, "price"));
  chart.append(svg("text", { x: pad.left, y: 11, class: "axis-label side" }, "must-haves missed ↓ · fewer is better"));
  // The front as a staircase: nothing is both cheaper and missing fewer must-haves.
  const front = part.points.filter(point => point.front).sort((a, b) => a.price - b.price);
  if (front.length > 1) {
    let d = `M${x(front[0].price)},${y(front[0].misses)}`;
    for (const point of front.slice(1)) d += ` H${x(point.price)} V${y(point.misses)}`;
    chart.append(svg("path", { d, class: "front" }));
  }
  for (const point of [...part.points].sort((a, b) => Number(a.front) - Number(b.front))) {
    const dot = svg("circle", { cx: x(point.price), cy: y(point.misses), r: point.pick ? 6 : 4, class: "point" + (point.front ? " on-front" : "") + (point.pick ? " pick" : "") });
    dot.append(svg("title", {}, `${point.title} · ${(Math.round(point.price / 1000)).toLocaleString("fr-FR")} DT · ${point.misses} missed${point.pick ? " · picked" : point.front ? " · on the front" : ""}`));
    chart.append(dot);
  }
  return chart;
}

export function createDashboard(root, { onSelect = () => {} } = {}) {
  const flow = root.querySelector("#dash-flow");
  const timeline = root.querySelector("#dash-timeline");
  const tip = root.querySelector("#dash-tip");
  const tree = root.querySelector("#dash-tree");
  const inspector = root.querySelector("#dash-inspector");
  let trace = null;
  let turn = null;
  let points = [];
  let current = 0;
  let selected = null;
  let model = null;
  let nodeShapes = {};
  let edgeShapes = {};
  let dot = null;
  let cursor = null;
  let barShapes = [];
  let places = PLACES;
  let team = false;
  let subShapes = {};

  function flowDefs() {
    const defs = svg("defs");
    // A fixed-size arrowhead, whatever the edge's thickness.
    const marker = svg("marker", { id: "flow-arrow", viewBox: "0 0 10 10", refX: 9, refY: 5, markerWidth: 9, markerHeight: 9, markerUnits: "userSpaceOnUse", orient: "auto-start-reverse" });
    marker.append(svg("path", { d: "M0,0 L10,5 L0,10 z", class: "arrow" }));
    const glow = svg("filter", { id: "flow-glow", x: "-30%", y: "-30%", width: "160%", height: "160%" });
    glow.append(svg("feGaussianBlur", { stdDeviation: 5, result: "blur" }));
    const merge = svg("feMerge");
    merge.append(svg("feMergeNode", { in: "blur" }), svg("feMergeNode", { in: "SourceGraphic" }));
    glow.append(merge);
    defs.append(marker, glow);
    flow.append(defs);
  }

  function edgeLabel(path, count) {
    const label = svg("text", { class: "edge-count" }, "×" + count);
    flow.append(label);
    // Placed at the middle of the drawn curve once it is in the page.
    requestAnimationFrame(() => {
      const middle = path.getPointAtLength(path.getTotalLength() / 2);
      label.setAttribute("x", middle.x.toFixed(1));
      label.setAttribute("y", (middle.y - 7).toFixed(1));
    });
  }

  function drawTeamFlow() {
    flow.replaceChildren();
    const boxes = teamBoxes(trace);
    const layout = teamLayout(boxes);
    places = layout.places;
    flow.setAttribute("viewBox", `0 0 1000 ${layout.height}`);
    flowDefs();
    const counts = edgeCounts(trace);
    const most = Math.max(1, ...Object.values(counts));
    edgeShapes = {};
    let over = 0;
    let under = 0;
    for (const key of teamEdges(trace, boxes, counts)) {
      const [from, to] = key.split(">");
      if (!places[from] || !places[to]) continue;
      const step = STAGE[kindOf(to)] - STAGE[kindOf(from)];
      const d = teamPath(from, to, layout, step > 1 ? over++ : step < 1 ? under++ : 0);
      const count = counts[key] || 0;
      const path = svg("path", { d, class: "edge" + (count ? " taken" : ""), "marker-end": "url(#flow-arrow)" });
      path.style.strokeWidth = count ? (1.5 + 3.5 * count / most).toFixed(1) : "1.2";
      flow.append(path);
      edgeShapes[key] = path;
      if (count) edgeLabel(path, count);
    }
    const times = nodeTimes(trace);
    const total = Math.max(1, ...Object.values(times));
    nodeShapes = {};
    subShapes = {};
    const nodes = [
      { key: "__start__", name: "start" }, ...boxes.slice(0, 1), { key: "dispatch", name: "dispatch" },
      ...boxes.slice(1, -3), { key: "collect", name: "collect" }, ...boxes.slice(-3), { key: "__end__", name: "end" },
    ];
    for (const node of nodes) {
      const [x, y] = places[node.key];
      const group = svg("g", { class: "node" + (node.part === undefined && !AGENTS[kindOf(node.key)] ? " hub" : ""), "data-node": node.key });
      if (node.key.startsWith("__")) {
        group.append(svg("circle", { cx: x, cy: y, r: 11, class: "terminal" }));
        if (node.key === "__end__") group.append(svg("circle", { cx: x, cy: y, r: 6, class: "terminal-core" }));
        group.append(svg("text", { x, y: y + 28, class: "node-note" }, node.name));
      } else if (!AGENTS[kindOf(node.key)]) {
        // dispatch and collect only route between the agents.
        group.append(svg("circle", { cx: x, cy: y, r: HUB, class: "hub-dot" }));
        group.append(svg("text", { x, y: y + 22, class: "node-note" }, node.name));
      } else {
        group.setAttribute("tabindex", 0);
        const share = (times[node.key] || 0) / total;
        const box = svg("rect", { x: x - TEAM_BOX.w / 2, y: y - TEAM_BOX.h / 2, width: TEAM_BOX.w, height: TEAM_BOX.h, rx: 12, class: "node-box agent-" + kindOf(node.key) });
        box.style.fill = `color-mix(in oklab, var(--warm) ${Math.round(share * 55)}%, var(--node))`;
        group.append(box);
        group.append(svg("text", { x, y: y - 9, class: "node-label" }, node.name));
        const note = svg("text", { x, y: y + 7, class: "node-note" }, trim(node.note, 17));
        group.append(note);
        group.append(svg("text", { x, y: y + 21, class: "node-time" }, seconds(times[node.key] || 0)));
        subShapes[node.key] = { note, text: trim(node.note, 17) };
        group.append(svg("title", {}, node.name + (node.note ? " · " + node.note : "")));
      }
      group.addEventListener("click", () => {
        const first = points.findIndex(point => point.node === node.key);
        if (first >= 0) setCheckpoint(first, true);
      });
      flow.append(group);
      nodeShapes[node.key] = group;
    }
    dot = svg("circle", { r: 6, class: "flow-dot" });
    flow.append(dot);
  }

  function drawFlow() {
    if (team) return drawTeamFlow();
    places = PLACES;
    flow.replaceChildren();
    flow.setAttribute("viewBox", "0 0 940 330");
    flowDefs();
    const counts = edgeCounts(trace);
    const most = Math.max(1, ...Object.values(counts));
    edgeShapes = {};
    for (const [key, d] of Object.entries(PATHS)) {
      const count = counts[key] || 0;
      const path = svg("path", { d, class: "edge" + (count ? " taken" : ""), "marker-end": "url(#flow-arrow)" });
      path.style.strokeWidth = count ? (1.5 + 3.5 * count / most).toFixed(1) : "1.2";
      flow.append(path);
      edgeShapes[key] = path;
      if (count) edgeLabel(path, count);
    }
    const times = nodeTimes(trace);
    const total = Math.max(1, ...Object.values(times));
    nodeShapes = {};
    for (const [node, [x, y]] of Object.entries(PLACES)) {
      const group = svg("g", { class: "node", "data-node": node, tabindex: node.startsWith("__") ? undefined : 0 });
      if (node.startsWith("__")) {
        group.append(svg("circle", { cx: x, cy: y, r: 11, class: "terminal" }));
        if (node === "__end__") group.append(svg("circle", { cx: x, cy: y, r: 6, class: "terminal-core" }));
        group.append(svg("text", { x, y: y + 28, class: "node-note" }, LABELS[node]));
      } else {
        const share = (times[node] || 0) / total;
        const box = svg("rect", { x: x - BOX.w / 2, y: y - BOX.h / 2, width: BOX.w, height: BOX.h, rx: 12, class: "node-box" });
        // Warmer the more of the turn's time this node took.
        box.style.fill = `color-mix(in oklab, var(--warm) ${Math.round(share * 55)}%, var(--node))`;
        group.append(box);
        group.append(svg("text", { x, y: y - 5, class: "node-label" }, LABELS[node]));
        group.append(svg("text", { x, y: y + 14, class: "node-time" }, `${NOTES[node]} · ${seconds(times[node] || 0)}`));
        group.addEventListener("click", () => {
          const first = points.findIndex(point => point.node === node);
          if (first >= 0) setCheckpoint(first, true);
        });
      }
      flow.append(group);
      nodeShapes[node] = group;
    }
    dot = svg("circle", { r: 6, class: "flow-dot" });
    flow.append(dot);
  }

  function moveDot(from, to) {
    const path = edgeShapes[from + ">" + to];
    const place = places[to] || places.think || places.planner;
    if (!path || reduced()) {
      dot.setAttribute("cx", place[0]);
      dot.setAttribute("cy", place[1] - (team ? half(to)[1] : BOX.h / 2) - 8);
      return;
    }
    const length = path.getTotalLength();
    const started = performance.now();
    const step = now => {
      const t = Math.min(1, (now - started) / 450);
      const point = path.getPointAtLength(length * (1 - (1 - t) ** 3));
      dot.setAttribute("cx", point.x.toFixed(1));
      dot.setAttribute("cy", point.y.toFixed(1));
      if (t < 1) requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  }

  // ---- timeline ----------------------------------------------------------------

  function drawTimeline() {
    timeline.replaceChildren();
    const width = Math.max(640, timeline.clientWidth || timeline.parentElement.clientWidth || 900);
    const left = 112;
    const lane = 36;
    const top = 26;
    const lanes = model.timeline.lanes;
    const height = top + lanes.length * lane + 8;
    timeline.setAttribute("viewBox", `0 0 ${width} ${height}`);
    timeline.setAttribute("height", height);
    const { bars, total } = model.timeline;
    const scale = (width - left - 16) / total;
    const x = ms => left + ms * scale;
    // Second ticks at a readable step.
    const stepMs = [1000, 2000, 5000, 10000, 15000, 30000, 60000].find(size => total / size <= 10) || 120000;
    for (let ms = 0; ms <= total; ms += stepMs) {
      timeline.append(svg("line", { x1: x(ms), x2: x(ms), y1: top - 6, y2: height - 4, class: "tick" }));
      timeline.append(svg("text", { x: x(ms) + 3, y: top - 10, class: "tick-label" }, (ms / 1000).toFixed(0) + " s"));
    }
    lanes.forEach((name, n) => {
      const y = top + n * lane;
      timeline.append(svg("line", { x1: 0, x2: width, y1: y + lane, y2: y + lane, class: "lane-line" }));
      timeline.append(svg("text", { x: 4, y: y + lane / 2 + 4, class: "lane-label" }, name));
    });
    // Where page loads ran at the same time as the model.
    for (const span of team ? [] : overlaps(bars)) {
      timeline.append(svg("rect", { x: x(span.start), y: top, width: Math.max(2, (span.end - span.start) * scale), height: lane * 2, class: "overlap" }));
    }
    barShapes = [];
    for (const bar of bars) {
      const n = lanes.indexOf(bar.lane);
      const kind = bar.kind || bar.lane;
      const y = top + n * lane + 9;
      const w = Math.max(kind === "Answer check" && !bar.failed ? 3 : 4, bar.duration * scale);
      const rect = svg("rect", {
        x: x(bar.start), y, width: w, height: lane - 18, rx: 4,
        class: "bar " + kind.toLowerCase().replace(" ", "-") + (bar.failed ? " failed" : ""), tabindex: 0,
      });
      rect.addEventListener("mouseenter", event => showTip(event, bar));
      rect.addEventListener("mousemove", event => placeTip(event));
      rect.addEventListener("mouseleave", () => { tip.hidden = true; });
      rect.addEventListener("click", () => selectEvent(bar.indexes[bar.indexes.length - 1]));
      timeline.append(rect);
      if (w > 58) timeline.append(svg("text", { x: x(bar.start) + 6, y: y + 12, class: "bar-label" }, String(bar.label).slice(0, Math.floor(w / 7))));
      barShapes.push({ bar, rect });
    }
    cursor = svg("line", { x1: left, x2: left, y1: top - 6, y2: height - 4, class: "cursor" });
    timeline.append(cursor);
    timeline.dataset.scale = String(scale);
    timeline.dataset.left = String(left);
  }

  function showTip(event, bar) {
    tip.replaceChildren();
    tip.append(html("strong", "", bar.label));
    const lines = [`${bar.kind ? bar.lane + " · " + bar.kind.toLowerCase() : bar.lane} · ${seconds(bar.duration)}`, `${seconds(bar.start)} → ${seconds(bar.end)}`];
    if (bar.usage?.promptTokens != null) lines.push(`read ${bar.usage.promptTokens} tok · wrote ${bar.usage.replyTokens ?? "?"} tok`);
    for (const line of lines) tip.append(html("span", "", line));
    tip.hidden = false;
    placeTip(event);
  }

  function placeTip(event) {
    const box = timeline.parentElement.getBoundingClientRect();
    tip.style.left = Math.min(box.width - 220, event.clientX - box.left + 12) + "px";
    tip.style.top = event.clientY - box.top + 14 + "px";
  }

  // ---- inspector -----------------------------------------------------------------

  function renderInspector(eventIndex, changes) {
    inspector.replaceChildren();
    const view = inspect(trace, eventIndex);
    if (!view) {
      inspector.append(html("p", "empty", "Select a node, a bar or a checkpoint."));
      return;
    }
    const at = model.timeline.bars.find(bar => bar.indexes.includes(eventIndex));
    inspector.append(html("p", "eyebrow", "Step " + (eventIndex + 1) + (at ? " · at " + seconds(at.end) : "")));
    inspector.append(html("h2", "", view.title));
    if (view.facts.length) {
      const list = html("dl", "facts");
      for (const [label, value] of view.facts) list.append(html("dt", "", label), html("dd", "", value));
      inspector.append(list);
    }
    for (const group of view.lists) {
      inspector.append(html("h3", "", group.title));
      const list = html("ul", "items" + (group.code ? " code" : "") + (group.muted ? " muted" : "") + (group.danger ? " danger" : ""));
      for (const item of group.items) list.append(html("li", "", item));
      inspector.append(list);
    }
    if (changes?.length) {
      inspector.append(html("h3", "", "What changed in the state"));
      const list = html("ul", "items changes");
      for (const change of changes) list.append(html("li", "", change));
      inspector.append(list);
    }
    if (team) renderAgent(boxFor(eventIndex));
  }

  // The agent the selected step belongs to: the event's own, else the checkpoint's box.
  function boxFor(eventIndex) {
    const event = trace.timeline?.[eventIndex];
    if (event && AGENTS[event.agent]) return boxOf(event.agent, event.objective);
    const node = points[current]?.node;
    return node && AGENTS[kindOf(node)] ? node : null;
  }

  function renderAgent(box) {
    const view = box && agentView(trace, box, turn);
    if (!view) return;
    const section = html("section", "agent-card");
    section.append(html("p", "eyebrow", "Agent"));
    section.append(html("h2", "", view.name));
    section.append(html("p", "agent-role", view.role));
    for (const [title, items] of [["Took in", view.input], ["Gave out", view.output]]) {
      section.append(html("h3", "", title));
      const list = html("ul", "items" + (title === "Gave out" ? " out" : ""));
      for (const item of items) list.append(html("li", "", item));
      section.append(list);
    }
    if (view.chart) {
      section.append(html("h3", "", "Pareto front: price against must-haves missed"));
      for (const part of view.chart.parts) {
        section.append(html("p", "chart-title", (part.number ? "Part " + part.number + " · " : "") + part.need));
        if (part.points.length) section.append(chartSvg(part));
        else section.append(html("p", "empty", "No priced product to plot."));
      }
      const key = html("p", "chart-key");
      key.append(html("span", "k-front", "on the front"), html("span", "k-pick", "picked for the whole set"), html("span", "k-other", "beaten"));
      section.append(key);
    }
    inspector.append(section);
  }

  function selectEvent(eventIndex) {
    const point = points.findIndex(item => item.eventIndex >= eventIndex);
    if (point >= 0) setCheckpoint(point, true, eventIndex);
    else renderInspector(eventIndex, []);
  }

  // ---- decision tree ------------------------------------------------------------

  function drawTree() {
    tree.replaceChildren();
    const data = model.tree;
    const columns = { root: 20, part: 128, search: 336, product: 548 };
    const row = 30;
    const maxProducts = 7;
    let y = 36;
    const links = [];
    const nodes = [];
    for (const part of data.parts) {
      const partTop = y;
      for (const search of part.searches.length ? part.searches : [{ query: "(no search)", products: [], eventIndex: null }]) {
        const searchTop = y;
        const shown = search.products.slice(0, maxProducts);
        for (const product of shown) {
          nodes.push({ kind: "product", x: columns.product, y, product });
          y += product.state === "picked" ? row + 16 : row;
        }
        if (search.products.length > maxProducts) {
          nodes.push({ kind: "more", x: columns.product, y, text: `+${search.products.length - maxProducts} more` });
          y += row;
        }
        if (!shown.length) {
          nodes.push({ kind: "more", x: columns.product, y, text: "no products kept" });
          y += row;
        }
        const searchY = (searchTop + y - row) / 2;
        nodes.push({ kind: "search", x: columns.search, y: searchY, search });
        for (const node of nodes.filter(item => item.kind !== "search" && item.kind !== "part" && item.y >= searchTop && item.y < y)) {
          links.push({ from: [columns.search + 186, searchY], to: [columns.product - 8, node.y], state: node.product?.state });
        }
        search.y = searchY;
        y += 10;
      }
      const partY = (partTop + y - row - 10) / 2;
      nodes.push({ kind: "part", x: columns.part, y: partY, part });
      for (const search of part.searches) links.push({ from: [columns.part + 186, partY], to: [columns.search - 8, search.y] });
      links.push({ from: [columns.root + 72, 0], to: [columns.part - 8, partY], root: true });
      y += 14;
    }
    const height = Math.max(160, y + 10);
    const rootY = Math.max(36, (36 + y - 40) / 2);
    // Drawn at its real size (no shrinking): wide trees scroll sideways.
    tree.setAttribute("viewBox", `0 0 870 ${height}`);
    tree.setAttribute("width", 870);
    tree.setAttribute("height", height);
    for (const link of links) {
      const [x1, y1] = link.root ? [link.from[0], rootY] : link.from;
      const [x2, y2] = link.to;
      const mid = (x1 + x2) / 2;
      tree.append(svg("path", { d: `M${x1},${y1} C${mid},${y1} ${mid},${y2} ${x2},${y2}`, class: "tree-link" + (link.state ? " " + link.state : "") }));
    }
    const rootGroup = svg("g", { class: "tree-node root" });
    rootGroup.append(svg("circle", { cx: columns.root + 6, cy: rootY, r: 5 }), svg("text", { x: columns.root + 18, y: rootY + 4 }, data.root));
    tree.append(rootGroup);
    for (const node of nodes) {
      const group = svg("g", { class: "tree-node " + node.kind + (node.product ? " " + node.product.state : "") });
      group.append(svg("circle", { cx: node.x, cy: node.y, r: 4.5 }));
      if (node.kind === "part") {
        group.append(svg("text", { x: node.x + 12, y: node.y + 4, class: "strong" }, trim(node.part.need, 24)));
        if (node.part.must.length) group.append(svg("text", { x: node.x + 12, y: node.y + 20, class: "sub" }, "must: " + trim(node.part.must.join(", "), 28)));
      } else if (node.kind === "search") {
        group.append(svg("text", { x: node.x + 12, y: node.y + 4 }, "⌕ " + trim(node.search.query, 22) + (node.search.pages > 1 ? ` · ${node.search.pages} pages` : "")));
        if (node.search.require.length) group.append(svg("text", { x: node.x + 12, y: node.y + 20, class: "sub" }, "require " + trim(node.search.require.join(", "), 28)));
        if (node.search.eventIndex !== null) {
          group.setAttribute("tabindex", 0);
          group.addEventListener("click", () => selectEvent(node.search.eventIndex));
        }
      } else if (node.kind === "product") {
        const product = node.product;
        group.append(svg("text", { x: node.x + 12, y: node.y + 4 }, (product.state === "picked" ? "★ " : "") + trim(product.title, 38) + (product.price ? "  ·  " + product.price : "")));
        if (product.why) group.append(svg("text", { x: node.x + 12, y: node.y + 19, class: "sub" + (product.state === "rejected" ? " reason" : "") }, trim(product.why, 50)));
      } else {
        group.append(svg("text", { x: node.x + 12, y: node.y + 4, class: "sub" }, node.text));
      }
      tree.append(group);
    }
  }

  function trim(text, size) {
    const value = String(text || "");
    return value.length > size ? value.slice(0, size - 1) + "…" : value;
  }

  // ---- checkpoints --------------------------------------------------------------

  function setCheckpoint(index, fromUser = false, eventIndex = null) {
    if (!points.length) return;
    const next = Math.max(0, Math.min(points.length - 1, index));
    const before = points[current];
    current = next;
    const point = points[current];
    for (const [node, group] of Object.entries(nodeShapes)) group.classList.toggle("active", node === point.node);
    // Inside a researcher's box, the step of its own loop it is on.
    for (const [node, shape] of Object.entries(subShapes)) shape.note.textContent = node === point.node && point.sub ? "now: " + point.sub.replace(/^__end__$/, "done") : shape.text;
    if (before && before.node !== point.node) moveDot(before.node, point.node);
    else moveDot(point.node, point.node);
    if (cursor) {
      const scale = Number(timeline.dataset.scale);
      const left = Number(timeline.dataset.left);
      const xPos = left + point.time * scale;
      cursor.setAttribute("x1", xPos);
      cursor.setAttribute("x2", xPos);
    }
    for (const { bar, rect } of barShapes) rect.classList.toggle("current", bar.indexes.includes(eventIndex ?? point.eventIndex));
    selected = eventIndex ?? point.eventIndex;
    renderInspector(selected, point.changes);
    onSelect({ index: current, total: points.length, fromUser });
  }

  return {
    render(nextTrace, nextTurn) {
      trace = nextTrace;
      turn = nextTurn;
      team = isTeam(trace);
      points = checkpoints(trace);
      model = { timeline: timelineBars(trace), tree: decisionTree(trace, turn) };
      drawFlow();
      drawTimeline();
      drawTree();
      current = Math.min(current, Math.max(0, points.length - 1));
      setCheckpoint(points.length - 1);
      return { checkpoints: points.length, estimated: model.timeline.estimated };
    },
    redrawTimeline() {
      if (!model) return;
      drawTimeline();
      setCheckpoint(current);
    },
    setCheckpoint,
    get current() { return current; },
    get count() { return points.length; },
  };
}
