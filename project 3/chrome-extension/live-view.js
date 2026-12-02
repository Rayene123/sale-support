// Draws the technical view: a live graph of one turn. Agents are glowing
// stars, products are dots a researcher pulls in or throws away, the
// optimizer gathers the finalists and lights its picks, and the critic's
// catches send a red stream back to the writer. The agent lanes at the bottom
// scrub through time; clicking any star, part or dot grows its decision tree
// out of it. Text is drawn on the canvas or set with textContent only.

import { caption, layoutTree, liveModel, treeFor } from "./live-data.js";

const COLOURS = { request: "#e2e8f0", planner: "#a78bfa", researcher: "#38bdf8", optimizer: "#fbbf24", writer: "#34d399", critic: "#fb7185", reply: "#f8fafc", out: "#fb7185", dim: "#6b7194" };
const NIGHT = "#070914";
const FONT = 'Inter, "Segoe UI", system-ui, sans-serif';

const colourOf = key => COLOURS[key.startsWith("r:") ? "researcher" : key] || COLOURS.request;
// A part on the map is named by its first words: "gaming laptop", not its whole need.
const shortNeed = need => String(need).split(/\s(?:under|with|for|avec|sous|pour|à moins|de moins|<|≤)\s/i)[0].slice(0, 26);
const shortTitle = title => String(title).split(" / ")[0].replace(/^(Pc Portable( Gamer)?|Cam[ée]ra de (surveillance|s[ée]curit[ée])) /i, "").slice(0, 42);

/** Where the stars stand, in world units: the team flows left to right, researchers stacked. */
function placeStars(agents) {
  const researchers = agents.filter(agent => agent.key.startsWith("r:"));
  const spread = researchers.length > 1 ? Math.min(380, 600 / (researchers.length - 1)) : 0;
  const fixed = { request: [-700, 0], planner: [-470, 0], optimizer: [170, 0], writer: [430, 0], critic: [640, -150], reply: [820, 60] };
  return Object.fromEntries(agents.map(agent => {
    const n = researchers.indexOf(agent);
    const [x, y] = n >= 0 ? [-180, (n - (researchers.length - 1) / 2) * spread] : fixed[agent.key];
    return [agent.key, { ...agent, x, y, r: agent.key === "reply" || agent.key === "request" ? 19 : 25, colour: colourOf(agent.key) }];
  }));
}

