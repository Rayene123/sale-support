// The control room: a pixel shop where the agent's real turn plays out.
// Every beat comes from the turn's recorded events (story.js); while a turn
// runs, new events are read every 1.5 s and played as they arrive.

import { createDashboard } from "./dash-view.js";
import { drawSprite } from "./pixel-art.js";
import { partsAt, storyFromTrace } from "./story.js";

const $ = id => document.getElementById(id);
const canvas = $("map");
const ctx = canvas.getContext("2d");
const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches;
const BEAT_MS = 1100;

// Where things stand on the map (canvas pixels) and where the robot stops.
const STATIONS = {
  desk: { sprite: "desk", x: 70, y: 330, scale: 7, stand: [200, 330] },
  shelves: { sprite: "shelf", x: 330, y: 70, scale: 8, stand: [400, 200] },
  basket: { sprite: "basket", x: 640, y: 380, scale: 6, stand: [540, 360] },
  register: { sprite: "register", x: 790, y: 190, scale: 7, stand: [700, 250] },
};

let story = { beats: [], parts: [], funnel: {}, time: {} };
let turnId = new URLSearchParams(location.search).get("turn");
let played = 0; // beats already shown
let beatStart = 0;
let speed = 1;
let robot = { x: 200, y: 330 };
let from = { x: 200, y: 330 };
let polling = null;
let traceData = null;
let turnData = null;
let playing = null;
let playSpeed = 1;
const dashboard = createDashboard($("technical-view"), {
  onSelect({ index, total }) {
    $("dash-scrub").max = String(Math.max(0, total - 1));
    $("dash-scrub").value = String(index);
    $("dash-pos").textContent = `${index + 1} / ${total}`;
  },
});

async function send(type, data = {}) {
  const result = await chrome.runtime.sendMessage({ type, ...data });
  if (!result?.ok) throw new Error(result?.error || "The extension service did not answer.");
  return result.value;
}

// ---- loading ----------------------------------------------------------------

async function fillPicker() {
  const { recentRuns = [], activeTurn } = await chrome.storage.local.get(["recentRuns", "activeTurn"]);
  const runs = recentRuns.filter(run => run.kind === "turn");
  turnId = turnId || activeTurn || runs[0]?.id || null;
  const picker = $("turn-picker");
  picker.replaceChildren();
  for (const run of runs) {
    const option = document.createElement("option");
    option.value = run.id;
    option.textContent = run.label;
    picker.append(option);
  }
  if (turnId && !runs.some(run => run.id === turnId)) {
    const option = document.createElement("option");
    option.value = turnId;
    option.textContent = "This turn";
    picker.prepend(option);
  }
  picker.value = turnId || "";
}

async function load(reset = true) {
  if (!turnId) {
    $("caption").textContent = "No turn yet: send a message in the side panel, then come back.";
    return;
  }
  try {
    const [trace, turn] = await Promise.all([
      send("trace", { id: turnId, kind: "turn" }),
      send("turn", { turnId }).catch(() => null),
    ]);
    traceData = trace;
    turnData = turn;
    story = storyFromTrace(trace, turn);
    $("error").hidden = true;
    if (reset) {
      played = 0;
      beatStart = performance.now();
      speed = 1;
    }
    const running = Boolean(turn?.pending);
    $("live-badge").hidden = !running;
    clearInterval(polling);
    polling = running ? setInterval(() => void load(false), 1500) : null;
    renderPanels();
    renderTechnical();
  } catch (error) {
    $("error").textContent = error.message;
    $("error").hidden = false;
  }
}

// ---- panels under the map -------------------------------------------------

