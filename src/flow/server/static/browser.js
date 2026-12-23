// The user's own browser: a live view, its settings, and what can be brought over.
import { showBring } from "./bring.js";
import { field, segments, select, toggle } from "./controls.js";
import { $, api, attempt, button, h, icon, keep, recall, remember, toast } from "./dom.js";
import { Showing } from "./show.js";
import { watchButton } from "./watch.js";
import { LiveView } from "./windows.js";
import { locale, t } from "./words.js";

const TABS = [["", t("Live"), "monitor"], ["settings", t("Settings"), "settings"], ["bring", t("Bring over"), "puzzle"]];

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
    if (busy) toast(new Error(t("A task uses this browser at the moment. Show it when that is done.")));
    else begin();
  }
  keep($("browser-controls"), [task, session?.title, Boolean(showing)], () => (showing ? [] : [
    h("span", { className: "hint", id: "browser-hint" }, session ? t`In use by ${h("a", { href: `#/task/${task}` }, session.title)}` : t("Sign in to sites here, and tasks can use them.")),
    session ? null : button("circle-dot", t("Show it once"), { className: "chip", title: t("Do a task here, and Flow makes a routine of it"), onclick: begin }),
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
  for (const login of made) toast(t`Passkey for ${login.site} saved`, "user-key");
}

/** While it is on, sites in this window can make and ask for passkeys. */
function passkeySwitch() {
  const node = h("button", { type: "button", className: "chip", "aria-pressed": "false", title: t("Sites can make a passkey for Flow here, and ask for those that are saved") }, icon("user-key"), t("Passkeys"));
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
      return toast(t("Now add a passkey in the settings of your account on a site."), "user-key");
    }
    clearInterval(looking);
    looking = 0;
    await look("DELETE");
  });
  if (recall("flow-passkeys", false)) start().catch(() => {});
  return node;
}

// -- settings -----------------------------------------------------------------------------

const language = (code) => { try { return new Intl.DisplayNames([locale], { type: "language" }).of(code); } catch { return code; } };

const showSettings = attempt(async () => {
  const box = $("browser-setup");
  const now = await api("GET", "browser/settings");
  if (shown !== "settings") return;
  const zones = Intl.supportedValuesOf?.("timeZone") || [];
  const mine = { languages: [...navigator.languages], timezone: Intl.DateTimeFormat().resolvedOptions().timeZone, theme: matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light" };

  const languages = h("input", { value: now.languages.join(", "), placeholder: t("English"), spellcheck: false });
  const named = h("span", { className: "hint" });
  const name = () => { named.textContent = languages.value.split(/[\s,;]+/).filter(Boolean).map(language).join(", ") || t("In the order in which you prefer them, such as de, en"); };
  languages.addEventListener("input", name);
  name();
  const timezone = h("input", { value: now.timezone, placeholder: t("That of the server"), list: "zones", spellcheck: false });
  const theme = segments(t("Theme of sites"), [["", t("Default")], ["light", t("Light"), "sun"], ["dark", t("Dark"), "moon"]], now.theme);
  const zoom = select([75, 80, 90, 100, 110, 125, 150, 175, 200].concat([now.zoom]).filter((n, i, all) => all.indexOf(n) === i).sort((a, b) => a - b).map((n) => [n, `${n}%`]), now.zoom);
  const search = select(now.search_engines.map((engine) => [engine, engine]), now.search);
  const start = h("input", { value: now.start_page, placeholder: t("An empty page"), spellcheck: false });
  const bar = toggle(t("Show the bookmarks bar"), now.bookmark_bar);
  const third = toggle(t("Block third-party cookies"), now.block_third_party_cookies, null, t("Fewer sites can follow you. Some sign-ins with another account stop working."));
  const ads = select([["flow", t("Those of the largest networks")], ["ublock", t("With uBlock Origin Lite, from the Chrome Web Store")], ["", t("No")]], now.block_ads ? now.ad_blocker : "");
  const pace = segments(t("How fast Flow opens pages"), [["careful", t("Careful")], ["normal", t("Normal")], ["off", t("No limit")]], now.pace);
  const forget = h("button", { type: "button", className: "outline", hidden: !now.passes.length, onclick: attempt(async () => {
    await api("DELETE", "browser/passes");
    toast(t("Forgotten"));
    showSettings();
  }) }, t("Forget them"));
  const collect = () => ({
    pace: pace.value, matched: true,
    languages: languages.value.split(/[\s,;]+/).filter(Boolean), timezone: timezone.value.trim(), theme: theme.value, zoom: Number(zoom.value),
    search: search.value, start_page: start.value.trim(), bookmark_bar: bar.input.checked, block_third_party_cookies: third.input.checked, block_ads: ads.value !== "", ad_blocker: ads.value || now.ad_blocker,
  });
  const save = attempt(async (values) => {
    await api("PUT", "browser/settings", values);
    toast(t("Saved for all browsers"));
    showSettings();
  });
  box.replaceChildren(h("form", { className: "column wide", onsubmit: (event) => { event.preventDefault(); save(collect()); } },
    h("p", { className: "lead" }, t("These hold for your browser and for every other one that Flow opens for a task.")),
    h("div", { className: "callout plain" }, icon("copy"), h("p", {}, h("strong", {}, t("Use the settings of this browser.")), ` ${mine.languages.slice(0, 3).map(language).join(", ")}, ${mine.timezone}, ${mine.theme === "dark" ? t("dark theme") : t("light theme")}.`),
      h("button", { type: "button", className: "outline", onclick: () => save(mine) }, t("Copy them"))),
    h("section", { className: "block" }, h("h2", {}, t("How sites see you")),
      h("div", { className: "panel pad fields" },
        field(t("Languages"), h("div", { className: "field" }, languages, named)),
        field(t("Time zone"), timezone), h("datalist", { id: "zones" }, zones.map((value) => h("option", { value }))),
        h("div", { className: "field wide" }, h("span", { className: "label" }, t("Theme of sites")), h("div", {}, theme)))),
    h("section", { className: "block" }, h("h2", {}, t("How it works for you")),
      h("div", { className: "panel pad fields" }, field(t("Search engine"), search), field(t("Zoom"), zoom), field(t("Start page"), start, null, "wide"), h("div", { className: "wide" }, bar), h("div", { className: "wide" }, third), field(t("Leave out ads and trackers"), ads, t("Pages are lighter, and less in them could mislead the agent."), "wide"))),
    h("section", { className: "block" }, h("h2", {}, t("Fewer blocks and CAPTCHAs")),
      h("div", { className: "panel pad fields" },
        h("div", { className: "field wide" }, h("span", { className: "label" }, t("How fast Flow opens pages")), h("div", {}, pace), h("span", { className: "hint" }, t("Counted for each website, over all browsers together. Whoever is too fast gets blocked. With no limit, Flow still waits when a website asks it to."))),
        h("div", { className: "field wide" }, h("span", { className: "label" }, t("Websites that have seen that you are a person")), h("span", { className: "hint" }, now.passes.length ? now.passes.join(", ") : t("None yet. When you solve a CAPTCHA, all browsers can use that for up to a month.")), h("div", {}, forget)))),
    h("div", { className: "row end" }, h("span", { className: "hint" }, t("Time zone, zoom and theme restart your browser. Its tabs stay.")), h("button", { className: "primary" }, t("Save")))));
});
