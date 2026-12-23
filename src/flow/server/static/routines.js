// Routines: tasks that repeat, what they found, and when they run next.
import { APPROVALS, budgetField, limitField, moneyWords, NOTIFY, pickLogins, siteFields } from "./choices.js";
import { actions, blank, dialog, field, select, sure, toggle } from "./controls.js";
import { $, api, attempt, button, copy, h, icon, keep, seconds, toast } from "./dom.js";
import { markdown } from "./markdown.js";
import { scheduleFields, scheduleWords, soon, zone } from "./schedule.js";
import { ago } from "./tasks.js";

let shown = null; // the id of the routine that is open, "" for the list, null for neither

const last = (routine) => routine.runs.at(-1);
const save = (routine, changes) => api("PATCH", `routines/${routine.id}`, changes);

export function leaveRoutines() { shown = null; }

/** The page for a routine, or for all of them. `known` is the latest list. */
export const showRoutines = attempt(async (id, known) => {
  const changed = id !== shown;
  shown = id;
  if (!id) return showList(known || await api("GET", "routines"));
  try {
    const routine = await api("GET", `routines/${id}`);
    if (shown === id) showOne(routine, changed);
  } catch (error) {
    if (shown === id) location.hash = "#/routines";
    throw error;
  }
});

const again = () => dispatchEvent(new Event("flow-changed")); // app.js asks for the latest list

function when(routine) {
  if (routine.needs_you) return h("span", { className: "tag you" }, icon("hand"), "Needs you");
  if (routine.running) return h("span", { className: "tag accent" }, icon("loader-circle", "spin"), "Running now");
  if (!routine.enabled) return h("span", { className: "tag" }, "Paused");
  if (!routine.schedule) return null;
  return h("span", { title: new Date(routine.next_run * 1000).toLocaleString() }, icon("clock"), `Next ${soon(routine.next_run)}`);
}

// -- the list -----------------------------------------------------------------------------

function showList(routines) {
  keep($("routines"), [routines, Math.floor(Date.now() / 60000)], () => [
    h("header", { className: "page-head" }, h("h1", { id: "routines-title" }, "Routines"), h("div", { className: "row" }, h("a", { className: "button primary", href: "#/" }, icon("plus"), "New routine"))),
    h("p", { className: "lead" }, "Tasks that repeat. The agent does them once and writes a script. From then on the script runs by itself, in seconds and without a model. If a site changes, the agent repairs it."),
    routines.length ? h("div", { className: "panel" }, routines.map(line)) : h("div", { className: "panel" }, blank("repeat", "Nothing repeats yet",
      "Choose how often next to a new task, or open a finished one and turn it into a routine.", h("a", { className: "button outline", href: "#/" }, "Start with an example"))),
  ]);
}

function line(routine) {
  const run = last(routine);
  const pause = toggle("", routine.enabled, attempt(async (on) => { await save(routine, { enabled: on }); again(); }));
  pause.input.setAttribute("aria-label", `Run “${routine.title}” on its schedule`);
  return h("div", { className: `routine${routine.enabled ? "" : " off"}` },
    h("a", { href: `#/routines/${routine.id}` },
      h("strong", {}, routine.title),
      h("span", { className: "line" }, run ? run.summary : "Has not finished yet"),
      h("span", { className: "meta" }, h("span", {}, icon("repeat"), scheduleWords(routine.schedule, routine.zone)), when(routine), run ? h("span", {}, `Last ${ago(run.finished)}`) : null)),
    routine.schedule ? pause : null);
}

// -- one routine --------------------------------------------------------------------------

const HOW = { script: "by script", agent: "by the agent" };

