// The agent's checkout on Tunisianet's own pages (PrestaShop checkout steps:
// personal information, addresses, delivery, payment). Chrome serializes
// checkoutInPage into the checkout tab, so it uses only its arguments and DOM
// APIs. It fills what the shopper saved in the panel, never card details, and
// it places the order only for action "place", which the panel sends after the
// shopper presses Place order.

export const STEPS = ["personal-information", "addresses", "delivery", "payment"];

export function checkoutInPage(action, profile, choice) {
  if (location.origin !== "https://www.tunisianet.com.tn" || !location.pathname.startsWith("/commande")) {
    return { error: "not_checkout" };
  }
  const clean = value => String(value ?? "").replace(/\s+/g, " ").trim();
  const text = node => clean(node?.textContent);
  const fold = value => clean(value).normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase();
  const shown = node => Boolean(node && node.getClientRects().length && !node.closest("[hidden], .hidden-xs-up, .d-none"));
  const section = document.querySelector("section.checkout-step.-current") || document.querySelector("section.checkout-step.js-current-step");
  const step = section?.id?.replace(/^checkout-/, "").replace(/-step$/, "") || null;
  const labelOf = field => text(field.closest(".form-group")?.querySelector("label")) ||
    text(field.closest("label")) || clean(field.getAttribute("placeholder")) || field.name;
  const errors = () => [...document.querySelectorAll(".alert-danger, .help-block li, .form-control-comment.error, .js-error")]
    .filter(shown).map(text).filter(Boolean).slice(0, 4);

  function setValue(field, value) {
    const prototype = field.tagName === "SELECT" ? HTMLSelectElement.prototype
      : field.tagName === "TEXTAREA" ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(prototype, "value").set.call(field, value);
    field.dispatchEvent(new Event("input", { bubbles: true }));
    field.dispatchEvent(new Event("change", { bubbles: true }));
  }

  function tick(box) {
    if (box && !box.checked) box.click();
  }

  // Which saved detail goes in which field, by the store's own field names.
  const values = {
    firstname: profile?.firstName, lastname: profile?.lastName, email: profile?.email,
    phone: profile?.phone, phone_mobile: profile?.phone, address1: profile?.address,
    city: profile?.city, postcode: profile?.postcode,
  };

  function fill(form) {
    for (const field of form.querySelectorAll("input, select, textarea")) {
      if (!shown(field) || field.disabled) continue;
      const wanted = values[field.name];
      if (field.tagName === "SELECT") {
        if (field.name === "id_state" && profile?.state && !field.value) {
          const target = fold(profile.state);
          const option = [...field.options].find(item => item.value && fold(item.textContent) === target) ||
            [...field.options].find(item => item.value && (fold(item.textContent).includes(target) || target.includes(fold(item.textContent))));
          if (option) setValue(field, option.value);
        }
        continue;
      }
      if (field.type === "checkbox") {
        // Required consent boxes (terms, privacy) only with the shopper's consent.
        if (field.required && choice?.consent) tick(field);
        continue;
      }
      if (wanted && !field.value && ["text", "email", "tel", "number", ""].includes(field.type)) setValue(field, String(wanted));
    }
  }

  function missing(form) {
    return [...form.querySelectorAll("input[required], select[required], textarea[required]")]
      .filter(field => shown(field) && !field.disabled && (field.type === "checkbox" ? !field.checked : !clean(field.value)))
      .map(labelOf);
  }

  function state() {
    const result = { step, url: location.href, errors: errors() };
    const total = document.querySelector(".cart-summary-totals .cart-total .value, .cart-total .value");
    if (total) result.total = text(total);
    const address = document.querySelector("#checkout-addresses-step .address-item.selected .address, #checkout-addresses-step .address-body, #checkout-addresses-step .address");
    if (address) result.address = text(address).slice(0, 220);
    const carrier = document.querySelector("input[name^='delivery_option']:checked");
    if (carrier) result.delivery = text(carrier.closest(".delivery-option, .row, label")).slice(0, 160);
    if (step === "payment") {
      result.payments = [...document.querySelectorAll("input[name='payment-option']")].map(input => ({
        id: input.id,
        label: text(document.querySelector("label[for='" + CSS.escape(input.id) + "']")) || text(input.closest(".payment-option")) || input.id,
        module: input.getAttribute("data-module-name") || null,
      }));
      const terms = document.querySelector("input[name^='conditions_to_approve']");
      if (terms) result.terms = text(terms.closest("li, .condition-label, label") || terms.parentElement).slice(0, 200);
    }
    return result;
  }

  if (action === "read") return state();

  if (action === "fill") {
    if (!section) return { ...state(), error: "no_step" };
    if (step === "payment") return state();
    if (step === "delivery") {
      const options = [...section.querySelectorAll("input[name^='delivery_option']")];
      if (options.length && !options.some(option => option.checked)) options[0].click();
    }
    // The guest form, not the hidden sign-in form, when both are on the page.
    const forms = [...section.querySelectorAll("form")].filter(shown);
    const form = forms.find(item => item.querySelector("[data-link-action='register-new-customer']")) || forms[0];
    if (!form) return { ...state(), error: "no_form" };
    fill(form);
    const needs = missing(form);
    if (needs.length) return { ...state(), needs };
    const button = [...form.querySelectorAll("button[type='submit'], input[type='submit']")]
      .find(item => shown(item) && !item.disabled && item.getAttribute("data-link-action") !== "sign-in");
    if (!button) return { ...state(), error: "no_button" };
    button.click();
    return { ...state(), clicked: true };
  }

  if (action === "place") {
    if (step !== "payment") return { ...state(), error: "not_payment" };
    const option = choice?.payment && document.getElementById(choice.payment);
    if (!option || option.name !== "payment-option") return { ...state(), error: "no_payment" };
    option.click();
    if (!choice?.consent) return { ...state(), error: "no_consent" };
    for (const box of document.querySelectorAll("input[name^='conditions_to_approve']")) tick(box);
    // Some payment modules show their own small form; its required fields stay the shopper's.
    const extra = document.getElementById("pay-with-" + choice.payment + "-form") || document.getElementById(choice.payment + "-additional-information");
    const needs = extra ? missing(extra) : [];
    if (needs.length) return { ...state(), needs };
    const button = document.querySelector("#payment-confirmation button, #payment-confirmation input[type='submit']");
    if (!button) return { ...state(), error: "no_button" };
    if (button.disabled) return { ...state(), error: "button_disabled" };
    button.click();
    return { ...state(), placed: true };
  }
  return { error: "unknown_action" };
}
