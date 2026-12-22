// Entry point: wires the views together.
import { Conversation } from "./chat.js";
import { $, api, attempt, autosize, h, toast } from "./dom.js";
import { initFiles, showFiles } from "./files.js";
import { pasteButton, setLocked, startLiveView } from "./live.js";
import { initSettings, openSettings } from "./settings.js";

const IDEAS = [
  "Summarize the page that is open right now",
  "Find three well-reviewed e-readers under €150 and compare them in a table",
  "Collect the titles and links of today's top 30 Hacker News stories into a CSV file",
];
const STATES = { idle: "Ready", running: "The agent is working", waiting: "Waiting for you", paused: "You have the controls" };

let settings = { active: "", models: [] };
let sandbox = null;
let conversation = null;
let status = "idle";
let pausing = false;

// -- tabs ---------------------------------------------------------------------------------

function show(name) {
  for (const tab of document.querySelectorAll("[role=tab]")) {
    const selected = tab.id === `tab-${name}`;
    tab.setAttribute("aria-selected", selected);
    tab.tabIndex = selected ? 0 : -1;
    $(tab.getAttribute("aria-controls")).hidden = !selected;
  }
  if (name === "files") showFiles();
}
for (const tab of document.querySelectorAll("[role=tab]")) {
  tab.addEventListener("click", () => show(tab.id.slice(4)));
  tab.addEventListener("keydown", (event) => {
    const step = { ArrowRight: 1, ArrowLeft: -1 }[event.key];
    if (!step) return;
    const tabs = [...document.querySelectorAll("[role=tab]")];
    const next = tabs[(tabs.indexOf(tab) + step + tabs.length) % tabs.length];
    show(next.id.slice(4));
    next.focus();
  });
}

// -- status -------------------------------------------------------------------------------

function onStatus(value) {
  const finished = status !== "idle" && value === "idle";
  status = value;
  if (value !== "running") pausing = false;
  setLocked(value === "running");
  const busy = value !== "idle";
  $("stop").hidden = !busy;
  $("send").textContent = value === "waiting" ? "Reply" : "Send";
  $("message").placeholder = busy ? "Add something for the agent" : "What should I do in the browser?";

  const controls = [h("span", { className: `state ${value}` }, pausing ? "Finishing this step…" : STATES[value])];
  if (value !== "running") controls.push(pasteButton());
  if (value === "running") {
    controls.push(h("button", { className: "outline", disabled: pausing, onclick: attempt(takeOver) }, "Take over"));
  }
  if (value === "paused") {
    controls.push(h("button", { className: "primary", onclick: attempt(() => conversation.post("resume")) }, "Hand back"));
  }
  $("controls").replaceChildren(...controls);
  if (finished) {
    if (!$("view-files").hidden) showFiles();
    refreshHistory();
  }
}

async function takeOver() {
  pausing = true;
  await conversation.post("pause");
  if (status === "running") onStatus("running");
}

// -- sessions -----------------------------------------------------------------------------

function welcome() {
  conversation?.close();
  conversation = null;
  history.replaceState(null, "", location.pathname);
  $("history-button").textContent = "New task";
  $("approve").checked = false;
  $("meter").textContent = "";
  $("cells").replaceChildren(h("p", { className: "empty" }, "Every task has its own Python session. It starts with your first message."));
  const ready = settings.models.length > 0;
  $("log").replaceChildren(h("div", { className: "welcome" },
    h("h2", {}, ready ? "What should I do in the browser?" : "Choose a model to begin"),
    h("p", {}, ready
      ? "You can watch every step on the left and take over at any time. Logins stay in this browser."
      : "Flow runs on this machine and works with any model: local ones through Ollama, LM Studio, llama.cpp or vLLM, or a cloud provider."),
    ready
      ? h("div", { className: "ideas" }, IDEAS.map((idea) => h("button", { onclick: () => { $("message").value = idea; $("message").focus(); fit(); } }, idea)))
      : h("div", {}, h("button", { className: "primary", onclick: () => openSettings(settings) }, "Set up a model"))));
  if (sandbox && !sandbox.chrome_sandbox) {
    $("log").append(h("p", { className: "notice" }, "This host does not allow Chrome's own sandbox, so only the container separates pages from the system. See docs/security.md."));
  }
  onStatus("idle");
}

