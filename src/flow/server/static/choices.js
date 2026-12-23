// Choices that a task and a routine have in common.
import { api, attempt, button, h, icon, recall, remember, toast } from "./dom.js";
import { dialog, field, picker, popover, select } from "./controls.js";
import { locale, t } from "./words.js";

// -- when to ask, and what it may cost ----------------------------------------------------

export const APPROVALS = [
  { value: "important", icon: "shield-check", short: t("Asks when it matters"), label: t("Before it matters"), hint: t("Before clicks that send, buy, publish or delete") },
  { value: "each", icon: "hand", short: t("Asks at each step"), label: t("At each step"), hint: t("No code runs without your approval") },
  { value: "never", icon: "shield-off", short: t("Only asks to pay"), label: t("Only to pay"), hint: t("Everything else runs by itself, except opening your bank") },
];
const CURRENCIES = ["EUR", "USD", "GBP", "CHF", "CAD", "AUD", "NZD", "SEK", "NOK", "DKK", "PLN", "CZK", "HUF", "RON", "BRL", "MXN", "INR", "JPY", "KRW", "CNY", "HKD", "SGD", "TRY", "ZAR", "ILS", "THB"];
const HOME = { US: "USD", GB: "GBP", CH: "CHF", CA: "CAD", AU: "AUD", NZ: "NZD", SE: "SEK", NO: "NOK", DK: "DKK", PL: "PLN", CZ: "CZK", HU: "HUF", RO: "RON", BR: "BRL", MX: "MXN", IN: "INR", JP: "JPY", KR: "KRW", CN: "CNY", HK: "HKD", SG: "SGD", TR: "TRY", ZA: "ZAR", IL: "ILS", TH: "THB" };

/** "50 EUR" as people write it. */
export function moneyWords(text) {
  const [amount, currency] = text.split(" ");
  return new Intl.NumberFormat(locale, { style: "currency", currency, minimumFractionDigits: amount % 1 ? 2 : 0 }).format(amount);
}

/** An amount and its currency. `root.value` is like "50 EUR", or empty. */
export function moneyField(value) {
  const [amount, currency] = (value || "").split(" ");
  const input = h("input", { type: "number", min: 0, step: "any", inputMode: "decimal", value: amount || "", placeholder: t("No limit") });
  const unit = select(CURRENCIES.map((code) => [code, code]), currency || recall("flow-currency", HOME[new Intl.Locale(navigator.language).maximize().region] || "EUR"));
  unit.setAttribute("aria-label", t("Currency"));
  const root = h("div", { className: "row money" }, input, unit);
  Object.defineProperty(root, "value", { get: () => { remember("flow-currency", unit.value); return +input.value > 0 ? `${+input.value} ${unit.value}` : ""; } });
  return root;
}
const LIMIT_HINT = t("Flow refuses what would cost more, and still asks you before each payment. Empty: no limit.");
export const limitField = (value) => { const root = moneyField(value); return { root, field: field(t("Spend at most"), root, LIMIT_HINT, "wide") }; };

/** What the model may cost, in dollars. `root.value` is a number, or empty. */
export const budgetField = (value, placeholder = t("No limit")) => h("input", { type: "number", min: 0, step: "any", inputMode: "decimal", value: value || "", placeholder });

/** With a `limit`, even an empty one, there is also a choice of how much may be spent. */
export function approvalPicker(value, onchange = () => {}, limit) {
  let most = limit;
  const options = () => [
    ...APPROVALS.map((one) => (most ? { ...one, short: t`${one.short}, up to ${moneyWords(most)}` } : one)),
    ...(limit === undefined ? [] : [{ line: true }, { icon: "wallet", label: most ? t`At most ${moneyWords(most)}` : t("Set a spending limit"), run: ask }]),
  ];
  const ask = () => dialog(t("Spending limit"), (close) => {
    const { root: amount, field: line } = limitField(most);
    return h("form", { onsubmit: (event) => { event.preventDefault(); root.limit = amount.value; onchange(root.value); close(); } }, line,
      h("footer", {}, h("button", { type: "button", className: "outline", onclick: close }, t("Cancel")), h("button", { className: "primary" }, t("Apply"))));
  }, { className: "narrow" });
  const root = picker({ label: t("When Flow asks you"), options: options(), value, onchange });
  Object.defineProperty(root, "limit", { get: () => most || "", set: (next) => { most = next; root.setOptions(options()); } });
  Object.defineProperty(root, "choices", { get: () => ({ approve: root.value, spend: root.limit }) });
  return root;
}

// -- logins -------------------------------------------------------------------------------

