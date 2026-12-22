// The start page: say what to do, in how many browsers, and go.
import { $, api, attempt, autosize, h, toast } from "./dom.js";
import { card, reconcile, refreshPhotos } from "./tasks.js";

const IDEAS = [
  ["Compare the cheapest server with 4 GB of memory at Hetzner, DigitalOcean, OVHcloud and Scaleway. Put price, CPU and traffic in a table.", 4],
  ["Find the latest release of Django, FastAPI, Flask, Starlette and Litestar, and sum up what is new in each.", 5],
  ["Collect today's top 30 Hacker News stories with points and links in a CSV file.", 1],
  ["Go through my GitHub notifications and list the ones that need an answer from me.", 1, true],
];
const LAST = "flow-choices";

let settings = { active: "", models: [] };
let files = [];
let maximum = 1;
let wanted = 1; // how many browsers the user chose, even if there is no room for them now
let fit = () => {};

const remembered = () => { try { return JSON.parse(localStorage.getItem(LAST)) || {}; } catch { return {}; } };
function remember() {
  try { localStorage.setItem(LAST, JSON.stringify({ browsers: wanted, logins: $("logins").value })); } catch { /* private mode */ }
}

// -- how many browsers --------------------------------------------------------------------

function showFleet() {
  const chosen = Math.min(wanted, maximum);
  if ($("panes").children.length !== maximum) {
    $("panes").replaceChildren(...Array.from({ length: maximum }, (_, index) => h("label", { className: "pane", title: index ? `${index + 1} browsers` : "1 browser" },
      h("input", { type: "radio", name: "browsers", value: index + 1, "aria-label": index ? `${index + 1} browsers` : "1 browser", onchange: () => { wanted = index + 1; showFleet(); remember(); } }))));
  }
  $("panes").children[chosen - 1].firstChild.checked = true;
  $("fleet-count").textContent = chosen === 1 ? "1 browser" : `${chosen} browsers`;
  $("fleet-hint").textContent = chosen === 1 ? "Works step by step. Add browsers for tasks with several parts." : `Splits the task and works on up to ${chosen} parts at the same time.`;
}

// -- files --------------------------------------------------------------------------------

function showAttached() {
  $("attached").hidden = !files.length;
  $("attached").replaceChildren(...files.map((file) => h("li", {}, file.name,
    h("button", { type: "button", "aria-label": `Remove ${file.name}`, onclick: () => { files = files.filter((f) => f !== file); showAttached(); } }, "×"))));
}

function attach(list) {
  files.push(...list);
  showAttached();
}

/** Put the files into the workspace, without replacing others of the same name. */
async function upload() {
  if (!files.length) return "";
  const taken = new Set((await api("GET", "files")).map((file) => file.path));
  const names = [];
  for (const file of files) {
    const [, stem, ending] = /^(.*?)(\.[^.]*)?$/s.exec(file.name);
    let name = file.name;
    for (let n = 2; taken.has(name); n++) name = `${stem} (${n})${ending || ""}`;
    taken.add(name);
    await api("PUT", `files/${encodeURIComponent(name)}`, file);
    names.push(name);
  }
  return `\n\nAttached files, in /workspace: ${names.join(", ")}`;
}

// -- the form -----------------------------------------------------------------------------

const start = attempt(async () => {
  const text = $("task").value.trim();
  if (!settings.models.length) return void (location.hash = "#/models");
  if (!text) return $("task").focus();
  $("start").disabled = true;
  try {
    const attached = await upload();
    const session = await api("POST", "sessions", {
      browsers: Math.min(wanted, maximum), logins: Boolean($("logins").value), approve: $("ask-first").checked, model: $("model").value,
    });
    await api("POST", `sessions/${session.id}/message`, { text: text + attached });
    $("task").value = "";
    files = [];
    showAttached();
    fit();
    location.hash = `#/task/${session.id}`;
  } finally { $("start").disabled = false; }
});

export function homeKnows({ models, active, sandbox }) {
  settings = { models, active };
  maximum = sandbox?.max_browsers || 1;
  showFleet();
  $("model").replaceChildren(
    ...models.map((model) => h("option", { value: model.id, selected: model.id === active }, model.label)),
    h("option", { value: "+", selected: !models.length }, models.length ? "Add a model…" : "Choose a model…"));
  $("start").textContent = models.length ? "Start" : "Set up a model";
  $("no-model").hidden = models.length > 0;
}

/** The latest list of tasks. */
export function homeShows(tasks) {
  const busy = tasks.filter((task) => task.status !== "idle");
  const past = tasks.filter((task) => task.status === "idle" && task.started).slice(0, 6);
  $("now").hidden = !busy.length;
  $("recent").hidden = !past.length;
  $("ideas").hidden = busy.length > 0 || past.length > 3; // by then everybody knows what this is
  reconcile($("now-list"), busy, (task) => task.id, card);
  reconcile($("recent-list"), past, (task) => task.id, card);
  refreshPhotos($("now-list"));
}

export function initHome(activated) {
  const area = $("task"), last = remembered();
  fit = autosize(area);
  wanted = last.browsers || 1;
  if (last.logins === "") $("logins").value = "";
  $("logins").addEventListener("change", remember);
  $("ask").addEventListener("submit", (event) => { event.preventDefault(); start(); });
  area.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) { event.preventDefault(); start(); }
  });
  $("model").addEventListener("change", attempt(async () => {
    if ($("model").value !== "+") return activated(await api("POST", `models/${$("model").value}/activate`));
    $("model").value = settings.active || "+";
    location.hash = "#/models";
  }));

  $("attach").addEventListener("click", () => $("attach-input").click());
  $("attach-input").addEventListener("change", (event) => { attach(event.target.files); event.target.value = ""; });
  const form = $("ask");
  for (const type of ["dragenter", "dragover"]) form.addEventListener(type, (event) => { event.preventDefault(); form.classList.add("drop"); });
  for (const type of ["dragleave", "drop"]) form.addEventListener(type, (event) => { event.preventDefault(); form.classList.remove("drop"); });
  form.addEventListener("drop", (event) => attach(event.dataTransfer.files));
  area.addEventListener("paste", (event) => {
    if (event.clipboardData.files.length) { event.preventDefault(); attach(event.clipboardData.files); }
  });

  $("ideas").replaceChildren(...IDEAS.map(([idea, browsers, logins]) => h("button", { type: "button", onclick: () => {
    area.value = idea;
    wanted = browsers;
    if (logins) $("logins").value = "yes";
    showFleet();
    if (browsers > maximum) toast(`This machine has room for ${maximum} at a time. The other parts wait for their turn.`);
    fit();
    area.focus();
  } }, h("span", {}, idea), h("small", {}, browsers > 1 ? `${browsers} browsers` : logins ? "With your logins" : "1 browser"))));
}
