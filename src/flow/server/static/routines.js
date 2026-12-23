// Routines: tasks that repeat, what they found, and when they run next.
import { APPROVALS, budgetField, limitField, moneyWords, NOTIFY, pickLogins, siteFields } from "./choices.js";
import { actions, blank, dialog, field, select, sure, toggle } from "./controls.js";
import { lineChart } from "./chart.js";
import { $, api, attempt, button, h, icon, keep, seconds, toast } from "./dom.js";
import { followers, scheduleFields, scheduleWords, soon, zone } from "./schedule.js";
import { editScript, outside } from "./script.js";
import { serviceFields, serviceNames } from "./services.js";
import { table, words } from "./tables.js";
import { ago } from "./tasks.js";
import { locale, plural, said, t } from "./words.js";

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
  if (routine.needs_you) return h("span", { className: "tag you" }, icon("hand"), t("Needs you"));
  if (routine.running) return h("span", { className: "tag accent" }, icon("loader-circle", "spin"), t("Running now"));
  if (!routine.enabled) return h("span", { className: "tag" }, t("Paused"));
  if (!routine.next_run) return null;
  return h("span", { title: new Date(routine.next_run * 1000).toLocaleString(locale) }, icon("clock"), t`Next ${soon(routine.next_run)}`);
}

// -- the list -----------------------------------------------------------------------------

function showList(routines) {
  keep($("routines"), [routines, Math.floor(Date.now() / 60000)], () => [
    h("header", { className: "page-head" }, h("h1", { id: "routines-title" }, t("Routines")), h("div", { className: "row" }, h("a", { className: "button outline", href: "#/today" }, icon("newspaper"), t("Today")), h("a", { className: "button outline", href: "#/browser/show", title: t("Do it once yourself, and Flow repeats it") }, icon("circle-dot"), t("Show it once")), h("a", { className: "button primary", href: "#/" }, icon("plus"), t("New routine")))),
    h("p", { className: "lead" }, t("Tasks that repeat. The agent does them once and writes a script. From then on the script runs by itself, in seconds and without a model. If a site changes, the agent repairs it.")),
    routines.length ? h("div", { className: "panel" }, routines.map(line)) : h("div", { className: "panel" }, blank("repeat", t("Nothing repeats yet"),
      t("Choose how often next to a new task, or open a finished one and turn it into a routine."), h("a", { className: "button outline", href: "#/" }, t("Start with an example")))),
  ]);
}

function line(routine) {
  const run = last(routine);
  const pause = toggle("", routine.enabled, attempt(async (on) => { await save(routine, { enabled: on }); again(); }));
  pause.input.setAttribute("aria-label", t`Run “${routine.title}” on its schedule`);
  return h("div", { className: `routine${routine.enabled ? "" : " off"}` },
    h("a", { href: `#/routines/${routine.id}` },
      h("strong", {}, routine.title),
      h("span", { className: "line" }, run ? said(run.summary) : t("Has not finished yet")),
      h("span", { className: "meta" }, h("span", {}, icon("repeat"), scheduleWords(routine.schedule, routine.zone)), when(routine), run ? h("span", {}, t`Last ${ago(run.finished)}`) : null)),
    routine.schedule ? pause : null);
}

// -- one routine --------------------------------------------------------------------------

const HOW = { script: t("by script"), agent: t("by the agent") };

