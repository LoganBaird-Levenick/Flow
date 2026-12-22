// Entry point: which page is shown, and what all of them need to know.
import { $, api, attempt, h, toast } from "./dom.js";
import { initFiles, showFiles } from "./files.js";
import { homeKnows, homeShows, initHome } from "./home.js";
import { initModels, showModels } from "./models.js";
import { initTask, leaveTask, showTask } from "./task.js";
import { elapsed, reconcile, refreshPhotos, row } from "./tasks.js";
import { LiveView, liveViewIs } from "./windows.js";

const PAGES = { "": "home", tasks: "tasks", browser: "browser", files: "files", models: "models", task: "task" };

let state = { active: "", models: [], sandbox: null };
let tasks = [];
let shown = ""; // the page
let current = ""; // the task on the task page
let atWork = null; // the ids of tasks that were at work the last time

// -- pages --------------------------------------------------------------------------------

function navigate() {
  const [, name = "", id = "", part = ""] = location.hash.split("/");
  const next = PAGES[name] || "home";
  const moved = next !== shown;
  shown = next;
  current = next === "task" ? id : "";
  for (const page of document.querySelectorAll("main > .page")) page.hidden = page.id !== `page-${next}`;
  for (const link of document.querySelectorAll(".rail [data-page]")) {
    if (link.dataset.page === next || (next === "task" && link.dataset.page === "tasks")) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  if (next === "task") showTask(id, part); else leaveTask();
  if (next === "files") showFiles();
  if (next === "models" && moved) { showModels(state); learn(); }
  if (next !== "browser") closeBrowser();
  if (next === "home" && matchMedia("(pointer: fine)").matches) $("task").focus({ preventScroll: true }); // no keyboard on phones
  refresh();
}

// -- the list of tasks --------------------------------------------------------------------

let timer = 0;
async function refresh() {
  clearTimeout(timer);
  try {
    tasks = await api("GET", "sessions");
    if (shown === "browser") await showBrowser();
    showTasks();
  } catch { /* the server restarts, or the network is gone: try again below */ }
  clearTimeout(timer);
  timer = setTimeout(refresh, tasks.some((task) => task.status !== "idle") ? 2500 : 8000);
}

function showTasks() {
  const busy = tasks.filter((task) => task.status !== "idle");
  const waiting = tasks.filter((task) => task.pending);
  $("count").hidden = !busy.length;
  $("count").textContent = busy.length;
  $("count").classList.toggle("you", waiting.length > 0);
  $("count").setAttribute("aria-label", waiting.length ? `${busy.length} at work, ${waiting.length} waiting for you` : `${busy.length} at work`);

  // Say so if something is over that is not on the screen.
  if (atWork) {
    for (const task of tasks) if (atWork.has(task.id) && task.status === "idle" && (task.id !== current || document.hidden) && task.outcome !== "stopped") announce(task);
  }
  atWork = new Set(busy.map((task) => task.id));
  const here = tasks.find((task) => task.id === current);
  document.title = `${waiting.length ? "● Needs you: " : ""}${(waiting[0] || here)?.title || "Flow"}${waiting.length || here ? " · Flow" : ""}`;

  if (shown === "home") homeShows(tasks);
  if (shown === "tasks") {
    const words = $("search").value.toLowerCase().split(/\s+/).filter(Boolean);
    const found = tasks.filter((task) => words.every((word) => `${task.title} ${task.answer}`.toLowerCase().includes(word)));
    reconcile($("task-list"), found, (task) => task.id, (task, old) => row(task, refresh, old));
    refreshPhotos($("task-list"));
    if (!found.length) $("task-list").append(h("p", { className: "empty" }, tasks.length ? "No task matches." : "No tasks yet. ", tasks.length ? null : h("a", { href: "#/" }, "Start one")));
  }
}

function announce(task) {
  const node = h("a", { className: "toast", href: `#/task/${task.id}`, onclick: () => node.remove() },
    h("strong", {}, task.outcome === "done" ? "Done" : "Did not finish"), ` ${task.title}`);
  $("toasts").append(node);
  setTimeout(() => node.remove(), 12000);
}

setInterval(() => {
  for (const clock of document.querySelectorAll("time.clock")) if (clock.session) clock.textContent = elapsed(clock.session);
}, 1000);

// -- the user's own browser ---------------------------------------------------------------

let view = null;

async function showBrowser() {
  const { main_browser: { session } } = await api("GET", "status");
  if (shown !== "browser") return;
  if (!view) {
    view = new LiveView("main");
    $("browser-desk").replaceChildren(view.root);
  }
  view.locked = Boolean(session) && session.status !== "paused" && session.status !== "waiting";
  const task = session && (session.parent || session.id);
  $("browser-hint").replaceChildren(...(session
    ? ["A task is using it: ", h("a", { href: `#/task/${task}` }, session.title)]
    : ["Sign in to sites here. Tasks can then use these logins, if you let them."]));
  if (!$("browser-controls").children.length) $("browser-controls").append(view.pasteButton());
}

function closeBrowser() {
  view?.close();
  view = null;
  $("browser-controls").replaceChildren();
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
  know({ active: status.active, models: status.models, sandbox: status.sandbox });
  if (!status.sandbox) toast("The sandbox is not running. See ./flow logs.");
});

initFiles();
initTask();
initHome(know);
initModels(know);
$("search").addEventListener("input", showTasks);
await learn();
addEventListener("hashchange", navigate);
document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });
navigate();