export function createLiveView(root) {
  const $ = selector => root.querySelector(selector);
  const canvas = $("canvas.graph-map");
  const ctx = canvas.getContext("2d");
  const lanes = $(".graph-lanes canvas");
  const lx = lanes.getContext("2d");
  const tip = $(".graph-tip");
  const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches;
  let model = null;
  let stars = {};
  let nodes = [];
  let flows = [];
  let turnKey = null;
  let t = 0;
  let playing = false;
  let following = false;
  let speed = 2;
  let last = performance.now();
  let width = 0;
  let height = 0;
  let dpr = 1;
  let view = { x: 0, y: 0, s: 1 };
  let tree = null;
  let drag = null;
  let scrubbing = false;
  let shownCaption = null;
  let seed = 7;
  const random = () => (seed = seed * 16807 % 2147483647) / 2147483647;
  const portrait = () => height > width * 1.1;
  const toScreen = (x, y) => (portrait() ? [view.x + y * view.s, view.y + x * view.s] : [view.x + x * view.s, view.y + y * view.s]);

  // ---- what plays: every dot and stream comes from a recorded event ----------------

  function build() {
    seed = 7;
    stars = placeStars(model.agents);
    nodes = [];
    const add = node => (nodes.push({ x: 0, y: 0, vx: 0, vy: 0, r: 3, alpha: 0, die: Infinity, on: false, ...node }), nodes.at(-1));
    for (const part of model.parts) {
      const star = stars["r:" + part.id];
      if (!star) continue;
      if (stars.planner) add({ kind: "part", part: part.id, label: shortNeed(part.label), colour: COLOURS.planner, r: 9, spawn: model.tPlan, from: "planner", moves: [{ at: model.tPlan, x: (stars.planner.x + star.x) / 2, y: star.y * 0.6 }] });
      const weighed = part.weighed.map(point => point.id);
      let taken = 0;
      const pages = part.counted ? part.pages : [{ t: part.tEnd, total: part.products.length, inRange: part.products.length }];
      for (const page of pages) {
        for (let i = 0; i < page.total; i += 1) {
          const angle = random() * Math.PI * 2;
          const spawn = page.t - 500 + i * 18;
          if (i >= page.inRange) {
            add({ kind: "drop", colour: COLOURS.out, r: 2.2, spawn, die: spawn + 1400, from: star.key, moves: [{ at: spawn, x: star.x + Math.cos(angle) * 230, y: star.y + Math.sin(angle) * 150 }] });
            continue;
          }
          const id = part.products[taken] ?? null;
          taken += 1;
          const ring = 2.39996 * taken;
          const radius = 46 + 9.5 * Math.sqrt(taken);
          const node = add({ kind: "product", id, part: part.id, colour: COLOURS.researcher, r: 3.4, spawn, from: star.key, moves: [{ at: spawn, x: star.x + Math.cos(ring) * radius * 1.3, y: star.y + Math.sin(ring) * radius }] });
          if (model.tOpt === null || !stars.optimizer) continue;
          const w = weighed.indexOf(id);
          if (w < 0) {
            node.die = model.tOpt + 300 + random() * 900;
            continue;
          }
          const side = star.y < 0 ? -1 : star.y > 0 ? 1 : (w % 2 ? 1 : -1);
          const golden = 2.4 + w * 2.39996;
          const spread = 22 + 9 * Math.sqrt(w + 1);
          node.moves.push({ at: model.tOpt + w * 40, x: stars.optimizer.x - 75 + Math.cos(golden) * spread, y: stars.optimizer.y + side * (62 + Math.abs(Math.sin(golden)) * spread * 0.8) });
          if (id === part.pick) {
            node.pick = model.tOpt + 600;
            node.moves.push({ at: model.tOpt + 900, x: stars.optimizer.x + 10, y: stars.optimizer.y + side * 105 });
          }
        }
      }
    }
    if (stars.writer) model.drafts.forEach((draft, n) => add({ kind: "draft", label: "Draft " + (n + 1), colour: COLOURS.writer, r: 10, spawn: draft.t, from: "writer", moves: [{ at: draft.t, x: stars.writer.x + 40 + n * 70, y: 120 + n * 50 }] }));

    // Streams of light along the links while data moves between two agents.
    flows = [];
    const flow = (from, to, start, end, back = false) => { if (stars[from] && stars[to] && end > start) flows.push({ from, to, start, end, back }); };
    const first = model.agents[1]?.key;
    if (stars.planner) flow("request", "planner", 0, model.tPlan);
    for (const part of model.parts) flow(stars.planner ? "planner" : "request", "r:" + part.id, part.tSearch - 600, part.tSearch + 900);
    if (!stars.planner && first) flow("request", first, 0, 900);
    const firstDraft = model.drafts[0]?.t ?? model.tReply;
    if (model.tOpt !== null) for (const part of model.parts) flow("r:" + part.id, "optimizer", model.tOpt - 600, model.tOpt + 300);
    flow(stars.optimizer ? "optimizer" : model.agents.at(-2).key, "writer", (model.tOpt ?? 0) + 600, firstDraft);
    model.checks.forEach((check, n) => {
      const handed = model.events.filter(event => event.agent === "writer" && event.name === "replied" && event.t <= check.t).at(-1);
      flow("writer", "critic", handed ? handed.t : check.t - 1500, check.t);
      const next = model.drafts.find(draft => draft.t > check.t);
      if (check.problems.length && next && n < model.checks.length - 1) flow("critic", "writer", check.t, next.t, true);
    });
    const lastAgent = stars.critic ? "critic" : stars.writer ? "writer" : model.agents.at(-2).key;
    flow(lastAgent, "reply", model.tReply, model.end);
  }

  // ---- physics: each dot springs toward where its latest move sends it -------------

  function targetOf(node) {
    let move = node.moves[0];
    for (const next of node.moves) if (next.at <= t) move = next;
    return move;
  }

  function step(dt) {
    for (const node of nodes) {
      if (t < node.spawn || t >= node.die + 700) {
        node.on = false;
        continue;
      }
      if (!node.on) {
        const origin = stars[node.from];
        node.x = origin.x + (random() - 0.5) * 6;
        node.y = origin.y + (random() - 0.5) * 6;
        node.vx = node.vy = 0;
        node.on = true;
      }
      const target = targetOf(node);
      const pull = node.kind === "drop" ? 0.035 : 0.05;
      node.vx = (node.vx + (target.x - node.x) * pull) * 0.82;
      node.vy = (node.vy + (target.y - node.y) * pull) * 0.82;
      node.x += node.vx * dt;
      node.y += node.vy * dt;
      node.alpha = t >= node.die ? Math.max(0, 1 - (t - node.die) / 700) : Math.min(1, (t - node.spawn) / 250 + 0.2);
    }
  }

  // ---- drawing ---------------------------------------------------------------------

  function glow(x, y, r, colour, a) {
    const g = ctx.createRadialGradient(x, y, 0, x, y, r);
    g.addColorStop(0, colour + Math.round(a * 255).toString(16).padStart(2, "0"));
    g.addColorStop(1, colour + "00");
    ctx.fillStyle = g;
    ctx.beginPath();
    ctx.arc(x, y, r, 0, 7);
    ctx.fill();
  }

  function label(text, x, y, size, colour, align = "center", weight = 500) {
    ctx.font = `${weight} ${size}px ${FONT}`;
    ctx.textAlign = align;
    ctx.lineWidth = 4;
    ctx.strokeStyle = NIGHT;
    ctx.strokeText(text, x, y);
    ctx.fillStyle = colour;
    ctx.fillText(text, x, y);
  }

  const busy = (key, at) => (model.work[key] || []).some(([a, b]) => at >= a && at <= b);

  function curve(x1, y1, x2, y2, bend = 0) {
    ctx.beginPath();
    ctx.moveTo(x1, y1);
    ctx.bezierCurveTo((x1 + x2) / 2, y1 + bend, (x1 + x2) / 2, y2 + bend, x2, y2);
  }

  function drawMap(now) {
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.fillStyle = NIGHT;
    ctx.fillRect(0, 0, width, height);
    ctx.fillStyle = "#ffffff10";
    for (let i = 0; i < 90; i += 1) ctx.fillRect(i * 733 % width, i * 389 % height, 1.2, 1.2);
    const s = view.s;
    const keys = model.agents.map(agent => agent.key);
    // Quiet links between neighbours in the flow.
    ctx.strokeStyle = "#ffffff12";
    ctx.lineWidth = 1.2;
    for (const f of flows) {
      const [x1, y1] = toScreen(stars[f.from].x, stars[f.from].y);
      const [x2, y2] = toScreen(stars[f.to].x, stars[f.to].y);
      if (!f.back) { curve(x1, y1, x2, y2); ctx.stroke(); }
    }
    for (const f of flows) {
      if (t < f.start || t > f.end) continue;
      const [x1, y1] = toScreen(stars[f.from].x, stars[f.from].y);
      const [x2, y2] = toScreen(stars[f.to].x, stars[f.to].y);
      const colour = f.back ? COLOURS.critic : stars[f.to].colour;
      const bend = f.back ? 120 * s : 0;
      ctx.strokeStyle = colour + "55";
      ctx.lineWidth = 2;
      ctx.setLineDash(f.back ? [6, 6] : []);
      curve(x1, y1, x2, y2, bend);
      ctx.stroke();
      ctx.setLineDash([]);
      if (reduced) continue;
      for (let i = 0; i < 6; i += 1) {
        const u = (now / 900 + i / 6) % 1;
        const v = 1 - u;
        const mx = (x1 + x2) / 2;
        glow(v ** 3 * x1 + 3 * v * v * u * mx + 3 * v * u * u * mx + u ** 3 * x2, v ** 3 * y1 + 3 * v * v * u * (y1 + bend) + 3 * v * u * u * (y2 + bend) + u ** 3 * y2, 7, colour, 0.9);
      }
    }
    let inPlay = 0;
    for (const node of nodes) {
      if (!node.on || node.alpha <= 0) continue;
      const [x, y] = toScreen(node.x, node.y);
      let colour = node.colour;
      let r = node.r * Math.max(0.7, s);
      if (node.kind === "product") {
        if (t < node.die) inPlay += 1;
        if (node.pick && t >= node.pick) {
          colour = COLOURS.optimizer;
          r = 7 * Math.max(0.8, s);
        } else if (model.tOpt !== null && t >= model.tOpt && t < node.die) colour = "#93c5fd";
        if (t >= node.die) colour = COLOURS.out;
      }
      ctx.globalAlpha = node.alpha;
      glow(x, y, r * 3.2, colour, node.kind === "drop" ? 0.35 : 0.5);
      ctx.fillStyle = colour;
      ctx.beginPath();
      ctx.arc(x, y, r, 0, 7);
      ctx.fill();
      if (node.pick && t >= node.pick && node.id) {
        const product = model.byId[node.id];
        const text = portrait() ? "★ " + (product?.price || "") : "★ " + shortTitle(product?.title || "") + (product?.price ? " · " + product.price : "");
        label(text, x, y + (node.moves.at(-1).y < 0 ? -16 : 26), 13, "#fde68a", "center", 600);
      }
      if (node.kind === "part") label(node.label, x, y + (node.moves[0].y > 0 ? 26 : -16), portrait() ? 12 : 14, "#ffffff", "center", 700);
      if (node.kind === "draft") label(node.label, x + 16, y + 4, 13, COLOURS.writer, "left", 600);
      node.sx = x;
      node.sy = y;
    }
    ctx.globalAlpha = 1;
    for (const key of keys) {
      const star = stars[key];
      const [x, y] = toScreen(star.x, star.y);
      const on = busy(key, t) || (key === "reply" && t >= model.tReply);
      const r = star.r * Math.max(0.7, s) * (on && !reduced ? 1 + Math.sin(now / 180) * 0.12 : 1);
      glow(x, y, r * (on ? 4 : 2.4), star.colour, on ? 0.55 : 0.18);
      ctx.fillStyle = on ? star.colour : "#11152b";
      ctx.strokeStyle = star.colour;
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.arc(x, y, r, 0, 7);
      ctx.fill();
      ctx.stroke();
      label(star.name, x, y + r + 20, 14, on ? "#ffffff" : "#aab0c8", "center", 600);
      star.sx = x;
      star.sy = y;
      star.sr = r;
    }
    // The critic's catches ring out; an answer check flashes on the writer.
    for (const check of model.checks) {
      const age = t - check.t;
      if (age < 0 || age > 3500 || !stars.critic || !check.problems.length) continue;
      const [x, y] = toScreen(stars.critic.x, stars.critic.y);
      ctx.strokeStyle = COLOURS.critic;
      ctx.globalAlpha = Math.max(0, 1 - age / 1500);
      ctx.lineWidth = 3;
      ctx.beginPath();
      ctx.arc(x, y, 20 + age / 6 * s, 0, 7);
      ctx.stroke();
      ctx.globalAlpha = 1;
      const where = check.problems[0].match(/^part \d+/i)?.[0];
      ctx.save();
      ctx.translate(x, y - 58 * s);
      ctx.rotate(-0.08);
      label("CAUGHT" + (where ? " · " + where.replace("part", "Part") : ""), 0, 0, 18 * Math.max(0.8, s), COLOURS.critic, "center", 800);
      ctx.restore();
    }
    for (const check of model.answerChecks) {
      const age = t - check.t;
      if (age < 0 || age > 1500 || !stars.writer) continue;
      const [x, y] = toScreen(stars.writer.x, stars.writer.y);
      ctx.strokeStyle = COLOURS.critic;
      ctx.globalAlpha = 1 - age / 1500;
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.arc(x, y, 24 + age / 8, 0, 7);
      ctx.stroke();
      ctx.globalAlpha = 1;
    }
    if (stars.optimizer && model.total != null && t >= model.tOpt + 900) {
      const [x, y] = toScreen(stars.optimizer.x, stars.optimizer.y);
      label(Math.round(model.total / 1000).toLocaleString("fr-FR").replace(/ | /g, " ") + " DT", x, y - 40 * Math.max(0.8, s), 16, COLOURS.optimizer, "center", 700);
    }
    const seen = model.parts.reduce((sum, part) => sum + part.pages.filter(page => page.t <= t).reduce((a, page) => a + page.total, 0), 0);
    $(".graph-seen").textContent = String(seen);
    $(".graph-kept").textContent = String(inPlay);
  }

  // ---- decision trees ------------------------------------------------------------------

  const ease = u => 1 - (1 - Math.min(1, Math.max(0, u))) ** 3;
  const treeColour = node => ({ pick: COLOURS.optimizer, drop: COLOURS.out, dim: COLOURS.dim, kept: COLOURS.researcher })[node.kind] || COLOURS[node.kind] || "#e6e8f2";

  function layout() {
    tree.flat = layoutTree(tree.root, { top: portrait() ? 170 : 200, bottom: height - 200, left: Math.max(40, width * 0.04), width });
  }

  function openTree(key, focus, from, title) {
    const root = treeFor(model, key, focus);
    if (!root) return;
    tree = { root, from, opened: performance.now() };
    layout();
    $(".graph-hint").textContent = `Decision tree · ${title} · click a product in it to follow its path, Esc or empty space to close`;
  }

  function closeTree() {
    tree = null;
    $(".graph-hint").textContent = "Click any star or dot to open its decision tree";
  }

  function fitText(text, room) {
    if (ctx.measureText(text).width <= room) return text;
    let cut = text;
    while (cut.length > 4 && ctx.measureText(cut + "…").width > room) cut = cut.slice(0, -1);
    return cut.trimEnd() + "…";
  }

  function drawTree(now) {
    if (!tree) return;
    const age = now - tree.opened;
    ctx.fillStyle = `rgba(7,9,20,${0.92 * ease(age / 300)})`;
    ctx.fillRect(0, 0, width, height);
    const root = tree.root;
    const [fx, fy] = tree.from;
    const grow = ease(age / 400);
    ctx.strokeStyle = treeColour(root) + "66";
    ctx.lineWidth = 2;
    curve(fx, fy, fx + (root.x - fx) * grow, fy + (root.y - fy) * grow);
    ctx.stroke();
    glow(fx, fy, 40, treeColour(root), 0.6);
    for (const node of tree.flat) {
      const appear = reduced ? 1 : ease((age - 150 - node.depth * 140) / 380);
      if (appear <= 0) continue;
      const happened = node.t == null || node.t <= t;
      const colour = treeColour(node);
      const parent = node.parent;
      const x = parent ? parent.x + (node.x - parent.x) * appear : node.x;
      const y = parent ? parent.y + (node.y - parent.y) * appear : node.y;
      ctx.globalAlpha = happened ? 1 : 0.3;
      if (parent) {
        ctx.strokeStyle = colour + (node.kind === "dim" ? "55" : "88");
        ctx.lineWidth = node.kind === "pick" ? 2.4 : 1.4;
        ctx.setLineDash(node.kind === "drop" || node.kind === "dim" ? [4, 5] : []);
        curve(parent.x, parent.y, x, y);
        ctx.stroke();
        ctx.setLineDash([]);
        if (node.kind === "pick" && appear >= 1 && happened && !reduced) {
          // Gold light runs along the winning path, root to pick.
          for (let a = node; a.parent; a = a.parent) {
            const b = a.parent;
            const u = (now / 700 + a.depth * 0.37) % 1;
            const v = 1 - u;
            const mx = (b.x + a.x) / 2;
            glow(v ** 3 * b.x + 3 * v * v * u * mx + 3 * v * u * u * mx + u ** 3 * a.x, v ** 3 * b.y + 3 * v * v * u * b.y + 3 * v * u * u * a.y + u ** 3 * a.y, 7, COLOURS.optimizer, 0.9);
          }
        }
      }
      ctx.globalAlpha = appear * (happened ? 1 : 0.3);
      const r = node.depth === 0 ? 9 : node.kind === "pick" ? 7 : 4.5;
      glow(x, y, r * 3.5, colour, node.kind === "dim" ? 0.15 : 0.45);
      ctx.fillStyle = colour;
      ctx.beginPath();
      ctx.arc(x, y, r, 0, 7);
      ctx.fill();
      const strong = node.depth === 0 || node.kind === "pick";
      const text = node.id ? (node.kind === "pick" ? "★ " : "") + shortTitle(model.byId[node.id]?.title || node.label) + (model.byId[node.id]?.price ? " · " + model.byId[node.id].price : "") : node.label;
      const hasKids = (node.children || []).length > 0;
      // Labels stop before the next column, or before the screen's edge.
      const room = (hasKids ? node.children[0].x - node.x : width - node.x) - 30;
      ctx.font = `${strong ? 700 : 500} ${strong ? 15 : 13}px ${FONT}`;
      label(fitText(text, room), x + 14, y + (node.sub && !node.hideSub && hasKids ? -2 : 4), strong ? 15 : 13, node.kind === "pick" ? "#fde68a" : node.kind === "dim" ? "#8a90a8" : node.kind === "drop" ? "#fda4af" : "#f1f3fa", "left", strong ? 700 : 500);
      ctx.font = `400 12px ${FONT}`;
      if (node.sub && !node.hideSub) label(fitText(node.sub.split(";")[0], room), x + 14, y + (hasKids ? 14 : 19), 12, "#8a90a8", "left", 400);
      if (!happened) label("later", x - 10, y + 4, 11, COLOURS.dim, "right");
      node.sx = x;
      node.sy = y;
    }
    ctx.globalAlpha = 1;
  }

  // ---- the lanes: one per agent, and the playhead ----------------------------------------

  function drawLanes() {
    const w = lanes.width / dpr;
    const h = lanes.height / dpr;
    const left = 96;
    const span = w - left - 6;
    const keys = model.agents.map(agent => agent.key).filter(key => model.work[key]);
    const row = h / Math.max(1, keys.length);
    lx.setTransform(dpr, 0, 0, dpr, 0, 0);
    lx.clearRect(0, 0, w, h);
    keys.forEach((key, n) => {
      const y = n * row;
      lx.fillStyle = "#8a90a8";
      lx.font = `500 12px ${FONT}`;
      lx.textAlign = "left";
      lx.fillText(stars[key].name, 0, y + row / 2 + 4);
      lx.fillStyle = "#ffffff0d";
      lx.fillRect(left, y + row / 2 - 1, span, 2);
      for (const [a, b] of model.work[key]) {
        lx.fillStyle = stars[key].colour + (a <= t ? "ff" : "40");
        lx.fillRect(left + Math.max(0, a) / model.end * span, y + 2, Math.max(3, (b - a) / model.end * span), Math.max(4, row - 4));
      }
    });
    lx.fillStyle = "#ffffff";
    lx.fillRect(left + t / model.end * span - 1, 0, 2, h);
    $(".graph-time").textContent = `${(t / 1000).toFixed(1)} / ${(model.end / 1000).toFixed(1)} s`;
  }

  function seek(clientX) {
    const box = lanes.getBoundingClientRect();
    t = Math.max(0, Math.min(model.end, (clientX - box.left - 96) / (box.width - 102) * model.end));
    following = false;
  }

  function updateCaption() {
    let found = null;
    for (const event of model.events) if (event.t <= t && caption(model, event)) found = event;
    if (found === shownCaption) return;
    shownCaption = found;
    const line = $(".graph-now");
    line.replaceChildren();
    if (!found) {
      line.textContent = "Press play to replay the turn";
      return;
    }
    const [head, sub] = caption(model, found);
    const small = document.createElement("small");
    small.textContent = sub;
    line.append(head, small);
    const key = found.agent === "researcher" ? "r:" + (found.objective || "whole") : found.agent;
    line.style.color = stars[key]?.colour || COLOURS.request;
  }

  // ---- input ----------------------------------------------------------------------------------

  function hitMap(mx, my) {
    for (const star of Object.values(stars)) if (Math.hypot(star.sx - mx, star.sy - my) < star.sr + 10) return { key: star.key, at: [star.sx, star.sy], title: star.name };
    for (const node of nodes) {
      if (!node.on || node.alpha < 0.3 || Math.hypot(node.sx - mx, node.sy - my) > 10) continue;
      if (node.kind === "part") return { key: "part:" + node.part, at: [node.sx, node.sy], title: node.label };
      if (node.kind === "product" && node.id) return { key: "product", focus: { id: node.id, part: node.part }, at: [node.sx, node.sy], title: shortTitle(model.byId[node.id]?.title || "product") };
    }
    return null;
  }

  function click(mx, my) {
    if (tree) {
      const hit = tree.flat.find(node => node.id && Math.hypot(node.sx - mx, node.sy - my) < 10);
      if (!hit) return closeTree();
      const part = model.parts.find(item => item.products.includes(hit.id) || item.weighed.some(point => point.id === hit.id));
      if (part) openTree("product", { id: hit.id, part: part.id }, [hit.sx, hit.sy], shortTitle(model.byId[hit.id]?.title || "product"));
      return;
    }
    const hit = hitMap(mx, my);
    if (hit) openTree(hit.key, hit.focus, hit.at, hit.title);
  }

  function showTip(mx, my, title, line) {
    tip.replaceChildren();
    const b = document.createElement("b");
    b.textContent = title;
    const span = document.createElement("span");
    span.textContent = line;
    tip.append(b, span);
    tip.style.left = Math.min(mx + 14, width - 330) + "px";
    tip.style.top = my + 14 + "px";
    tip.hidden = false;
  }

  function hover(mx, my) {
    if (tree) {
      const hit = tree.flat.find(node => node.id && Math.hypot(node.sx - mx, node.sy - my) < 10);
      canvas.style.cursor = hit ? "pointer" : "default";
      if (!hit) return void (tip.hidden = true);
      const product = model.byId[hit.id];
      return showTip(mx, my, product?.title || "product " + hit.id, (product?.price || "") + " · click to follow its path");
    }
    canvas.style.cursor = hitMap(mx, my) ? "pointer" : "";
    let best = null;
    let distance = 12;
    for (const node of nodes) {
      if (!node.on || node.alpha < 0.3 || node.kind !== "product" || !node.id) continue;
      const d = Math.hypot(node.sx - mx, node.sy - my);
      if (d < distance) {
        distance = d;
        best = node;
      }
    }
    if (!best) return void (tip.hidden = true);
    const state = best.pick && t >= best.pick ? "picked by the Optimizer" : t >= best.die ? "dropped: lacks a must-have" : model.tOpt !== null && t >= model.tOpt ? "weighed by the Optimizer" : "in budget, kept by the researcher";
    const product = model.byId[best.id];
    showTip(mx, my, product?.title || "product", (product?.price ? product.price + " · " : "") + state + " · click for its path");
  }

  const local = event => {
    const box = canvas.getBoundingClientRect();
    return [event.clientX - box.left, event.clientY - box.top];
  };
  canvas.addEventListener("pointerdown", event => {
    drag = { x: event.clientX, y: event.clientY, vx: view.x, vy: view.y };
    canvas.classList.add("drag");
    canvas.setPointerCapture(event.pointerId);
  });
  canvas.addEventListener("pointermove", event => {
    if (drag && !tree) {
      view.x = drag.vx + event.clientX - drag.x;
      view.y = drag.vy + event.clientY - drag.y;
      return;
    }
    if (model) hover(...local(event));
  });
  canvas.addEventListener("pointerup", event => {
    const moved = drag && Math.hypot(event.clientX - drag.x, event.clientY - drag.y) > 5;
    drag = null;
    canvas.classList.remove("drag");
    if (!moved && model) click(...local(event));
  });
  canvas.addEventListener("wheel", event => {
    event.preventDefault();
    if (tree) return;
    const [mx, my] = local(event);
    const f = Math.exp(-event.deltaY * 0.0015);
    view.x = mx - (mx - view.x) * f;
    view.y = my - (my - view.y) * f;
    view.s *= f;
  }, { passive: false });
  const lanesBox = $(".graph-lanes");
  lanesBox.addEventListener("pointerdown", event => {
    if (!model) return;
    scrubbing = true;
    lanesBox.setPointerCapture(event.pointerId);
    seek(event.clientX);
  });
  lanesBox.addEventListener("pointermove", event => scrubbing && seek(event.clientX));
  lanesBox.addEventListener("pointerup", () => (scrubbing = false));

  function setPlaying(on) {
    playing = on;
    const button = $(".graph-bar .play");
    button.textContent = on ? "❚❚" : "▶";
    button.setAttribute("aria-label", on ? "Pause" : "Play");
  }
  $(".graph-bar .play").addEventListener("click", () => {
    if (!model) return;
    if (t >= model.end) t = 0;
    following = false;
    setPlaying(!playing);
  });
  for (const button of root.querySelectorAll("[data-speed]")) {
    button.addEventListener("click", () => {
      speed = Number(button.dataset.speed);
      for (const other of root.querySelectorAll("[data-speed]")) other.setAttribute("aria-pressed", String(other === button));
    });
  }
  $(".graph-fit").addEventListener("click", () => fit());
  addEventListener("keydown", event => {
    if (root.hidden || !model) return;
    if (event.key === "Escape") closeTree();
    if (event.code === "Space" && event.target === document.body) {
      event.preventDefault();
      $(".graph-bar .play").click();
    }
  });

  function fit() {
    if (portrait()) {
      view.s = Math.min((width - 40) / 560, (height - 320) / 1660, 1.2);
      view.x = width / 2;
      view.y = (130 + height - 190) / 2 - 60 * view.s;
      return;
    }
    view.s = Math.min(width / 1780, (height - 260) / 640, 1.4);
    view.x = width / 2 - 40 * view.s;
    view.y = (height - 130) / 2 + 40;
  }

  function size() {
    const box = canvas.getBoundingClientRect();
    if (!box.width) return false;
    dpr = devicePixelRatio || 1;
    const changed = Math.round(box.width) !== width || Math.round(box.height) !== height;
    width = Math.round(box.width);
    height = Math.round(box.height);
    canvas.width = width * dpr;
    canvas.height = height * dpr;
    const lanesRect = lanes.getBoundingClientRect();
    lanes.width = lanesRect.width * dpr;
    lanes.height = lanesRect.height * dpr;
    if (changed) {
      fit();
      if (tree) layout();
    }
    return true;
  }
  new ResizeObserver(() => size()).observe(canvas);

  function frame(now) {
    const dt = Math.min(64, now - last);
    last = now;
    if (model && !root.hidden && (width || size())) {
      if (playing && !scrubbing) {
        t += dt * speed;
        if (t >= model.end) {
          t = model.end;
          if (!following) setPlaying(false);
        }
      }
      step(Math.min(2, dt / 16));
      drawMap(now);
      drawTree(now);
      drawLanes();
      updateCaption();
    }
    requestAnimationFrame(frame);
  }
  requestAnimationFrame(frame);

  return {
    /** Shows a turn; a running turn is followed live, a new turn replays from the start. */
    render(trace, turn, { running = false, key = null } = {}) {
      const same = key !== null && key === turnKey;
      const atEnd = model && t >= model.end - 50;
      const before = same ? nodes : [];
      model = liveModel(trace, turn);
      $(".graph-msg").textContent = model.message ? "“" + model.message + "”" : "";
      build();
      // A running turn is read again every few seconds: dots already in the sky stay where they are.
      nodes.forEach((node, n) => {
        const old = before[n];
        if (old && old.kind === node.kind && old.spawn === node.spawn) Object.assign(node, { x: old.x, y: old.y, vx: old.vx, vy: old.vy, on: old.on, alpha: old.alpha });
      });
      if (!same) {
        turnKey = key;
        closeTree();
        t = running || reduced ? model.end : 0;
        following = running;
        shownCaption = null;
        setPlaying(!reduced);
      } else if (running && (following || atEnd)) {
        t = model.end;
        following = true;
      }
      if (tree) layout();
      size();
      return { estimated: model.estimated };
    },
  };
}
