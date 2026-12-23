// The start page: say what to do, in how many browsers, and go.
import { approvalPicker, loginsPicker, NOTIFY, sitesPicker } from "./choices.js";
import { field, picker, popover, select, toggle } from "./controls.js";
import { $, api, attempt, autosize, button, dropZone, h, icon, recall, remember, toast } from "./dom.js";
import { editExample, GAP, ownExample, readExamples } from "./examples.js";
import { scheduleFields, scheduleWords, zone } from "./schedule.js";
import { isTable } from "./rows.js";
import { servicesPicker } from "./services.js";
import { card, reconcile, refreshPhotos } from "./tasks.js";
import { microphone } from "./voice.js";
import { locale, plural, t } from "./words.js";

const IDEAS = [
  { icon: "tag", title: t("Watch a price"), text: t("Watch the price of [link to a product]. Tell me when it costs less than [amount]."), repeat: { time: "08:00" } },
  { icon: "house", title: t("Collect new listings"), text: t("Look on [link to your search] for new flats that fit: [what matters to you]. Give me title, price, size and link of each."), repeat: { time: "07:30" } },
  { icon: "scale", title: t("Compare offers"), text: t("Compare [product or service] at [four shops or providers]. Put price, delivery and conditions in a table, and say which one you would take."), browsers: 4 },
  { icon: "table-2", title: t("Fill in a spreadsheet"), text: t("Look up the [website, address and phone number] of this [company]."), browsers: 4, files: true },
  { icon: "receipt", title: t("Download invoices"), text: t("Sign in to [site] and download the invoice of last month. Save it as a PDF, named after the date and the amount."), logins: true, repeat: { time: "09:00", day: 2 } },
  { icon: "newspaper", title: t("A morning briefing"), text: t("Read the front pages of [three news sites] and sum up the five most important stories, with links."), browsers: 3, repeat: { time: "07:00" } },
  { icon: "scan-search", title: t("Check my website"), text: t("Check the website [your address] with check_site(): broken links and pictures, errors, slow pages, and what does not work on a phone. Then read the pages for typos and unclear texts, add what you find to the report, and list the most important points. Report the problems, so that I hear about new ones."), repeat: { time: "06:00", days: [0] } },
  { icon: "flask-conical", title: t("Test a form or a sign-in"), text: t("Test my website [your address] like a visitor: [sign in and send the contact form]. After each step call check_site(step=…), with the problem if something does not work. Report the problems, so that I hear when something breaks."), logins: true, repeat: { every: 720 } },
  { icon: "book-open", title: t("Research a question"), text: t("Find out [your question]. Read at least five good sources, say where they disagree, and link them."), browsers: 3 },
  { icon: "inbox", title: t("Go through notifications"), text: t("Go through my [GitHub] notifications and list the ones that need an answer from me."), logins: true },
  { icon: "briefcase-business", title: t("Find a job"), text: t("Look on [job site] for [job title] jobs in [place] that are new since yesterday. Give me title, company, salary and link."), repeat: { time: "08:00", days: [0, 1, 2, 3, 4] } },
];
const LAST = "flow-choices";

const facts = ({ repeat, browsers, logins }) => {
  const text = [repeat ? scheduleWords(repeat) : null, browsers ? plural(browsers, "1 browser", "{0} browsers") : null, logins ? t("with your logins") : null].filter(Boolean).join(", ");
  return text[0].toUpperCase() + text.slice(1);
};

let settings = { active: "", models: [] };
let files = [];
let maximum = 1;
let apart = false; // whether tasks without logins have a folder of their own
let wanted = 1; // how many browsers the user chose, even if there is no room for them now
let repeat = null; // a schedule, or null for a task that is done once
let notify = "changes";
let fit = () => {};
let model, logins, approve, sites, services, again, plan;
let own = []; // examples that the user has saved
let table = null; // the attached one, if there is just one: { columns, count }
let each = true; // whether to do the task for each of its rows
let wantedColumns = "";

const keepChoices = () => remember(LAST, { browsers: wanted, logins: logins.all, approve: approve.value, plan: plan.on });

// -- how many browsers --------------------------------------------------------------------

