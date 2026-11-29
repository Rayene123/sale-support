// Runs in the page's own world on Tunisianet: the store announces every cart
// change (add, remove, quantity) with its "updateCart" event. This passes a
// plain signal to cart-relay.js; nothing from the page is forwarded.
(() => {
  const announce = () => window.postMessage({ specialist: "cart-changed" }, location.origin);
  const listen = () => {
    if (!window.prestashop?.on) return false;
    window.prestashop.on("updateCart", announce);
    return true;
  };
  if (!listen()) window.addEventListener("load", listen, { once: true });
})();
