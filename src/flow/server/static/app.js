// Entry point: which page is shown, and what all of them need to know.
import { leaveBrowser, showBrowser } from "./browser.js";
import { picker } from "./controls.js";
import { initDevices, notify } from "./devices.js";
import { $, api, attempt, h, icon, keep, placeIcons, toast, who } from "./dom.js";
import { initFiles, showFiles } from "./files.js";
import { homeKnows, homeOpens, homeShows, initHome, takePage } from "./home.js";
import { showLogins } from "./logins.js";
import { initModels } from "./models.js";
import { openPalette } from "./palette.js";
import { peopleAre } from "./people.js";
import { leaveRoutines, showRoutines } from "./routines.js";
import { routinesAre } from "./schedule.js";
import { showSettings } from "./settings.js";
import { initTask, leaveTask, showTask } from "./task.js";
import { elapsed, plain, reconcile, refreshPhotos, row, stateOf } from "./tasks.js";
import { leaveToday, showToday } from "./today.js";
import { liveViewIs } from "./windows.js";
import { LANGUAGES, chooseLanguage, lang, said, t, translatePage } from "./words.js";

const PAGES = new Set(["home", "tasks", "routines", "today", "browser", "logins", "files", "settings", "task"]);

let state = { active: "", models: [], sandbox: null };
let tasks = [];
let routines = null; // as soon as they are needed or something repeats
let shown = ""; // the page
let current = ""; // the task on the task page
let atWork = null; // the ids of tasks that were at work the last time
const asked = new Set(); // questions that the user has been told about

// -- pages --------------------------------------------------------------------------------

const place = () => {
  const [, name = "", id = "", part = ""] = location.hash.split("/");
  if (name === "models") return ["settings", "models", ""]; // where it was at first
  if (name === "from") return ["home", id, name]; // from the extension
  return [PAGES.has(name) ? name : "home", id, part];
};

