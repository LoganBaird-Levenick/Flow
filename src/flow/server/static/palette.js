// Find anything: pages, tasks, routines and things to do, from the keyboard.
import { dialog } from "./controls.js";
import { api, h, icon } from "./dom.js";
import { ago } from "./tasks.js";
import { t } from "./words.js";

const PAGES = [
  ["plus", t("New task"), "#/"], ["list-checks", t("Tasks"), "#/tasks"], ["repeat", t("Routines"), "#/routines"], ["newspaper", t("Today: what the routines have found"), "#/today"], ["app-window", t("Your browser"), "#/browser"], ["circle-dot", t("Show Flow a task once"), "#/browser/show"],
  ["settings", t("Browser settings: languages, zoom, theme, search engine"), "#/browser/settings"], ["puzzle", t("Bring over logins, bookmarks and settings"), "#/browser/bring"],
  ["key-round", t("Logins and passwords"), "#/logins"], ["folder", t("Files"), "#/files"], ["cpu", t("Models"), "#/settings/models"], ["bell", t("Alerts"), "#/settings/alerts"], ["smartphone", t("Devices: phone, tablet, other computers"), "#/settings/devices"], ["users", t("People who share this Flow, work and private apart"), "#/settings/people"], ["notebook-pen", t("Notes on sites"), "#/settings/sites"],
  ["plug", t("Connect services: calendar, mail, Home Assistant"), "#/settings/services"], ["terminal", t("Let other agents use Flow, MCP"), "#/settings/programs"], ["server", t("System: version, clean-up, backup"), "#/settings/system"],
];

export function openPalette(tasks) {
  if (document.querySelector("dialog.palette")) return;
  let routines = [], entries = [], at = 0;
  const input = h("input", { type: "search", placeholder: t("Search tasks, routines and pages"), "aria-label": t("Search"), role: "combobox", "aria-controls": "found", "aria-expanded": "true", autofocus: true });
  const found = h("div", { className: "found", id: "found", role: "listbox", "aria-label": t("Results") });
  const box = dialog(t("Search"), (close) => {
    const show = () => {
      const words = input.value.toLowerCase().split(/\s+/).filter(Boolean);
      const matches = (text) => words.every((word) => text.toLowerCase().includes(word));
      entries = [
        ...PAGES.filter(([, name]) => matches(name)).slice(0, words.length ? 4 : 0),
        ...routines.filter((one) => matches(`${one.title} ${one.task}`)).slice(0, 5).map((one) => ["repeat", one.title, `#/routines/${one.id}`, t("Routine")]),
        ...tasks.filter((one) => matches(`${one.title} ${one.answer}`)).slice(0, 8).map((one) => ["message-square", one.title, `#/task/${one.id}`, ago(one.updated)]),
        ...(words.length ? [] : PAGES),
      ];
      at = 0;
      found.replaceChildren(...entries.map(([picture, name, href, note], index) => h("a", { href, role: "option", id: `found-${index}`, tabIndex: -1, onclick: close, onpointermove: () => mark(index) }, icon(picture), h("span", {}, name), note ? h("small", {}, note) : null)));
      if (!entries.length) found.append(h("p", { className: "empty" }, t("Nothing matches.")));
      mark(0);
    };
    const mark = (index) => {
      at = index;
      [...found.children].forEach((node, i) => node.setAttribute("aria-selected", String(i === at)));
      if (entries.length) input.setAttribute("aria-activedescendant", `found-${at}`);
    };
    input.addEventListener("input", show);
    input.addEventListener("keydown", (event) => {
      const move = { ArrowDown: 1, ArrowUp: -1 }[event.key];
      if (move && entries.length) { event.preventDefault(); mark((at + move + entries.length) % entries.length); found.children[at].scrollIntoView({ block: "nearest" }); }
      if (event.key === "Enter" && entries[at]) { event.preventDefault(); location.hash = entries[at][2]; close(); }
    });
    api("GET", "routines").then((list) => { routines = list; if (box.open) show(); }).catch(() => {});
    show();
    return [h("label", { className: "search" }, icon("search"), input), found];
  }, { className: "palette" });
}