function showOne(routine, changed) {
  const run = attempt(async () => { await api("POST", `routines/${routine.id}/run`); again(); });
  keep($("routines"), [routine, changed ? Date.now() : 0], () => {
    const menu = actions(button("ellipsis", t("More"), { bare: true }), () => [
      { icon: "pencil", label: t("Edit"), run: () => edit(routine) },
      { icon: routine.enabled ? "pause" : "play", label: routine.enabled ? t("Pause") : t("Resume"), run: attempt(async () => { await save(routine, { enabled: !routine.enabled }); again(); }) },
      { icon: "trash", label: t("Delete"), danger: true, run: attempt(async () => {
        if (!await sure(t("Delete this routine?"), t`“${routine.title}” and the results of all its runs will be gone.`, t("Delete"))) return;
        await api("DELETE", `routines/${routine.id}`);
        location.hash = "#/routines";
      }) },
    ]);
    const runs = routine.runs.toReversed(), newest = runs[0];
    return [
      h("a", { className: "back", href: "#/routines" }, icon("arrow-left"), t("Routines")),
      h("header", { className: "page-head" }, h("h1", { id: "routines-title" }, routine.title),
        h("div", { className: "row" },
          routine.running ? h("a", { className: "button outline", href: `#/task/${routine.running}` }, icon("eye"), t("Watch")) : h("button", { type: "button", className: "primary", onclick: run }, icon("play"), t("Run now")),
          menu)),
      routine.needs_you ? h("div", { className: "callout" }, icon("hand"), h("p", {}, t("This routine waits for an answer from you.")), h("a", { className: "button outline", href: `#/task/${routine.running}` }, t("Answer"))) : null,
      h("div", { className: "split" },
        h("div", {},
          h("section", { className: "block" }, h("h2", {}, t("Latest result")),
            routine.value !== null && routine.value !== undefined ? h("div", { className: "panel pad" }, table(routine.value))
              : newest?.outcome === "done" ? h("p", {}, h("a", { href: `#/task/${newest.session}` }, t("Read the answer of the last run")))
                : h("p", { className: "hint" }, routine.running ? (routine.script ? t("It runs for the first time.") : t("The agent is doing the task for the first time.")) : t("There is none yet."))),
          overTime(routine),
          h("section", { className: "block" }, h("h2", {}, t("Runs")),
            runs.length ? h("div", { className: "runs" }, runs.map((one) => h("a", { className: `run${one.changed ? " changed" : ""}${one.outcome !== "done" ? " failed" : ""}`, href: `#/task/${one.session}` },
              icon(one.outcome !== "done" ? "circle-x" : one.changed ? "bell-ring" : "circle-check"),
              h("span", { className: "said" }, said(one.summary)),
              h("small", {}, ago(one.finished)),
              h("span"), h("small", {}, `${seconds(Math.max(0, one.finished - one.started))}, ${HOW[one.how]}`), h("span"))))
              : h("p", { className: "hint" }, t("Every run will be listed here.")))),
        h("aside", {},
          h("section", { className: "block" }, h("h2", {}, t("How it runs")),
            h("dl", { className: "panel facts-list stacked" }, facts(routine).map(([name, value]) => h("div", {}, h("dt", {}, name), h("dd", {}, value)))),
            h("button", { type: "button", className: "outline", onclick: () => edit(routine) }, icon("pencil"), t("Edit"))),
          h("section", { className: "block" }, h("h2", {}, t("Script")),
            routine.script && !routine.services.length
              ? [h("p", { className: "hint" }, routine.versions.at(-1)?.by === "you" ? t("Changed by you. It runs in the sandbox, without a model.") : t("Written by the agent. It runs in the sandbox, without a model.")),
                h("button", { type: "button", className: "outline", onclick: () => editScript(routine, again) }, icon("file-code"), t("Open the script"))]
              : h("p", { className: "hint" }, routine.services.length ? t("The agent does this task itself each time, because a script cannot use your services.") : runs.length ? t("The agent does this task itself each time, because no script can, or because you want a new one.") : t("The agent writes one when it does the task for the first time."))),
          h("section", { className: "block" }, h("h2", {}, t("Start from outside")), outside(routine, again))),
      ),
    ];
  });
}

/** All results so far, as charts and as files. */
function overTime(routine) {
  const box = h("section", { className: "block" });
  box.hidden = true;
  if (routine.runs.length) attempt(async () => {
    const { results, since, charts } = await api("GET", `routines/${routine.id}/history`);
    if (results < 2) return;
    const file = (kind, name, picture) => h("a", { className: "button outline", href: `/api/routines/${routine.id}/history.${kind}`, download: "" }, icon(picture), name);
    const [first, ...more] = charts.map((chart) => h("div", {}, h("h3", {}, chart.field ? words(chart.field) : charts.length > 1 || chart.lines[0].name === "" ? t("Number of entries") : chart.lines[0].name), lineChart(chart)));
    box.hidden = false;
    box.replaceChildren(
      h("div", { className: "block-head" }, h("h2", {}, t("Over time")), h("div", { className: "row" }, file("csv", "CSV", "file-text"), file("xlsx", t("Excel"), "file-spreadsheet"))),
      h("p", { className: "hint" }, t`${results} results since ${new Date(since * 1000).toLocaleDateString(locale, { day: "numeric", month: "long", year: "numeric" })}. The files have all of them.`),
      first ? h("div", { className: "panel pad" }, first) : "",
      more.length ? h("details", {}, h("summary", { className: "hint" }, plural(more.length, "1 more chart", "{0} more charts"), icon("chevron-right", "small")), h("div", { className: "panel pad" }, more)) : "");
  })();
  return box;
}

/** "press shop.test add to list" or "open bank.test" for people. */
function allowedWords(what) {
  const [kind, where, ...more] = what.split("\n"), last = more.at(-1)?.replaceAll("_", " ");
  if (kind === "fill") return t`your ${last} for ${where}`;
  if (kind === "use") return t`the tool “${last}”`;
  const [action, host, ...label] = what.split(" ");
  return action === "open" ? t`opening ${host}` : t`“${label.join(" ")}” on ${host}`;
}

const capital = (text) => text && text[0].toUpperCase() + text.slice(1);

