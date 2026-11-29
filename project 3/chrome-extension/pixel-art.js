// Pixel sprites drawn as code: each sprite is a grid of characters, each
// character a colour from the palette ("." is transparent). Used by the
// side panel's pixel skin (as SVG) and by the control room (on a canvas).

export const PALETTE = {
  k: "#1b1b2f", // outline
  w: "#f4f4f8", // white
  g: "#9aa3b5", // metal
  d: "#5b6478", // dark metal
  b: "#4f46e5", // accent
  v: "#7c3aed", // violet
  c: "#38bdf8", // screen cyan
  y: "#facc15", // light
  r: "#ef4444", // red
  n: "#a16207", // wood
  m: "#ca8a04", // light wood
  s: "#22c55e", // green
  p: "#f9a8d4", // pink
};

export const SPRITES = {
  robot: [
    "......kk......",
    "......yk......",
    "...kkkkkkkk...",
    "..kggggggggk..",
    "..kgcckkccgk..",
    "..kgcckkccgk..",
    "..kggggggggk..",
    "...kgrrrrgk...",
    "..kkkkkkkkkk..",
    ".kgbbbbbbbbgk.",
    ".kgbwwbbwwbgk.",
    ".kgbbbbbbbbgk.",
    "..kkbbbbbbkk..",
    "...kdk..kdk...",
    "...kdk..kdk...",
    "..kkkk..kkkk..",
  ],
  robotStep: [
    "......kk......",
    "......yk......",
    "...kkkkkkkk...",
    "..kggggggggk..",
    "..kgcckkccgk..",
    "..kgcckkccgk..",
    "..kggggggggk..",
    "...kgrrrrgk...",
    "..kkkkkkkkkk..",
    ".kgbbbbbbbbgk.",
    ".kgbwwbbwwbgk.",
    ".kgbbbbbbbbgk.",
    "..kkbbbbbbkk..",
    "..kdk....kdk..",
    ".kkdk....kdkk.",
    ".kkk......kkk.",
  ],
  desk: [
    "....kkkkkkkk....",
    "....kccccccck...",
    "....kcwccwcck...",
    "....kccccccck...",
    "....kkkkkkkkk...",
    "......kddk......",
    "kkkkkkkkkkkkkkkk",
    "knnnnnnnnnnnnnnk",
    "kmmmmmmmmmmmmmmk",
    "knk..........knk",
    "knk..........knk",
    "kkk..........kkk",
  ],
  shelf: [
    "kkkkkkkkkkkkkkkkkkkk",
    "knnnnnnnnnnnnnnnnnnk",
    "kn.kkk..kkk...kkk.nk",
    "kn.kbk..kvk...kck.nk",
    "kn.kkk..kkk...kkk.nk",
    "kmmmmmmmmmmmmmmmmmmk",
    "kn..kkk...kkk.kkk.nk",
    "kn..kyk...ksk.kpk.nk",
    "kn..kkk...kkk.kkk.nk",
    "kmmmmmmmmmmmmmmmmmmk",
    "kn................nk",
    "kkkkkkkkkkkkkkkkkkkk",
  ],
  basket: [
    "...kkkkkkkkkk...",
    "..k..........k..",
    ".k............k.",
    "kkkkkkkkkkkkkkkk",
    "kmnmnmnmnmnmnmnk",
    "knmnmnmnmnmnmnmk",
    ".kmnmnmnmnmnmnk.",
    ".knmnmnmnmnmnmk.",
    "..kkkkkkkkkkkk..",
  ],
  register: [
    "......kkkkkkkk",
    "......kwwwwwwk",
    "......kwkkkkwk",
    "kkkkkkkkkkkkkk",
    "kgggggggkccckk",
    "kgkgkgkgkcsckk",
    "kgggggggkccckk",
    "kddddddddddddk",
    "kddddddddddddk",
    "kkkkkkkkkkkkkk",
  ],
  box: [
    "kkkkkk",
    "kmnnmk",
    "knmmnk",
    "kmnnmk",
    "kkkkkk",
  ],
  bag: [
    "....kkkk....",
    "...k....k...",
    "..k......k..",
    "kkkkkkkkkkkk",
    "kmmmmmmmmmmk",
    "kmmnnnnnnmmk",
    "kmmnmmmmnmmk",
    "kmmnnnnnnmmk",
    "kmmmmmmmmmmk",
    "kkkkkkkkkkkk",
  ],
};

/** Draw `sprite` on a 2D canvas context at (x, y), one canvas pixel per cell times `scale`. */
export function drawSprite(ctx, sprite, x, y, scale = 1, flip = false) {
  const rows = SPRITES[sprite] || sprite;
  rows.forEach((row, j) => {
    [...row].forEach((cell, i) => {
      const colour = PALETTE[cell];
      if (!colour) return;
      ctx.fillStyle = colour;
      const column = flip ? row.length - 1 - i : i;
      ctx.fillRect(x + column * scale, y + j * scale, scale, scale);
    });
  });
}

/** The same sprite as an SVG element (crisp at any size), built from rects. */
export function spriteSvg(doc, sprite, className = "") {
  const rows = SPRITES[sprite] || sprite;
  const ns = "http://www.w3.org/2000/svg";
  const svg = doc.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", `0 0 ${rows[0].length} ${rows.length}`);
  svg.setAttribute("shape-rendering", "crispEdges");
  svg.setAttribute("aria-hidden", "true");
  // Each cell is a filled square: no outline from the page's icon style.
  svg.setAttribute("style", "stroke:none");
  if (className) svg.setAttribute("class", className);
  rows.forEach((row, j) => {
    [...row].forEach((cell, i) => {
      if (!PALETTE[cell]) return;
      const rect = doc.createElementNS(ns, "rect");
      rect.setAttribute("x", i);
      rect.setAttribute("y", j);
      rect.setAttribute("width", 1);
      rect.setAttribute("height", 1);
      rect.setAttribute("fill", PALETTE[cell]);
      svg.append(rect);
    });
  });
  return svg;
}
