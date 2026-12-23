// Menus, dialogs and other controls that browsers do not have, or not in this form.
import { h, icon } from "./dom.js";
import { t } from "./words.js";

// -- menus --------------------------------------------------------------------------------

/** Open something next to a button. `build` gets a function that closes it. */
export function popover(trigger, build, { className = "menu", side = "below" } = {}) {
  let closed = 0;
  const box = h("div", { className, popover: "auto" });
  trigger.setAttribute("aria-expanded", "false");
  box.addEventListener("toggle", (event) => {
    trigger.setAttribute("aria-expanded", String(event.newState === "open"));
    if (event.newState === "closed") { closed = Date.now(); box.remove(); }
  });
  const close = () => { if (box.isConnected) box.hidePopover(); };
  trigger.addEventListener("click", () => {
    if (Date.now() - closed < 200) return; // this very click has closed it
    box.replaceChildren(...[build(close)].flat().filter(Boolean));
    (trigger.closest("dialog") || document.body).append(box);
    box.showPopover();
    place(box, trigger, side);
    (box.querySelector("[aria-checked=true]") || box.querySelector("button, input, a"))?.focus();
  });
  box.addEventListener("keydown", (event) => {
    const items = [...box.querySelectorAll("[role^=menuitem]")], at = items.indexOf(document.activeElement);
    const to = { ArrowDown: at + 1, ArrowUp: at - 1, Home: 0, End: items.length - 1 }[event.key];
    if (at < 0 || to === undefined) return;
    event.preventDefault();
    items[(to + items.length) % items.length].focus();
  });
  return { box, close };
}

function place(box, trigger, side) {
  const at = trigger.getBoundingClientRect(), { offsetWidth: width, offsetHeight: height } = box;
  const above = at.top - height - 6, below = at.bottom + 6;
  const fits = side === "above" ? above >= 8 : below + height > innerHeight - 8 && above >= 8;
  box.style.top = `${Math.max(8, fits ? above : Math.min(below, innerHeight - height - 8))}px`;
  box.style.left = `${Math.max(8, Math.min(at.left, innerWidth - width - 8))}px`;
}

/** A button that shows a choice and opens a menu with all of them. */
export function picker({ label, options, value, onchange = () => {}, name, className = "chip" }) {
  const root = h("button", { type: "button", className, "aria-haspopup": "menu" });
  let list = options, chosen = value;
  const show = () => {
    const option = list.find((one) => one.value === chosen) || list[0] || { label: "" };
    root.replaceChildren(icon(option.icon || name), h("span", {}, option.short || option.label), icon("chevron-down", "small"));
    root.setAttribute("aria-label", `${label}: ${option.short || option.label}`);
    root.title = label;
  };
  popover(root, (close) => list.map((option) => (option.line ? h("hr") : h("button", {
    type: "button", ...(option.value === undefined ? { role: "menuitem" } : { role: "menuitemradio", "aria-checked": String(option.value === chosen) }),
    onclick: () => { close(); root.focus(); if (option.run) return option.run(); root.value = option.value; onchange(option.value); },
  }, icon(option.icon || name), h("span", {}, option.label, option.hint ? h("small", {}, option.hint) : null), icon("check", "tick")))));
  Object.defineProperty(root, "value", { get: () => chosen, set: (next) => { chosen = next; show(); } });
  root.setOptions = (next, now = chosen) => { list = next; root.value = now; };
  show();
  return root;
}

/** A menu of actions behind a button. */
export function actions(trigger, build) {
  popover(trigger, (close) => build().filter(Boolean).map((item) => h("button", {
    type: "button", role: "menuitem", className: item.danger ? "danger" : "", onclick: () => { close(); item.run(); },
  }, icon(item.icon), h("span", {}, item.label, item.hint ? h("small", {}, item.hint) : null))));
  trigger.setAttribute("aria-haspopup", "menu");
  return trigger;
}

// -- dialogs ------------------------------------------------------------------------------

/** Show a dialog. `build` gets a function that closes it. */
export function dialog(title, build, { className = "" } = {}) {
  const box = h("dialog", { className, "aria-label": title });
  const close = () => box.close();
  box.append(h("header", {}, h("h2", {}, title), h("button", { type: "button", className: "bare", "aria-label": t("Close"), onclick: close }, icon("x"))),
    ...[build(close, box)].flat().filter(Boolean));
  box.addEventListener("close", () => box.remove());
  box.addEventListener("pointerdown", (event) => { if (event.target === box) close(); });
  document.body.append(box);
  box.showModal();
  return box;
}

/** Ask before something that cannot be undone. */
export const sure = (title, text, action) => new Promise((resolve) => {
  dialog(title, (close, box) => {
    box.addEventListener("close", () => resolve(false));
    return [h("p", {}, text), h("footer", {},
      h("button", { type: "button", className: "outline", onclick: close }, t("Cancel")),
      h("button", { type: "button", className: "danger", autofocus: true, onclick: () => { resolve(true); close(); } }, action))];
  }, { className: "narrow" });
});

// -- fields -------------------------------------------------------------------------------

let fields = 0;
export function field(label, input, hint, className = "") {
  const control = input.matches("input, select, textarea") ? input : input.querySelector("input, select, textarea");
  control.id ||= `field-${++fields}`;
  const note = hint ? h("span", { className: "hint", id: `${control.id}-hint` }, hint) : null;
  if (note) control.setAttribute("aria-describedby", note.id);
  return h("div", { className: `field ${className}` }, h("label", { className: "label", htmlFor: control.id }, label), input, note);
}

export function toggle(label, checked, onchange, hint) {
  const input = h("input", { type: "checkbox", role: "switch", checked, onchange: () => onchange?.(input.checked) });
  if (label) input.setAttribute("aria-label", label);
  if (hint) input.setAttribute("aria-description", hint);
  const root = h("label", { className: "toggle" }, h("span", {}, label, hint ? h("small", {}, hint) : null), input);
  root.input = input;
  return root;
}

export const select = (options, value, onchange) => {
  const node = h("select", { onchange: () => onchange?.(node.value) }, options.map(([key, label]) => h("option", { value: key, selected: String(key) === String(value ?? "") }, label)));
  return node;
};

let groups = 0;
/** Two to five choices side by side. */
export function segments(label, options, value, onchange) {
  const group = `segments-${++groups}`;
  const root = h("div", { className: "segments", role: "radiogroup", "aria-label": label }, options.map(([key, text, name]) => h("label", {},
    h("input", { type: "radio", name: group, value: key, checked: key === value, onchange: () => { root.value = key; onchange?.(key); } }), name ? icon(name) : null, h("span", {}, text))));
  root.value = value;
  return root;
}

/** Nothing to show yet, and what to do about it. */
export const blank = (name, title, text, ...more) => h("div", { className: "blank" }, h("span", { className: "blank-icon" }, icon(name)), h("strong", {}, title), h("p", {}, text), ...more);