function showOne(routine, changed) {
  const run = attempt(async () => { await api("POST", `routines/${routine.id}/run`); again(); });
  keep($("routines"), [routine, changed ? Date.now() : 0], () => {
    const menu = actions(button("ellipsis", "More", { bare: true }), () => [
      { icon: "pencil", label: "Edit", run: () => edit(routine) },
      { icon: routine.enabled ? "pause" : "play", label: routine.enabled ? "Pause" : "Resume", run: attempt(async () => { await save(routine, { enabled: !routine.enabled }); again(); }) },
      { icon: "trash", label: "Delete", danger: true, run: attempt(async () => {
        if (!await sure("Delete this routine?", `“${routine.title}” and the results of all its runs will be gone.`, "Delete")) return;
        await api("DELETE", `routines/${routine.id}`);
        location.hash = "#/routines";
      }) },
    ]);
    const runs = routine.runs.toReversed(), newest = runs[0];
    return [
      h("a", { className: "back", href: "#/routines" }, icon("arrow-left"), "Routines"),
      h("header", { className: "page-head" }, h("h1", { id: "routines-title" }, routine.title),
        h("div", { className: "row" },
          routine.running ? h("a", { className: "button outline", href: `#/task/${routine.running}` }, icon("eye"), "Watch") : h("button", { type: "button", className: "primary", onclick: run }, icon("play"), "Run now"),
          menu)),
      routine.needs_you ? h("div", { className: "callout" }, icon("hand"), h("p", {}, "This routine waits for an answer from you."), h("a", { className: "button outline", href: `#/task/${routine.running}` }, "Answer")) : null,
      h("div", { className: "split" },
        h("div", {},
          h("section", { className: "block" }, h("h2", {}, "Latest result"),
            routine.value !== null && routine.value !== undefined ? h("div", { className: "panel pad" }, table(routine.value))
              : newest?.outcome === "done" ? h("p", {}, h("a", { href: `#/task/${newest.session}` }, "Read the answer of the last run"))
                : h("p", { className: "hint" }, routine.running ? "The agent is doing the task for the first time." : "There is none yet.")),
          h("section", { className: "block" }, h("h2", {}, "Runs"),
            runs.length ? h("div", { className: "runs" }, runs.map((one) => h("a", { className: `run${one.changed ? " changed" : ""}${one.outcome !== "done" ? " failed" : ""}`, href: `#/task/${one.session}` },
              icon(one.outcome !== "done" ? "circle-x" : one.changed ? "bell-ring" : "circle-check"),
              h("span", { className: "said" }, one.summary),
              h("small", {}, ago(one.finished)),
              h("span"), h("small", {}, `${seconds(Math.max(0, one.finished - one.started))}, ${HOW[one.how]}`), h("span"))))
              : h("p", { className: "hint" }, "Every run will be listed here."))),
        h("aside", {},
          h("section", { className: "block" }, h("h2", {}, "How it runs"),
            h("dl", { className: "panel facts-list stacked" }, facts(routine).map(([name, value]) => h("div", {}, h("dt", {}, name), h("dd", {}, value)))),
            h("button", { type: "button", className: "outline", onclick: () => edit(routine) }, icon("pencil"), "Edit")),
          h("section", { className: "block" }, h("h2", {}, "Script"),
            routine.script
              ? [h("p", { className: "hint" }, "Written by the agent. It runs in the sandbox, without a model."),
                h("details", {}, h("summary", { className: "hint" }, "Show the code"), h("div", { className: "snippet" }, h("pre", {}, routine.script), button("copy", "Copy", { bare: true, onclick: () => copy(routine.script) })))]
              : h("p", { className: "hint" }, runs.length ? "The agent does this task itself each time, because no script can." : "The agent writes one when it does the task for the first time."))),
      ),
    ];
  });
}

/** "press shop.test add to list" or "open bank.test" for people. */
function allowedWords(what) {
  const [action, host, ...label] = what.split(" ");
  return action === "open" ? `opening ${host}` : `“${label.join(" ")}” on ${host}`;
}

const capital = (text) => text && text[0].toUpperCase() + text.slice(1);

function facts(routine) {
  return [
    ["When", scheduleWords(routine.schedule, routine.zone)],
    ["Next", !routine.enabled ? "Paused" : capital(soon(routine.next_run)) || "When you start it"],
    ["Tells you", NOTIFY.find(([key]) => key === routine.notify)[1]],
    ["Task", routine.task],
    ["Logins", !routine.logins ? "None" : routine.login_sites.join(", ") || "Yours"],
    routine.sites.length ? ["Opens only", routine.sites.join(", ")] : null,
    routine.use_sites.length ? ["Sends only from", routine.use_sites.join(", ")] : null,
    ["Asks you", APPROVALS.find(({ value }) => value === routine.approve).label],
    routine.spend ? ["Spends at most", `${moneyWords(routine.spend)} each time`] : null,
    routine.allowed.length ? ["Needs no question", routine.allowed.map(allowedWords).join(", ")] : null,
  ].filter(Boolean);
}