function showFleet() {
  const chosen = Math.min(wanted, maximum);
  if ($("panes").children.length !== maximum) {
    $("panes").replaceChildren(...Array.from({ length: maximum }, (_, index) => h("label", { className: "pane", title: plural(index + 1, "1 browser", "{0} browsers") },
      h("input", { type: "radio", name: "browsers", value: index + 1, "aria-label": plural(index + 1, "1 browser", "{0} browsers"), onchange: () => { wanted = index + 1; showFleet(); keepChoices(); } }))));
  }
  $("panes").children[chosen - 1].firstChild.checked = true;
  $("fleet-count").textContent = plural(chosen, "1 browser", "{0} browsers");
  if (table && each) $("fleet-hint").textContent = chosen === 1 ? t("does one row after the other. Add more to do several at once.") : t`do up to ${chosen} rows at the same time.`;
  else $("fleet-hint").textContent = chosen === 1 ? t("works step by step. Add more for tasks with several parts.") : t`split the task and work on up to ${chosen} parts at the same time.`;
}

// -- again and again ----------------------------------------------------------------------

function setRepeat(schedule) {
  repeat = schedule;
  again.lastChild.textContent = repeat ? scheduleWords(repeat) : t("Once");
  again.classList.toggle("on", Boolean(repeat));
  again.setAttribute("aria-label", t`Repeat: ${again.lastChild.textContent}`);
  settle();
}

/** Some choices exclude others. */
function settle() {
  const rows = Boolean(table && each);
  showFleet();
  again.hidden = rows;
  plan.hidden = rows || Boolean(repeat); // a routine starts when nobody is there
  $("start").firstChild.textContent = !settings.models.length ? t("Set up a model") : rows ? t`Start ${table.count} rows` : repeat ? t("Start routine") : t("Start");
}

function repeatChip() {
  again = button("repeat", t("Once"), { className: "chip", title: t("Repeat this") });
  popover(again, (close) => {
    const fields = scheduleFields(repeat || { time: "08:00" });
    const tell = select(NOTIFY, notify);
    return [
      field(t("Repeat this"), fields),
      field(t("Tell me"), tell),
      h("p", { className: "hint" }, t("The first time, the agent does the task and writes a script for it. After that the script runs by itself, without a model.")),
      h("footer", {},
        repeat ? h("button", { type: "button", className: "quiet", onclick: () => { setRepeat(null); close(); } }, t("Do it once")) : null,
        h("button", { type: "button", className: "primary", onclick: () => { notify = tell.value; setRepeat(fields.value); close(); } }, t("Repeat"))),
    ];
  }, { className: "menu form" });
}

// -- plan first ---------------------------------------------------------------------------

function planChip(on) {
  const root = button("list-checks", t("Plan first"), { className: "chip plan-first", title: t("Flow shows you its plan, and starts when you agree"), onclick: () => { root.on = !root.on; keepChoices(); } });
  Object.defineProperty(root, "on", { get: () => root.classList.contains("on"), set: (next) => { root.classList.toggle("on", next); root.setAttribute("aria-pressed", String(next)); } });
  root.on = on;
  return root;
}

// -- files --------------------------------------------------------------------------------

function showAttached() {
  $("attached").hidden = !files.length;
  $("attached").replaceChildren(...files.map((file) => h("li", {}, icon("file"), file.name,
    button("x", t`Remove ${file.name}`, { bare: true, onclick: () => { files = files.filter((f) => f !== file); showAttached(); } }))));
  lookInside();
}

/** If one table is attached, offer to do the task for each of its rows. `head` says whether its
 *  first row has the names of the columns. Flow guesses that otherwise. */
const lookInside = attempt(async (head = "") => {
  const only = files.length === 1 && isTable(files[0].name) ? files[0] : null;
  if (only && only === table?.of && !head) return;
  if (!head) table = null;
  showEach();
  if (!only || only.size > 30 * 1024 * 1024) return;
  const found = await api("POST", `rows/look?name=${encodeURIComponent(only.name)}&head=${head}`, only);
  if (files[0] !== only || files.length !== 1 || (found.count < 2 && !head)) return;
  table = { ...found, of: only };
  each = true;
  setRepeat(null);
  showEach();
});

function showEach() {
  $("each").hidden = !table;
  if (table) {
    const columns = h("input", { value: wantedColumns, placeholder: t("Website, Phone"), oninput: () => { wantedColumns = columns.value; } });
    const more = field(t("Columns to fill in"), columns, t("Leave this empty and Flow chooses them."));
    const names = table.columns.slice(0, 6).join(", ") + (table.columns.length > 6 ? "…" : "");
    const turn = toggle(t("Do this for each row"), each, (on) => { each = on; more.hidden = head.hidden = !on; settle(); },
      table.cut ? t`${table.count.toLocaleString(locale)} rows, the first of a longer table: ${names}` : plural(table.count, "1 row: {1}", "{0} rows: {1}", names));
    const head = toggle(t("The first row has the names of the columns"), table.head, (on) => lookInside(on ? "yes" : "no"));
    more.hidden = head.hidden = !each;
    $("each").replaceChildren(turn, head, more);
  }
  settle();
}

