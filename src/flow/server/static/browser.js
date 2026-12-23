// The user's own browser: a live view, its settings, and what can be brought over.
import { showBring } from "./bring.js";
import { field, segments, select, toggle } from "./controls.js";
import { $, api, attempt, button, h, icon, keep, recall, remember, toast } from "./dom.js";
import { Showing } from "./show.js";
import { watchButton } from "./watch.js";
import { LiveView } from "./windows.js";

const TABS = [["", "Live", "monitor"], ["settings", "Settings", "settings"], ["bring", "Bring over", "puzzle"]];

const LOOK_MS = 4000;

let view = null;
let shown = null;
let looking = 0; // the timer that asks for new passkeys
let busy = false; // a task uses the browser
let showing = null; // the user shows a task
let wanted = false; // to begin with that as soon as the window is there

export function showBrowser(tab, main) {
  if (tab === "show") {
    wanted = true;
    return void location.replace("#/browser");
  }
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
  if (view && looking) api("DELETE", "passkeys").then(tellPasskeys).catch(() => {});
  clearInterval(looking);
  looking = 0;
  showing?.close();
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
  busy = Boolean(session);
  view.locked = busy && session.status !== "paused" && session.status !== "waiting";
  const task = session && (session.parent || session.id);
  if (wanted) {
    wanted = false;
    if (busy) toast(new Error("A task uses this browser at the moment. Show it when that is done."));
    else begin();
  }
  keep($("browser-controls"), [task, session?.title, Boolean(showing)], () => (showing ? [] : [
    h("span", { className: "hint", id: "browser-hint" }, ...(session ? ["In use by ", h("a", { href: `#/task/${task}` }, session.title)] : ["Sign in to sites here, and tasks can use them."])),
    session ? null : button("circle-dot", "Show it once", { className: "chip", title: "Do a task here, and Flow makes a routine of it", onclick: begin }),
    session ? null : passkeySwitch(),
    session ? null : watchButton("main", view.root),
    view.pasteButton(),
  ]));
}

function begin() {
  showing ||= new Showing("main", $("browser-desk"), view.root, () => { showing = null; if (view) showLive(null); });
  showLive(null);
}

// -- passkeys -----------------------------------------------------------------------------

function tellPasskeys({ new: made }) {
  for (const login of made) toast(`Passkey for ${login.site} saved`, "user-key");
}

/** While it is on, sites in this window can make and ask for passkeys. */
function passkeySwitch() {
  const node = h("button", { type: "button", className: "chip", "aria-pressed": "false", title: "Sites can make a passkey for Flow here, and ask for those that are saved" }, icon("user-key"), "Passkeys");
  const show = (on) => { node.setAttribute("aria-pressed", String(on)); node.classList.toggle("on", on); };
  const look = async (method) => {
    if (busy || !view) return;
    const state = await api(method, "passkeys");
    tellPasskeys(state);
    show(state.on);
    return state.on;
  };
  const start = async () => {
    if (!await look("PUT")) return;
    clearInterval(looking);
    // A task may have had the browser in between, and then it is off.
    looking = setInterval(() => look("GET").then((on) => { if (on === false) return look("PUT"); }).catch(() => {}), LOOK_MS);
  };
  node.onclick = attempt(async () => {
    const on = node.getAttribute("aria-pressed") !== "true";
    remember("flow-passkeys", on);
    if (on) {
      await start();
      return toast("Now add a passkey in the settings of your account on a site.", "user-key");
    }
    clearInterval(looking);
    looking = 0;
    await look("DELETE");
  });
  if (recall("flow-passkeys", false)) start().catch(() => {});
  return node;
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