/** A result as a table, a list or a text. */
const words = (name) => name.replace(/_+/g, " ").trim() || name; // release_date
export function table(value) {
  const rows = Array.isArray(value) ? value : null;
  const cell = (item) => {
    const text = item === null || item === undefined ? "" : typeof item === "object" ? JSON.stringify(item) : String(item);
    return /^https?:\/\/\S+$/.test(text) ? h("a", { href: text, target: "_blank", rel: "noreferrer" }, text.replace(/^https?:\/\/(www\.)?/, "").slice(0, 50)) : text;
  };
  if (rows?.length && rows.every((row) => row && typeof row === "object" && !Array.isArray(row))) {
    const names = [...new Set(rows.flatMap(Object.keys))];
    return h("div", { className: "md" }, h("div", { className: "scroll" }, h("table", {},
      h("thead", {}, h("tr", {}, names.map((name) => h("th", {}, words(name))))),
      h("tbody", {}, rows.slice(0, 100).map((row) => h("tr", {}, names.map((name) => h("td", {}, cell(row[name])))))))),
      rows.length > 100 ? h("p", { className: "hint" }, `and ${rows.length - 100} more`) : null);
  }
  if (rows) return rows.length ? h("div", { className: "md" }, h("ul", {}, rows.slice(0, 100).map((row) => h("li", {}, cell(row))))) : h("p", { className: "hint" }, "Nothing found.");
  if (value && typeof value === "object") return h("div", { className: "md" }, h("table", {}, h("tbody", {}, Object.entries(value).map(([name, item]) => h("tr", {}, h("th", {}, words(name)), h("td", {}, cell(item)))))));
  return markdown(String(value));
}

// -- changing and making them -------------------------------------------------------------

function edit(routine) {
  dialog("Edit routine", (close) => {
    const title = h("input", { value: routine.title, required: true });
    const task = h("textarea", { rows: 4, value: routine.task, required: true });
    const schedule = scheduleFields(routine.schedule);
    const notify = select(NOTIFY, routine.notify);
    const approve = select(APPROVALS.map((one) => [one.value, one.label]), routine.approve);
    let some = routine.login_sites;
    const which = h("button", { type: "button", className: "outline", onclick: attempt(async () => { some = await pickLogins(some) || some; tell(); }) });
    const logins = toggle("May use your logins", routine.logins, () => tell());
    const tell = () => { which.textContent = some.length ? `Only for ${some.join(", ")}` : "Only for some sites…"; which.hidden = !logins.input.checked; };
    tell();
    const sites = siteFields(routine), { root: limit, field: limitLine } = limitField(routine.spend);
    const budget = budgetField(routine.budget);
    const forget = toggle("Ask again about what I have allowed", false, null, routine.allowed.map(allowedWords).join(", "));
    return h("form", { className: "fields", onsubmit: attempt(async (event) => {
      event.preventDefault();
      const changes = { title: title.value, schedule: schedule.value, zone: zone(), notify: notify.value, approve: approve.value, logins: logins.input.checked, login_sites: some, spend: limit.value, budget: budget.value, ...sites.read() };
      if (forget.input.checked) changes.allowed = [];
      if (task.value.trim() !== routine.task) changes.task = task.value;
      await save(routine, changes);
      close();
      again();
    }) },
      field("Name", title, null, "wide"),
      field("Task", task, routine.script ? "If you change this, the agent writes a new script the next time." : null, "wide"),
      field("When", schedule, null, "wide"),
      field("Tell me", notify), field("Ask me", approve),
      h("div", { className: "wide" }, logins, which),
      ...sites.fields, limitLine,
      field("Each run may cost", budget, "In US dollars, for the model. Empty: the usual limit from the settings.", "wide"),
      routine.allowed.length ? h("div", { className: "wide" }, forget) : null,
      h("footer", { className: "wide" }, h("button", { type: "button", className: "outline", onclick: close }, "Cancel"), h("button", { className: "primary" }, "Save")));
  });
}

/** Turn a finished task into a routine. */
export function makeRoutine(task) {
  dialog("Make this a routine", (close) => {
    const title = h("input", { value: task.title, required: true });
    const schedule = scheduleFields({ time: "08:00" });
    const notify = select(NOTIFY, "changes");
    return h("form", { className: "fields", onsubmit: attempt(async (event) => {
      event.preventDefault();
      const routine = await api("POST", "routines", { session: task.id, title: title.value, schedule: schedule.value, zone: zone(), notify: notify.value });
      close();
      toast(`“${routine.title}” is a routine now. The agent writes its script.`, "repeat");
    }) },
      field("Name", title, null, "wide"),
      field("When", schedule, null, "wide"),
      field("Tell me", notify, null, "wide"),
      h("p", { className: "hint wide" }, "The agent now writes a script from what it has just done, and tries it. You can watch it here."),
      h("footer", { className: "wide" }, h("button", { type: "button", className: "outline", onclick: close }, "Cancel"), h("button", { className: "primary" }, "Make routine")));
  });
}
