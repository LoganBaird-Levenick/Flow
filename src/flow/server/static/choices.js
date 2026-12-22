// Choices that a task and a routine have in common.
import { button, h, toast } from "./dom.js";
import { field, picker, popover } from "./controls.js";

export const APPROVALS = [
  { value: "important", icon: "shield-check", short: "Asks when it matters", label: "Before it matters", hint: "Before clicks that send, buy, publish or delete" },
  { value: "each", icon: "hand", short: "Asks at each step", label: "At each step", hint: "No code runs without your approval" },
  { value: "never", icon: "shield-off", short: "Never asks", label: "Never", hint: "Everything runs by itself. For tasks you have tried before" },
];
export const approvalPicker = (value, onchange) => picker({ label: "When Flow asks you", options: APPROVALS, value, onchange });

export const LOGINS = [
  { value: true, icon: "user-round", short: "With my logins", label: "With my logins", hint: "Sites where you are signed in, and saved logins" },
  { value: false, icon: "globe", short: "Without logins", label: "Without logins", hint: "In a clean browser that no site knows" },
];
export const loginsPicker = (value, onchange) => picker({ label: "Logins", options: LOGINS, value, onchange });

export const NOTIFY = [["changes", "When something has changed"], ["always", "After every run"], ["failures", "Only if it fails"]];

export const siteList = (text) => text.split(/[\s,;]+/).map((site) => site.trim().replace(/^https?:\/\//, "").replace(/\/.*$/, "")).filter(Boolean);
export const siteWords = (sites) => (sites.length > 1 ? `${sites[0]} and ${sites.length - 1} more` : sites[0]);

/** A chip that limits a task to certain sites. `root.value` is the list of them. */
export function sitesPicker(value, onchange = () => {}) {
  let sites = value || [];
  const root = button("lock", "All sites", { className: "chip" });
  const show = () => {
    root.lastChild.textContent = sites.length ? `Only ${siteWords(sites)}` : "All sites";
    root.classList.toggle("on", sites.length > 0);
    root.title = "Sites that may be opened";
    root.setAttribute("aria-label", `Sites: ${root.lastChild.textContent}`);
  };
  const set = (next) => { sites = next; show(); onchange(sites); };
  popover(root, (close) => {
    const area = h("textarea", { rows: 3, value: sites.join("\n"), placeholder: "example.com" });
    const done = () => {
      const next = siteList(area.value);
      const wrong = next.find((site) => !/^[^\s/]+\.[^\s/]+$/.test(site) && site !== "localhost");
      if (wrong) return toast(new Error(`“${wrong}” is not the address of a site.`));
      set(next);
      close();
    };
    return [field("Open only these sites", area, "One per line. Everything else is blocked, for the browser and for Python. Leave it empty to allow all."),
      h("footer", {}, h("button", { type: "button", className: "primary", onclick: done }, "Apply"))];
  }, { className: "menu form" });
  Object.defineProperty(root, "value", { get: () => sites, set: (next) => { sites = next; show(); } });
  show();
  return root;
}