function open(session) {
  conversation?.close();
  history.replaceState(null, "", `#${session.id}`);
  $("history-button").textContent = session.title;
  $("approve").checked = session.approve;
  conversation = new Conversation(session.id, onStatus);
}

let sessions = [];
const refreshHistory = attempt(async () => {
  sessions = await api("GET", "sessions");
  const current = sessions.find((s) => s.id === conversation?.id);
  if (current) $("history-button").textContent = current.title;
  $("history").replaceChildren(...(sessions.length ? sessions.map((session) => h("div", { className: "item" },
    h("button", { role: "menuitem", className: `quiet ${session.id === conversation?.id ? "current" : ""}`, onclick: () => { toggleHistory(false); open(session); } }, session.title),
    h("button", {
      className: "quiet", "aria-label": `Delete ${session.title}`,
      onclick: attempt(async () => {
        await api("DELETE", `sessions/${session.id}`);
        if (session.id === conversation?.id) welcome();
        refreshHistory();
      }),
    }, "Delete"))) : [h("p", {}, "No tasks yet.")]));
});

function toggleHistory(visible = $("history").hidden) {
  $("history").hidden = !visible;
  $("history-button").setAttribute("aria-expanded", visible);
  if (visible) refreshHistory();
}
$("history-button").addEventListener("click", () => toggleHistory());
document.addEventListener("click", (event) => {
  if (!event.target.closest("#history, #history-button") && event.target.isConnected) toggleHistory(false);
});
document.addEventListener("keydown", (event) => { if (event.key === "Escape") toggleHistory(false); });
$("new-button").addEventListener("click", () => { welcome(); $("message").focus(); });
$("settings-button").addEventListener("click", () => openSettings(settings));

// -- composer -----------------------------------------------------------------------------

const fit = autosize($("message"));
const send = attempt(async () => {
  const text = $("message").value.trim();
  if (!text) return;
  if (!settings.models.length) return openSettings(settings);
  const fresh = !conversation;
  const session = fresh ? await api("POST", "sessions", { approve: $("approve").checked }) : null;
  if (fresh) open(session);
  await conversation.post("message", { text });
  $("message").value = "";
  fit();
  if (fresh) refreshHistory();
});
$("composer").addEventListener("submit", (event) => { event.preventDefault(); send(); });
$("message").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) { event.preventDefault(); send(); }
});
$("stop").addEventListener("click", attempt(() => conversation?.post("stop")));
$("approve").addEventListener("change", attempt(async () => {
  if (conversation) await api("PATCH", `sessions/${conversation.id}`, { approve: $("approve").checked });
}));

// -- REPL ---------------------------------------------------------------------------------

const input = $("repl-input");
const fitInput = autosize(input);
const run = attempt(async () => {
  const code = input.value;
  if (!code.trim()) return;
  if (!conversation) open(await api("POST", "sessions", {}));
  input.value = "";
  fitInput();
  $("repl-run").disabled = true;
  try { await conversation.post("run", { code }); }
  catch (error) { input.value = code; fitInput(); throw error; }
  finally { $("repl-run").disabled = false; }
});
$("repl-form").addEventListener("submit", (event) => { event.preventDefault(); run(); });
input.addEventListener("keydown", (event) => {
  // Like a Python prompt: Enter runs a single line, and ends a block after an empty line.
  if (event.key !== "Enter" || event.isComposing) return;
  const lines = input.value.split("\n");
  const block = lines.length > 1 || /[:\\([{,]\s*$/.test(input.value);
  if (event.ctrlKey || event.metaKey || (!event.shiftKey && (!block || !lines.at(-1).trim()))) { event.preventDefault(); run(); }
});

// -- start --------------------------------------------------------------------------------

initFiles();
initSettings((data) => {
  settings = { active: data.active, models: data.models };
  if (!conversation) welcome();
});

try {
  const state = await api("GET", "status");
  settings = { active: state.active, models: state.models };
  sandbox = state.sandbox;
  if (!sandbox) toast("The sandbox is not running. See ./flow logs.");
  await refreshHistory();
  const wanted = state.active_session || location.hash.slice(1);
  const session = sessions.find((s) => s.id === wanted);
  session ? open(session) : welcome();
  startLiveView(state.live_view).catch(toast);
} catch (error) {
  toast(error);
}