function navigate() {
  const [next, id, part] = place(), moved = next !== shown;
  shown = next;
  current = next === "task" ? id : "";
  document.body.classList.remove("menu-open");
  for (const page of document.querySelectorAll("main > .page")) page.hidden = page.id !== `page-${next}`;
  for (const link of document.querySelectorAll(".sidebar [data-page]")) {
    if (link.dataset.page === (next === "today" ? "routines" : next)) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  if (next === "task") showTask(id, part); else leaveTask();
  if (next === "routines") showRoutines(id, routines); else leaveRoutines();
  if (next === "today") showToday(id); else leaveToday();
  if (next !== "browser") leaveBrowser();
  if (next === "files") showFiles();
  if (next === "logins") showLogins();
  if (part === "from") takePage(id);
  if (next === "home" && moved) homeOpens(); // something may have been connected in the meantime
  if (next === "settings") { showSettings(id, state); if (moved) learn(); }
  if (next === "home" && matchMedia("(pointer: fine)").matches) $("task").focus({ preventScroll: true }); // no keyboard on phones
  showLatest();
  refresh();
}

// -- the list of tasks --------------------------------------------------------------------

let timer = 0;
async function refresh() {
  clearTimeout(timer);
  try {
    [tasks, routines] = await Promise.all([api("GET", "sessions"), api("GET", "routines")]);
    routinesAre(routines);
    const [page, id] = place();
    if (page === "browser") {
      const { main_browser: main } = await api("GET", "status");
      if (shown === "browser") showBrowser(place()[1], main);
    }
    if (page === "routines") showRoutines(id, routines);
    if (page === "today" && shown === "today") showToday(id);
    showTasks();
  } catch { /* the server restarts, or the network is gone: try again below */ }
  clearTimeout(timer);
  timer = setTimeout(refresh, tasks.some((task) => task.status !== "idle") || routines?.some((routine) => routine.running) ? 2500 : 8000);
}

function setCount(node, number, waiting, words) {
  node.hidden = !number;
  node.textContent = number;
  node.classList.toggle("you", waiting > 0);
  node.setAttribute("aria-label", waiting ? t`${words}, ${waiting} waiting for you` : words);
}

function showTasks() {
  const busy = tasks.filter((task) => task.status !== "idle");
  const waiting = tasks.filter((task) => task.pending);
  setCount($("count"), busy.length, waiting.length, t`${busy.length} at work`);
  const calls = routines.filter((routine) => routine.needs_you).length, runs = routines.filter((routine) => routine.running).length;
  setCount($("routine-count"), runs, calls, t`${runs} running`);

  // Say so if something is over, or waits, that is not on the screen.
  const away = (task) => task.id !== current || document.hidden;
  if (atWork) {
    for (const task of tasks) if (atWork.has(task.id) && task.status === "idle" && away(task) && task.outcome !== "stopped") announce(task, task.outcome === "done" ? t("Done") : t("Did not finish"), task.answer || said(task.trouble));
  }
  for (const task of waiting) {
    if (asked.has(task.pending.id)) continue;
    asked.add(task.pending.id);
    if (atWork && away(task)) announce(task, t("Needs you"), said(task.pending.question) || t("It wants to run some code."));
  }
  atWork = new Set(busy.map((task) => task.id));
  const here = tasks.find((task) => task.id === current);
  document.title = waiting.length ? t`${t`● Needs you: ${waiting[0].title}`} · Flow` : here ? t`${here.title} · Flow` : t("Flow");

  showLatest();
  if (shown === "home") homeShows(tasks);
  if (shown === "tasks") {
    const words = $("search").value.toLowerCase().split(/\s+/).filter(Boolean);
    const found = tasks.filter((task) => words.every((word) => `${task.title} ${task.answer}`.toLowerCase().includes(word)));
    reconcile($("task-list"), found, (task) => task.id, (task, old) => row(task, refresh, old));
    refreshPhotos($("task-list"));
    if (!found.length) $("task-list").append(h("p", { className: "empty" }, tasks.length ? t("No task matches.") : t`No tasks yet. ${h("a", { href: "#/" }, t("Start one"))}`));
  }
}

/** The latest tasks, in the sidebar. */
function showLatest() {
  const latest = tasks.slice(0, 12).map((task) => [task.id, task.title, ...stateOf(task), task.id === current]);
  keep($("latest"), latest, () => (latest.length ? [h("h2", {}, t("Latest")), ...latest.map(([id, title, kind, words, here]) => h("a", { href: `#/task/${id}`, title: `${title} (${words})`, "aria-current": here ? "page" : null },
    h("i", { className: `dot ${kind}` }), h("span", {}, title)))] : []));
}

const LOOK = { [t("Done")]: "circle-check", [t("Needs you")]: "hand" };

function announce(task, words, text) {
  const href = `#/task/${task.id}`;
  notify(`${words}: ${task.title}`, plain(text).slice(0, 200), href);
  const node = h("a", { className: "toast", href, onclick: () => node.remove() }, icon(LOOK[words] || "circle-x"), h("span", {}, h("strong", {}, words), ` ${task.title}`));
  $("toasts").append(node);
  setTimeout(() => node.remove(), 12000);
}

setInterval(() => {
  for (const clock of document.querySelectorAll("time.clock")) if (clock.session) clock.textContent = elapsed(clock.session);
}, 1000);

// -- the frame ----------------------------------------------------------------------------

function initFrame() {
  translatePage();
  placeIcons();
  const root = document.documentElement, mac = /Mac|iPhone|iPad/.test(navigator.platform);
  const store = (name, value) => { try { value ? localStorage.setItem(name, value) : localStorage.removeItem(name); } catch { /* private mode */ } };

  const theme = picker({ label: t("Theme"), value: root.dataset.theme || "", className: "bare", options: [
    { value: "", icon: "monitor", label: t("Like the system") }, { value: "light", icon: "sun", label: t("Light") }, { value: "dark", icon: "moon", label: t("Dark") },
  ], onchange: (value) => { if (value) root.dataset.theme = value; else delete root.dataset.theme; store("flow-theme", value); } });
  theme.id = "theme";
  $("theme").replaceWith(theme);
  $("language").replaceWith(picker({ label: t("Language"), value: lang, className: "bare", options: Object.entries(LANGUAGES).map(([value, label]) => ({ value, icon: "languages", label })), onchange: chooseLanguage }));

  $("fold").addEventListener("click", () => {
    const narrow = root.dataset.sidebar !== "narrow";
    if (narrow) root.dataset.sidebar = "narrow"; else delete root.dataset.sidebar;
    $("fold").title = narrow ? t("Unfold the sidebar") : t("Fold the sidebar");
    $("fold").setAttribute("aria-label", $("fold").title);
    store("flow-sidebar", narrow ? "narrow" : "");
  });
  $("open-menu").addEventListener("click", () => document.body.classList.toggle("menu-open"));
  $("veil").addEventListener("click", () => document.body.classList.remove("menu-open"));

  const find = () => { document.body.classList.remove("menu-open"); openPalette(tasks); };
  $("find-key").textContent = mac ? "⌘K" : t("Ctrl K");
  $("find").addEventListener("click", find);
  addEventListener("keydown", (event) => {
    if (event.key.toLowerCase() === "k" && (mac ? event.metaKey : event.ctrlKey) && !event.shiftKey && !event.altKey) { event.preventDefault(); find(); }
    if (event.key === "Escape") document.body.classList.remove("menu-open");
  });
}

// -- start --------------------------------------------------------------------------------

function know(data) {
  state = { ...state, ...data };
  homeKnows(state);
}

/** Ask the server for models and the state of the sandbox. */
const learn = attempt(async () => {
  const status = await api("GET", "status");
  liveViewIs(status.live_view);
  peopleAre(status);
  const { main_browser: _, ...rest } = status;
  know(rest);
  if (status.language !== lang) api("PUT", "language", { language: lang });
  if (!status.sandbox) toast(new Error(t("The sandbox is not running. See ./flow logs.")));
});

/** Sites are to see the same language and time zone as in the user's own browser, from the first start on. */
async function matchBrowser() {
  if (!who.first || !state.sandbox) return;
  try {
    const { matched, languages, timezone } = await api("GET", "browser/settings");
    if (matched || languages.length || timezone) return;
    await api("PUT", "browser/settings", { matched: true, languages: [...navigator.languages], timezone: Intl.DateTimeFormat().resolvedOptions().timeZone });
  } catch { /* the settings can still be chosen by hand */ }
}

initFrame();
initDevices();
initFiles();
initTask();
initHome(know);
initModels(know);
$("search").addEventListener("input", showTasks);
await learn();
matchBrowser();
addEventListener("hashchange", navigate);
addEventListener("flow-changed", refresh); // the lists
addEventListener("flow-learn", learn); // models and the state of the sandbox
document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });
navigate();