function renderPanels() {
  const { funnel, time } = story;
  const funnelLine = $("funnel");
  funnelLine.replaceChildren();
  const parts = [["searched", funnel.searched], ["matched", funnel.matched], ["read", funnel.read], ["picked", funnel.picked]];
  parts.forEach(([label, value], index) => {
    if (index) funnelLine.append(" → ");
    const strong = document.createElement("b");
    strong.textContent = String(value ?? 0);
    funnelLine.append(strong, " " + label);
  });
  const total = time.totalMs || time.modelMs + (time.pageMs || 0) || 1;
  $("time-model").style.width = (100 * time.modelMs / total).toFixed(1) + "%";
  $("time-page").style.width = (100 * (time.pageMs || 0) / total).toFixed(1) + "%";
  $("time-legend").textContent = time.totalMs
    ? `Model ${(time.modelMs / 1000).toFixed(1)} s · pages and tools ${((time.pageMs || 0) / 1000).toFixed(1)} s · total ${(time.totalMs / 1000).toFixed(0)} s`
    : `Model ${(time.modelMs / 1000).toFixed(1)} s so far`;
  renderLog();
}

function renderLog() {
  const log = $("log");
  log.replaceChildren();
  story.beats.forEach((beat, index) => {
    const item = document.createElement("li");
    item.textContent = beat.label;
    if (index === played - 1) item.className = "now";
    if (index < played) log.append(item);
  });
}

// ---- the map ----------------------------------------------------------------

function text(value, x, y, { size = 14, colour = "#f4f4f4", max = 0 } = {}) {
  ctx.font = `${size}px "Cascadia Mono", Consolas, monospace`;
  ctx.fillStyle = colour;
  let line = String(value);
  if (max && line.length > max) line = line.slice(0, max - 1) + "…";
  ctx.fillText(line, x, y);
}

function wrap(value, width) {
  const lines = [];
  let line = "";
  for (const word of String(value).replace(/\*\*/g, "").split(/\s+/)) {
    if ((line + " " + word).trim().length > width) {
      if (line) lines.push(line);
      line = word;
    } else {
      line = (line + " " + word).trim();
    }
  }
  if (line) lines.push(line);
  return lines;
}

function bubble(x, y, label, colour = "#f4f4f4") {
  const lines = wrap(label, 30).slice(0, 3);
  const width = Math.max(...lines.map(line => line.length)) * 8.6 + 20;
  const height = lines.length * 18 + 14;
  ctx.fillStyle = colour;
  ctx.fillRect(x, y - height, width, height);
  ctx.fillStyle = "#1b1b2f";
  ctx.fillRect(x + 2, y - height + 2, width - 4, height - 4);
  ctx.fillStyle = colour;
  ctx.fillRect(x + 14, y, 8, 8);
  lines.forEach((line, index) => text(line, x + 10, y - height + 22 + index * 18, { colour }));
}