function attach(list) {
  files.push(...list);
  showAttached();
}

/** Put the files into the workspace, without replacing others of the same name. */
async function upload() {
  if (!files.length) return { names: [] };
  const taken = new Set((await api("GET", "files")).map((file) => file.path));
  const folder = apart && !logins.value ? "without-logins/" : "";
  const names = [];
  for (const file of files) {
    const [, stem, ending] = /^(.*?)(\.[^.]*)?$/s.exec(file.name);
    let name = file.name;
    for (let n = 2; taken.has(folder + name); n++) name = `${stem} (${n})${ending || ""}`;
    taken.add(folder + name);
    await api("PUT", `files/${folder}${encodeURIComponent(name)}`, file);
    names.push(name);
  }
  return { names, folder };
}

// -- the form -----------------------------------------------------------------------------

/** Select the next thing that is still to be filled in. */
function nextGap(from = 0) {
  const area = $("task"), gaps = [...area.value.matchAll(GAP)];
  const found = gaps.find((gap) => gap.index >= from) || gaps[0];
  if (!found) return false;
  area.focus();
  area.setSelectionRange(found.index, found.index + found[0].length);
  return true;
}

const start = attempt(async () => {
  const text = $("task").value.trim();
  if (!settings.models.length) return void (location.hash = "#/settings/models");
  if (!text) return $("task").focus();
  if ([...IDEAS, ...own].some((idea) => (idea.text.match(GAP) || []).some((gap) => text.includes(gap))) && nextGap()) return toast(new Error(t("Fill in the part in brackets first.")));
  $("start").disabled = true;
  try {
    const { names, folder } = await upload();
    const rows = table && each;
    const task = names.length && !rows ? t`${text}\n\nAttached files, in the working directory: ${names.join(", ")}` : text;
    const choices = { browsers: Math.min(wanted, maximum), ...logins.choices, ...approve.choices, ...sites.choices, ...services.choices, model: model.value };
    let next;
    if (rows) {
      const session = await api("POST", "rows", { ...choices, text, file: folder + names[0], columns: wantedColumns, head: table.head ? "yes" : "no" });
      next = `#/task/${session.id}`;
    } else if (repeat) {
      const routine = await api("POST", "routines", { ...choices, model: "", task, schedule: repeat, zone: zone(), notify });
      next = `#/routines/${routine.id}`;
    } else {
      const session = await api("POST", "sessions", { ...choices, plan: plan.on });
      await api("POST", `sessions/${session.id}/message`, { text: task });
      next = `#/task/${session.id}`;
    }
    $("task").value = "";
    files = [];
    wantedColumns = "";
    sites.choices = {};
    services.choices = {};
    approve.limit = "";
    setRepeat(null);
    showAttached();
    fit();
    location.hash = next;
  } finally { $("start").disabled = false; }
});

// -- examples -----------------------------------------------------------------------------

function use(idea) {
  $("task").value = idea.text;
  wanted = idea.browsers || 1;
  logins.value = Boolean(idea.logins);
  setRepeat(idea.repeat || null);
  showFleet();
  fit();
  $("page-home").scrollTo({ top: 0, behavior: "smooth" });
  if (!nextGap()) $("task").focus();
  if (idea.files && !files.length) toast(t("Attach your table with the paper clip. Flow does this for each row."), "paperclip");
}

const showIdeas = attempt(async () => {
  own = await api("GET", "examples");
  $("ideas").replaceChildren(...own.map((example) => ownExample(example, use, showIdeas)),
    ...IDEAS.map((idea) => h("button", { type: "button", onclick: () => use(idea) }, icon(idea.icon), h("span", {}, h("strong", {}, idea.title), h("small", {}, facts(idea))))));
});

/** Fill in the form with what another task had, to change it before the start. */
export function fillIn(task) {
  location.hash = "#/";
  $("task").value = task.text;
  wanted = task.browsers;
  logins.choices = task;
  approve.value = task.approve;
  approve.limit = task.spend;
  sites.choices = { sites: task.sites, use_sites: task.use_sites };
  services.choices = task;
  plan.on = Boolean(task.plan);
  if (task.model && settings.models.some((one) => one.id === task.model)) model.value = task.model;
  setRepeat(null);
  showFleet();
  requestAnimationFrame(() => { fit(); $("page-home").scrollTo({ top: 0 }); $("task").focus(); });
}