function facts(routine) {
  const next = followers(routine.id);
  return [
    [t("When"), scheduleWords(routine.schedule, routine.zone)],
    [t("Next"), !routine.enabled ? t("Paused") : capital(soon(routine.next_run)) || (routine.schedule?.after ? t("When the other one is done") : t("When you start it"))],
    next.length ? [t("Then starts"), next.map((one, i) => h("span", {}, i ? ", " : "", h("a", { href: `#/routines/${one.id}` }, one.title)))] : null,
    [t("Tells you"), NOTIFY.find(([key]) => key === routine.notify)[1]],
    [t("Task"), routine.task],
    [t("Logins"), !routine.logins ? t("None") : routine.login_sites.join(", ") || t("Yours")],
    routine.services.length ? [t("Uses"), serviceNames(routine.services)] : null,
    routine.sites.length ? [t("Opens only"), routine.sites.join(", ")] : null,
    routine.use_sites.length ? [t("Sends only from"), routine.use_sites.join(", ")] : null,
    [t("Asks you"), APPROVALS.find(({ value }) => value === routine.approve).label],
    routine.spend ? [t("Spends at most"), t`${moneyWords(routine.spend)} each time`] : null,
    routine.allowed.length ? [t("Needs no question"), routine.allowed.map(allowedWords).join(", ")] : null,
  ].filter(Boolean);
}

// -- changing and making them -------------------------------------------------------------

function edit(routine) {
  dialog(t("Edit routine"), (close) => {
    const title = h("input", { value: routine.title, required: true });
    const task = h("textarea", { rows: 4, value: routine.task, required: true });
    const schedule = scheduleFields(routine.schedule, () => {}, routine.id);
    const notify = select(NOTIFY, routine.notify);
    const approve = select(APPROVALS.map((one) => [one.value, one.label]), routine.approve);
    let some = routine.login_sites;
    const which = h("button", { type: "button", className: "outline", onclick: attempt(async () => { some = await pickLogins(some) || some; tell(); }) });
    const logins = toggle(t("May use your logins"), routine.logins, () => tell());
    const tell = () => { which.textContent = some.length ? t`Only for ${some.join(", ")}` : t("Only for some sites…"); which.hidden = !logins.input.checked; };
    tell();
    const sites = siteFields(routine), { root: limit, field: limitLine } = limitField(routine.spend);
    const budget = budgetField(routine.budget), services = serviceFields(routine.services);
    const forget = toggle(t("Ask again about what I have allowed"), false, null, routine.allowed.map(allowedWords).join(", "));
    return h("form", { className: "fields", onsubmit: attempt(async (event) => {
      event.preventDefault();
      const changes = { title: title.value, schedule: schedule.value, zone: zone(), notify: notify.value, approve: approve.value, logins: logins.input.checked, login_sites: some, spend: limit.value, budget: budget.value, services: services.read(), ...sites.read() };
      if (forget.input.checked) changes.allowed = [];
      if (task.value.trim() !== routine.task) changes.task = task.value;
      await save(routine, changes);
      close();
      again();
    }) },
      field(t("Name"), title, null, "wide"),
      field(t("Task"), task, routine.script ? t("If you change this, the agent writes a new script the next time.") : null, "wide"),
      field(t("When"), schedule, null, "wide"),
      field(t("Tell me"), notify), field(t("Ask me"), approve),
      h("div", { className: "wide" }, logins, which), services.root,
      ...sites.fields, limitLine,
      field(t("Each run may cost"), budget, t("In US dollars, for the model. Empty: the usual limit from the settings."), "wide"),
      routine.allowed.length ? h("div", { className: "wide" }, forget) : null,
      h("footer", { className: "wide" }, h("button", { type: "button", className: "outline", onclick: close }, t("Cancel")), h("button", { className: "primary" }, t("Save"))));
  });
}

/** Turn a finished task into a routine. */
export function makeRoutine(task, repeat = { time: "08:00" }) {
  dialog(t("Make this a routine"), (close) => {
    const title = h("input", { value: task.title, required: true });
    const schedule = scheduleFields(repeat);
    const notify = select(NOTIFY, "changes");
    return h("form", { className: "fields", onsubmit: attempt(async (event) => {
      event.preventDefault();
      const routine = await api("POST", "routines", { session: task.id, title: title.value, schedule: schedule.value, zone: zone(), notify: notify.value });
      close();
      toast(`${t`“${routine.title}” is a routine now.`}${task.services.length ? "" : ` ${t("The agent writes its script.")}`}`, "repeat");
    }) },
      field(t("Name"), title, null, "wide"),
      field(t("When"), schedule, null, "wide"),
      field(t("Tell me"), notify, null, "wide"),
      h("p", { className: "hint wide" }, task.services.length ? t("The agent does each run itself, because a script cannot use your services.") : t("The agent now writes a script from what it has just done, and tries it. You can watch it here.")),
      h("footer", { className: "wide" }, h("button", { type: "button", className: "outline", onclick: close }, t("Cancel")), h("button", { className: "primary" }, t("Make routine"))));
  });
}
