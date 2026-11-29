// Runs in the extension's isolated world on Tunisianet: tells the panel that
// the cart changed, so it reads the cart again without a Refresh click.
let timer;
window.addEventListener("message", event => {
  if (event.source !== window || event.origin !== location.origin || event.data?.specialist !== "cart-changed") return;
  clearTimeout(timer);
  // One read after a burst of changes (a quantity typed digit by digit).
  timer = setTimeout(() => chrome.runtime.sendMessage({ type: "cartChanged" }).catch(() => {}), 600);
});
