// The user's own browser: a live view, its settings, and what can be brought over.
import { showBring } from "./bring.js";
import { field, segments, select, toggle } from "./controls.js";
import { $, api, attempt, h, icon, keep, toast } from "./dom.js";
import { LiveView } from "./windows.js";

const TABS = [["", "Live", "monitor"], ["settings", "Settings", "settings"], ["bring", "Bring over", "puzzle"]];

let view = null;
let shown = null;

export function showBrowser(tab, main) {
  const changed = tab !== shown;
  shown = tab;
  keep($("browser-tabs"), tab, () => TABS.map(([name, text, picture]) => h("a", { role: "tab", href: `#/browser${name ? `/${name}` : ""}`, "aria-selected": String(name === tab) }, icon(picture), text)));
  $("browser-desk").hidden = tab !== "";
  $("browser-setup").hidden = tab === "";
  if (tab === "") return showLive(main);
  closeLive();
  if (!changed) return;
  if (tab === "bring") showBring($("browser-setup"));
  else showSettings();
}

export function leaveBrowser() {
  shown = null;
  closeLive();
}

function closeLive() {
  view?.close();
  view = null;
  $("browser-controls").replaceChildren();
  $("browser-controls").key = null;
}

function showLive(main) {
  if (!view) {
    view = new LiveView("main");
    $("browser-desk").replaceChildren(view.root);
  }
  const session = main?.session;
  view.locked = Boolean(session) && session.status !== "paused" && session.status !== "waiting";
  const task = session && (session.parent || session.id);
  keep($("browser-controls"), [task, session?.title], () => [
    h("span", { className: "hint", id: "browser-hint" }, ...(session ? ["In use by ", h("a", { href: `#/task/${task}` }, session.title)] : ["Sign in to sites here, and tasks can use them."])),
    view.pasteButton(),
  ]);
}

// -- settings -----------------------------------------------------------------------------

const language = (code) => { try { return new Intl.DisplayNames([navigator.language], { type: "language" }).of(code); } catch { return code; } };

const showSettings = attempt(async () => {
  const box = $("browser-setup");
  const now = await api("GET", "browser/settings");
  if (shown !== "settings") return;
  const zones = Intl.supportedValuesOf?.("timeZone") || [];
  const mine = { languages: [...navigator.languages], timezone: Intl.DateTimeFormat().resolvedOptions().timeZone, theme: matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light" };

  const languages = h("input", { value: now.languages.join(", "), placeholder: "English", spellcheck: false });
  const named = h("span", { className: "hint" });
  const name = () => { named.textContent = languages.value.split(/[\s,;]+/).filter(Boolean).map(language).join(", ") || "In the order in which you prefer them, such as de, en"; };
  languages.addEventListener("input", name);
  name();
  const timezone = h("input", { value: now.timezone, placeholder: "That of the server", list: "zones", spellcheck: false });
  const theme = segments("Theme of sites", [["", "Default"], ["light", "Light", "sun"], ["dark", "Dark", "moon"]], now.theme);
  const zoom = select([75, 80, 90, 100, 110, 125, 150, 175, 200].concat([now.zoom]).filter((n, i, all) => all.indexOf(n) === i).sort((a, b) => a - b).map((n) => [n, `${n}%`]), now.zoom);
  const search = select(now.search_engines.map((engine) => [engine, engine]), now.search);
  const start = h("input", { value: now.start_page, placeholder: "An empty page", spellcheck: false });
  const bar = toggle("Show the bookmarks bar", now.bookmark_bar);
  const third = toggle("Block third-party cookies", now.block_third_party_cookies, null, "Fewer sites can follow you. Some sign-ins with another account stop working.");
  const collect = () => ({
    languages: languages.value.split(/[\s,;]+/).filter(Boolean), timezone: timezone.value.trim(), theme: theme.value, zoom: Number(zoom.value),
    search: search.value, start_page: start.value.trim(), bookmark_bar: bar.input.checked, block_third_party_cookies: third.input.checked,
  });
  const save = attempt(async (values) => {
    await api("PUT", "browser/settings", values);
    toast("Saved for all browsers");
    showSettings();
  });
  box.replaceChildren(h("form", { className: "column wide", onsubmit: (event) => { event.preventDefault(); save(collect()); } },
    h("p", { className: "lead" }, "These hold for your browser and for every other one that Flow opens for a task."),
    h("div", { className: "callout plain" }, icon("copy"), h("p", {}, h("strong", {}, "Use the settings of this browser. "), `${mine.languages.slice(0, 3).map(language).join(", ")}, ${mine.timezone}, ${mine.theme} theme.`),
      h("button", { type: "button", className: "outline", onclick: () => save(mine) }, "Copy them")),
    h("section", { className: "block" }, h("h2", {}, "How sites see you"),
      h("div", { className: "panel pad fields" },
        field("Languages", h("div", { className: "field" }, languages, named)),
        field("Time zone", timezone), h("datalist", { id: "zones" }, zones.map((value) => h("option", { value }))),
        h("div", { className: "field wide" }, h("span", { className: "label" }, "Theme of sites"), h("div", {}, theme)))),
    h("section", { className: "block" }, h("h2", {}, "How it works for you"),
      h("div", { className: "panel pad fields" }, field("Search engine", search), field("Zoom", zoom), field("Start page", start, null, "wide"), h("div", { className: "wide" }, bar), h("div", { className: "wide" }, third))),
    h("div", { className: "row end" }, h("span", { className: "hint" }, "Time zone, zoom and theme restart your browser. Its tabs stay."), h("button", { className: "primary" }, "Save"))));
});
