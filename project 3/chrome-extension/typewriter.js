// Shows a finished reply as if it were being typed. The reply is complete
// before this starts (it passed the answer check), so this is only how it
// appears: short replies type at a quick reading speed, long ones never take
// more than about two seconds. Progress follows the clock, not the frame
// count, so a busy or background panel does not slow it down.

const MAX_MS = 2000;
const MIN_CHARS_PER_MS = 0.09;

/** How many of `total` characters are shown `elapsed` ms after the start. */
export function revealedAt(elapsed, total) {
  const rate = Math.max(MIN_CHARS_PER_MS, total / MAX_MS);
  return Math.min(total, Math.max(0, Math.ceil(elapsed * rate)));
}

/** The text nodes under `root`, in reading order, each with its block. */
function textNodes(root) {
  const nodes = [];
  const walk = (node, block) => {
    for (const child of node.childNodes) {
      if (child.nodeType === 3) nodes.push({ node: child, text: child.data, block });
      else walk(child, child.tagName === "LI" || node === root ? child : block);
    }
  };
  walk(root, root);
  return nodes;
}

/**
 * Empty every text node under `root`, then fill them back in order. Blocks
 * (paragraphs, list items) appear when their first letter does, so empty
 * bullets never show. Calls `onFrame` after each step and resolves when all
 * text is back; `skip()` shows everything at once.
 */
export function typeOut(root, { onFrame = () => {}, now = () => performance.now() } = {}) {
  const nodes = textNodes(root);
  const total = nodes.reduce((sum, item) => sum + item.text.length, 0);
  const blocks = new Set(nodes.map(item => item.block).filter(block => block !== root));
  for (const item of nodes) item.node.data = "";
  for (const block of blocks) block.classList.add("pending");
  let caret = null;
  const moveCaret = target => {
    if (caret === target) return;
    caret?.classList.remove("caret");
    caret = target;
    caret?.classList.add("caret");
  };
  let finish;
  const done = new Promise(resolve => { finish = resolve; });
  let stopped = false;
  const end = () => {
    stopped = true;
    moveCaret(null);
    for (const item of nodes) item.node.data = item.text;
    for (const block of blocks) block.classList.remove("pending");
    onFrame();
    finish();
  };
  const started = now();
  const frame = () => {
    if (stopped) return;
    let left = revealedAt(now() - started, total);
    let current = null;
    for (const item of nodes) {
      const take = Math.min(left, item.text.length);
      if (item.node.data.length !== take) item.node.data = item.text.slice(0, take);
      if (take > 0 || left > 0) item.block.classList?.remove("pending");
      left -= take;
      if (take < item.text.length || left <= 0) {
        current = item.node.parentElement;
        break;
      }
    }
    moveCaret(current);
    onFrame();
    if (left > 0 || revealedAt(now() - started, total) >= total) end();
    else if (typeof document !== "undefined" && document.hidden) setTimeout(frame, 16);
    else requestAnimationFrame(frame);
  };
  if (!total) end();
  else frame();
  return {
    done,
    skip() {
      if (!stopped) end();
    },
  };
}