function drawRoom(now) {
  ctx.imageSmoothingEnabled = false;
  // Wall and floor.
  ctx.fillStyle = "#29366f";
  ctx.fillRect(0, 0, 960, 250);
  ctx.fillStyle = "#333c57";
  for (let y = 250; y < 540; y += 30) for (let x = (y / 30) % 2 ? 0 : 30; x < 960; x += 60) ctx.fillRect(x, y, 30, 30);
  ctx.fillStyle = "#262b44";
  for (let y = 250; y < 540; y += 30) for (let x = (y / 30) % 2 ? 30 : 0; x < 960; x += 60) ctx.fillRect(x, y, 30, 30);
  ctx.fillStyle = "#1a1c2c";
  ctx.fillRect(0, 246, 960, 6);

  // The shopping list on the wall: one line per planned part.
  ctx.fillStyle = "#f4f4f4";
  ctx.fillRect(24, 24, 250, 190);
  ctx.fillStyle = "#e3e3ea";
  ctx.fillRect(30, 30, 238, 178);
  text("SHOPPING LIST", 44, 56, { colour: "#1b1b2f", size: 15 });
  const parts = partsAt(story, played);
  if (!parts.length) text("(no plan)", 44, 88, { colour: "#5b6478" });
  parts.slice(0, 5).forEach((part, index) => {
    const y = 88 + index * 26;
    ctx.fillStyle = "#1b1b2f";
    ctx.fillRect(44, y - 12, 14, 14);
    ctx.fillStyle = part.done ? "#22c55e" : part.missing ? "#ef4444" : "#e3e3ea";
    ctx.fillRect(47, y - 9, 8, 8);
    text(part.need, 66, y, { colour: "#1b1b2f", max: 22 });
  });

  for (const station of Object.values(STATIONS)) drawSprite(ctx, station.sprite, station.x, station.y, station.scale);
  text("THINK", 110, 440, { colour: "#94b0c2" });
  text("ACT", 390, 190, { colour: "#94b0c2" });
  text("COLLECT", 645, 460, { colour: "#94b0c2" });
  text("FINISH", 805, 280, { colour: "#94b0c2" });

  // Every search or page read so far: a labelled box under the shelves.
  const acts = story.beats.slice(0, played).filter(beat => beat.station === "shelves").slice(-4);
  acts.forEach((beat, index) => {
    const x = 300 + index * 150;
    drawSprite(ctx, "box", x, 214, 5);
    text(beat.label.replace(/^\w+: /, ""), x + 34, 236, { size: 12, colour: "#ffcd75", max: 14 });
  });

  // The basket: products that passed drop in; near misses bounce out with what they lack.
  const current = story.beats[played - 1];
  const kept = story.beats.slice(0, played).filter(beat => beat.kind === "collect").reduce((sum, beat) => sum + beat.items.length, 0);
  if (kept) text("×" + kept, 742, 412, { size: 16, colour: "#ffcd75" });
  if (current?.station === "basket") {
    const t = Math.min(1, (now - beatStart) * speed / BEAT_MS);
    (current.items || []).slice(0, 4).forEach((item, index) => drawSprite(ctx, "box", 660 + index * 18, 300 + t * 70 - index * 6, 4));
    (current.bounced || []).slice(0, 2).forEach((item, index) => {
      const x = 700 + t * 140;
      const y = 330 - Math.sin(t * Math.PI) * 90 + index * 40;
      drawSprite(ctx, "box", x, y, 4);
      text("✗ " + item.misses.join(", "), x - 40, y + 40, { size: 12, colour: "#ef7d57", max: 22 });
    });
  }

  // The receipt: the reply prints out of the register.
  const receipt = story.beats.slice(0, played).find(beat => beat.kind === "receipt");
  if (receipt) {
    const t = current === receipt ? Math.min(1, (now - beatStart) * speed / BEAT_MS) : 1;
    const lines = wrap(receipt.receipt || receipt.label, 19).slice(0, 9);
    const height = Math.round((lines.length * 17 + 20) * t);
    ctx.fillStyle = "#f4f4f4";
    ctx.fillRect(812, 262, 140, height);
    ctx.save();
    ctx.beginPath();
    ctx.rect(812, 262, 140, height);
    ctx.clip();
    lines.forEach((line, index) => text(line, 818, 280 + index * 17, { size: 11, colour: "#1b1b2f" }));
    ctx.restore();
  }
}

function drawRobot(now) {
  const beat = story.beats[played - 1];
  const target = beat ? STATIONS[beat.station].stand : STATIONS.desk.stand;
  const t = reduced ? 1 : Math.min(1, (now - beatStart) * speed / (BEAT_MS * 0.6));
  robot = { x: from.x + (target[0] - from.x) * t, y: from.y + (target[1] - from.y) * t };
  const walking = t < 1;
  const frame = walking && Math.floor(now / 160) % 2 ? "robotStep" : "robot";
  drawSprite(ctx, frame, Math.round(robot.x - 35), Math.round(robot.y - 80), 5, target[0] < from.x);
  if (!beat || walking) return;
  if (beat.kind === "scratch") {
    text("?", robot.x + 30, robot.y - 88, { size: 34, colour: "#ef4444" });
    bubble(robot.x - 20, robot.y - 96, beat.label, "#ef7d57");
  } else if (beat.station === "desk" || beat.station === "shelves") {
    bubble(robot.x - 20, robot.y - 92, beat.label);
  }
}