/** Pick some of the sites that the user has a login for. */
export async function pickLogins(chosen) {
  const [saved, sites] = await Promise.all([api("GET", "logins").catch(() => []), api("GET", "browser/sites").catch(() => [])]);
  const known = [...new Set([...chosen, ...saved.map((login) => login.site), ...sites.filter((site) => site.login).map((site) => site.site)])].sort();
  return new Promise((resolve) => {
    dialog(t("Which logins may it use?"), (close, box) => {
      box.addEventListener("close", () => resolve(null));
      const boxes = known.map((site) => h("label", { className: "check" }, h("input", { type: "checkbox", value: site, checked: chosen.includes(site) }), h("span", {}, site)));
      const search = h("input", { type: "search", placeholder: t("Search"), "aria-label": t("Search the logins"), oninput: () => boxes.forEach((one) => { one.hidden = !one.textContent.includes(search.value.trim().toLowerCase()); }) });
      return h("form", { onsubmit: (event) => {
        event.preventDefault();
        resolve(boxes.map((one) => one.firstChild).filter((input) => input.checked).map((input) => input.value));
        close();
      } },
        h("p", {}, t("The task works in a browser that is only signed in to these. The rest of the web stays open to it.")),
        known.length > 10 ? h("label", { className: "search" }, icon("search"), search) : null,
        known.length ? h("div", { className: "checks" }, boxes) : h("p", { className: "hint" }, t("You are not signed in anywhere yet, and there are no saved logins.")),
        h("footer", {}, h("button", { type: "button", className: "outline", onclick: close }, t("Cancel")), h("button", { className: "primary", disabled: !known.length }, t("Apply"))));
    }, { className: "narrow" });
  });
}

/** `value` is true, false, or a list of sites. */
export function loginsPicker(value, onchange = () => {}) {
  let some = Array.isArray(value) ? value : [];
  const options = () => [
    { value: true, icon: "user-round", short: t("With my logins"), label: t("With my logins"), hint: t("Sites where you are signed in, and saved logins") },
    { value: "some", icon: "key-round", short: some.length ? t`Login for ${siteWords(some)}` : t("With some logins"), label: t("With some logins"), hint: some.length ? some.join(", ") : t("You pick the sites that it is signed in to"), run: ask },
    { value: false, icon: "globe", short: t("Without logins"), label: t("Without logins"), hint: t("In a clean browser that no site knows") },
  ];
  const ask = attempt(async () => {
    const chosen = await pickLogins(some);
    if (!chosen) return;
    some = chosen;
    root.setOptions(options(), some.length ? "some" : false);
    onchange(root.all);
  });
  const root = picker({ label: t("Logins"), options: options(), value: some.length ? "some" : Boolean(value), onchange: () => onchange(root.all) });
  Object.defineProperty(root, "all", { get: () => (root.value === "some" ? some : root.value) });
  Object.defineProperty(root, "choices", {
    get: () => ({ logins: Boolean(root.value), login_sites: root.value === "some" ? some : [] }),
    set: (next) => { some = next.login_sites || []; root.setOptions(options(), next.logins && some.length ? "some" : Boolean(next.logins)); },
  });
  return root;
}

// -- sites --------------------------------------------------------------------------------

export const NOTIFY = [["changes", t("When something has changed")], ["always", t("After every run")], ["daily", t("Once a day, on the page of the day")], ["failures", t("Only if it fails")]];

export const siteList = (text) => text.split(/[\s,;]+/).map((site) => site.trim().replace(/^https?:\/\//, "").replace(/\/.*$/, "")).filter(Boolean);
export const siteWords = (sites) => (sites.length > 1 ? t`${sites[0]} and ${sites.length - 1} more` : sites[0]);

/** Two lists of sites: those that may be opened, and those where something may be sent. */
export function siteFields({ sites = [], use_sites = [] }) {
  const area = (list, placeholder) => h("textarea", { rows: 2, value: list.join("\n"), placeholder, spellcheck: false });
  const open = area(sites, t("All sites")), use = area(use_sites, t("All sites"));
  const read = (box) => {
    const list = siteList(box.value);
    const wrong = list.find((site) => !/^[^\s/]+\.[^\s/]+$/.test(site) && site !== "localhost");
    if (wrong) throw new Error(t`“${wrong}” is not the address of a site.`);
    return list;
  };
  return {
    fields: [
      field(t("Open only these sites"), open, t("One per line. Everything else is blocked, for the browser and for Python."), "wide"),
      field(t("Fill in and send only on these sites"), use, t("All others can be read, but nothing can be sent from them. So a page that tricks the agent has nowhere to send what it wants."), "wide"),
    ],
    read: () => ({ sites: read(open), use_sites: read(use) }),
  };
}

/** A chip that limits a task to certain sites. */
export function sitesPicker(onchange = () => {}) {
  let limits = { sites: [], use_sites: [] };
  const root = button("lock", t("All sites"), { className: "chip" });
  const show = () => {
    const { sites, use_sites } = limits;
    root.lastChild.textContent = sites.length ? t`Only ${siteWords(sites)}` : use_sites.length ? t`Uses only ${siteWords(use_sites)}` : t("All sites");
    root.classList.toggle("on", sites.length + use_sites.length > 0);
    root.title = t("Sites that may be opened and used");
    root.setAttribute("aria-label", t`Sites: ${root.lastChild.textContent}`);
  };
  popover(root, (close) => {
    const { fields, read } = siteFields(limits);
    const done = () => {
      try { root.choices = read(); } catch (error) { return toast(error); }
      onchange();
      close();
    };
    return [...fields, h("footer", {}, h("button", { type: "button", className: "primary", onclick: done }, t("Apply")))];
  }, { className: "menu form" });
  Object.defineProperty(root, "choices", { get: () => limits, set: (next) => { limits = { sites: [], use_sites: [], ...next }; show(); } });
  show();
  return root;
}