/** Fill in the form with the page that the extension has handed over. */
export const takePage = attempt(async (id) => {
  history.replaceState(null, "", "#/");
  const { url, title, text, task } = await api("GET", `handed/${id}`);
  const { hostname } = new URL(url), area = $("task");
  area.value = `${task}\n\n${title ? t`This is about the page that I am on, “${title}”: ${url}` : t`This is about the page that I am on: ${url}`}`;
  if (text) {
    area.value += `\n${t("What I see there is in the attached file.")}`;
    attach([new File([`${title}\n${url}\n\n${text}`], `${hostname.replace(/^www\./, "")}.md`, { type: "text/markdown" })]); // a .txt could be a table
  }
  setRepeat(null);
  fit();
  area.focus();
  area.setSelectionRange(task.length, task.length);
});

export function homeKnows({ models, active, sandbox }) {
  settings = { models, active };
  maximum = sandbox?.max_browsers || 1;
  apart = Boolean(sandbox?.own_folder);
  showFleet();
  const setUp = () => { model.value = settings.active; location.hash = "#/settings/models"; };
  model.setOptions([
    ...models.map((one) => ({ value: one.id, icon: one.provider === "ollama" || /host\.docker|\/\/ollama/.test(one.base_url) ? "cpu" : "cloud", label: one.label, hint: one.check ? t`Passed ${one.check.passed} of ${one.check.total} test tasks` : null })),
    ...(models.length ? [{ line: true }] : []),
    { value: "+", icon: "plus", label: models.length ? t("Add a model") : t("Choose a model"), run: setUp },
  ], active || "+");
  setRepeat(repeat);
  $("no-model").hidden = models.length > 0;
}

/** The latest list of tasks. */
export function homeShows(tasks) {
  const busy = tasks.filter((task) => task.status !== "idle");
  const past = tasks.filter((task) => task.status === "idle" && task.started).slice(0, 6);
  $("now").hidden = !busy.length;
  $("recent").hidden = !past.length;
  reconcile($("now-list"), busy, (task) => task.id, card);
  reconcile($("recent-list"), past, (task) => task.id, card);
  refreshPhotos($("now-list"));
}

export function initHome(activated) {
  const area = $("task"), last = recall(LAST, {});
  fit = autosize(area);
  wanted = last.browsers || 1;
  model = picker({ label: t("Model"), name: "cpu", options: [{ value: "+", label: t("Choose a model") }], value: "+",
    onchange: attempt(async (id) => activated(await api("POST", `models/${id}/activate`))) });
  logins = loginsPicker(last.logins ?? true, keepChoices);
  approve = approvalPicker(last.approve || "important", keepChoices, "");
  sites = sitesPicker();
  services = servicesPicker();
  repeatChip();
  plan = planChip(Boolean(last.plan));
  $("options").append(model, logins, approve, sites, services, again, plan);

  $("ask").addEventListener("submit", (event) => { event.preventDefault(); start(); });
  area.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) { event.preventDefault(); start(); }
    if (event.key === "Tab" && !event.shiftKey && nextGap(area.selectionEnd)) event.preventDefault();
  });
  $("attach").after(...microphone($("task")));
  $("attach").addEventListener("click", () => $("attach-input").click());
  $("attach-input").addEventListener("change", (event) => { attach(event.target.files); event.target.value = ""; });
  dropZone($("ask"), attach);
  area.addEventListener("paste", (event) => {
    if (event.clipboardData.files.length) { event.preventDefault(); attach(event.clipboardData.files); }
  });

  const chooser = h("input", { type: "file", accept: ".json,application/json", hidden: true, onchange: () => { readExamples(chooser.files[0], showIdeas); chooser.value = ""; } });
  $("starters-tools").replaceChildren(chooser,
    button("plus", t("Add your own"), { className: "quiet", onclick: () => editExample({ text: area.value.trim(), browsers: wanted, logins: Boolean(logins.value) }, showIdeas) }),
    button("upload", t("From a file"), { className: "quiet", title: t("Add an example that somebody gave you"), onclick: () => chooser.click() }));
  showIdeas();
  services.load();
}

/** The start page has been opened: something may have been connected in the meantime. */
export const homeOpens = () => services.load();

/** After an example was saved somewhere else. */
export const examplesChanged = () => showIdeas();
