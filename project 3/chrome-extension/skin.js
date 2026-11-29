// The panel's two looks: "modern" (the default) and "pixel". The choice is
// kept in chrome.storage so the panel opens the way it was left.

export const SKINS = ["modern", "pixel"];

/** A stored value as a known skin; anything else is the default. */
export function knownSkin(value) {
  return SKINS.includes(value) ? value : "modern";
}

/** The other skin, for the toggle. */
export function nextSkin(current) {
  return knownSkin(current) === "pixel" ? "modern" : "pixel";
}

/** Show `skin` on the page: the body's class and the toggle's labels. */
export function applySkin(body, toggle, skin) {
  const pixel = knownSkin(skin) === "pixel";
  body.classList.toggle("pixel", pixel);
  toggle.setAttribute("aria-pressed", String(pixel));
  toggle.title = pixel ? "Modern look" : "Pixel look";
  toggle.setAttribute("aria-label", pixel ? "Switch to the modern look" : "Switch to the pixel look");
  return pixel ? "pixel" : "modern";
}