function frame(now) {
  // Move on to the next recorded beat when this one has played.
  if (played < story.beats.length && (played === 0 || (now - beatStart) * speed >= BEAT_MS)) {
    from = { ...robot };
    played += 1;
    beatStart = now;
    const beat = story.beats[played - 1];
    $("caption").textContent = beat.label;
    renderLog();
  } else if (!story.beats.length) {
    $("caption").textContent = turnId ? "Waiting for the agent's first step…" : $("caption").textContent;
  }
  drawRoom(now);
  drawRobot(now);
  requestAnimationFrame(frame);
}

// ---- technical view ----------------------------------------------------------

function renderTechnical() {
  if (!traceData || $("technical-view").hidden) return;
  const result = dashboard.render(traceData, turnData);
  $("dash-note").textContent = result.estimated ? "Times estimated: this turn was recorded before 0.10.1" : "";
}

function stopPlaying() {
  clearInterval(playing);
  playing = null;
  $("dash-play").classList.remove("on");
  $("dash-play").setAttribute("aria-label", "Play the checkpoints");
}

$("dash-play").addEventListener("click", () => {
  if (playing) return stopPlaying();
  if (dashboard.current >= dashboard.count - 1) dashboard.setCheckpoint(0);
  $("dash-play").classList.add("on");
  $("dash-play").setAttribute("aria-label", "Pause");
  playing = setInterval(() => {
    if (dashboard.current >= dashboard.count - 1) return stopPlaying();
    dashboard.setCheckpoint(dashboard.current + 1);
  }, 700 / playSpeed);
});
$("dash-speed").addEventListener("click", () => {
  playSpeed = playSpeed === 1 ? 4 : 1;
  $("dash-speed").textContent = playSpeed + "×";
  if (playing) {
    stopPlaying();
    $("dash-play").click();
  }
});
$("dash-scrub").addEventListener("input", event => {
  stopPlaying();
  dashboard.setCheckpoint(Number(event.target.value), true);
});
for (const button of document.querySelectorAll("[data-dash]")) {
  button.addEventListener("click", () => {
    for (const other of document.querySelectorAll("[data-dash]")) other.setAttribute("aria-pressed", String(other === button));
    $("dash-flow-panel").hidden = button.dataset.dash !== "flow";
    $("dash-tree-panel").hidden = button.dataset.dash !== "tree";
  });
}
$("dash-export").addEventListener("click", () => {
  const blob = new Blob([JSON.stringify({ trace: traceData, turn: turnData }, null, 2)], { type: "application/json" });
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = `specialist-turn-${turnId || "trace"}.json`;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
});
let resizeTimer;
addEventListener("resize", () => {
  clearTimeout(resizeTimer);
  resizeTimer = setTimeout(() => dashboard.redrawTimeline(), 150);
});

$("technical").addEventListener("click", () => {
  const on = $("technical").getAttribute("aria-pressed") !== "true";
  $("technical").setAttribute("aria-pressed", String(on));
  $("technical-view").hidden = !on;
  $("map-view").hidden = on;
  // The technical view is a modern dashboard; the shop keeps its pixel look.
  document.body.classList.toggle("tech", on);
  if (on) renderTechnical();
  else stopPlaying();
});
$("replay").addEventListener("click", () => {
  played = 0;
  speed = 4;
  beatStart = performance.now();
  robot = { x: STATIONS.desk.stand[0], y: STATIONS.desk.stand[1] };
  from = { ...robot };
});
$("turn-picker").addEventListener("change", event => {
  turnId = event.target.value;
  history.replaceState(null, "", "?turn=" + turnId);
  void load();
});

await fillPicker();
await load();
requestAnimationFrame(frame);
