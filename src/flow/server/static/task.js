// One task: its browsers side by side, or one of them large, next to the conversation.
import { changeAndStart, saveAs, startAgain } from "./answer.js";
import { Conversation } from "./chat.js";
import { approvalPicker, moneyWords, siteWords } from "./choices.js";
import { actions, dialog, field, sure } from "./controls.js";
import { $, api, attempt, autosize, button, dollars, h, icon, keep, short } from "./dom.js";
import { editExample } from "./examples.js";
import { playFilm } from "./film.js";
import { examplesChanged } from "./home.js";
import { makeRoutine } from "./routines.js";
import { RowsView } from "./rows.js";
import { serviceNames } from "./services.js";
import { clock, describe, photo, plain, stateChip, stateOf } from "./tasks.js";
import { microphone } from "./voice.js";
import { watchButton } from "./watch.js";
import { LiveView, columns } from "./windows.js";
import { locale, said, t } from "./words.js";

const SHAPE = 1280 / 800;
const CAPTION = 30; // the height of a tile's caption, as in style.css
const GAP = 12;

/** What models have read, written and cost for a task. */
function costTag({ tokens, cost }) {
  const read = tokens.input || 0, written = tokens.output || 0;
  if (!read && !written) return null;
  const words = t`${read.toLocaleString(locale)} tokens read and ${written.toLocaleString(locale)} written by models.`;
  const unknown = tokens.unpriced ? t("Not all of it has a known price: enter it in the settings of the model.") : "";
  return h("span", { className: "tag cost", title: `${words} ${unknown}`.trim() }, icon(cost ? "coins" : "cpu", "small"), cost ? unknown ? t`${dollars(cost)} and more` : dollars(cost) : t`${short(read + written)} tokens`);
}

let page = null;
let approve = null;
let choose = () => {}; // shows one of the views

export function showTask(id, focus) {
  if (page?.id !== id) {
    page?.close();
    page = new TaskPage(id);
  }
  page.focus(focus);
}

export function leaveTask() {
  page?.close();
  page = null;
}

/** One browser: a live picture of it, or what it showed last. */
class Tile {
  constructor(view, session, task) {
    this.live = view.browser ? new LiveView(view.browser) : null;
    this.caption = h("figcaption");
    this.open = h("a", { className: "tile-open" });
    this.picture = this.live ? this.live.root : h("div", { className: "still" }, session.status === "idle" ? photo(view.session, Date.now()) : null, h("p", { className: "screen-note" }));
    this.root = h("figure", { className: "tile" }, this.caption, h("div", { className: "tile-body" }, this.picture, this.open));
    this.task = task;
  }

  update({ session, number, title, large, alone, note }) {
    this.root.classList.toggle("large", large);
    this.root.dataset.state = stateOf(session)[0];
    const doing = session.pending ? (session.pending.kind === "plan" ? t("Waits until you agree to its plan") : plain(said(session.pending.question)) || t("Waits for your answer"))
      : String(describe(session.step)) || (session.status === "running" ? t("Thinking") : "");
    keep(this.caption, [number, title, stateOf(session), doing, alone], () => [
      number ? h("span", { className: "number" }, number) : null,
      alone ? null : h("strong", {}, title),
      h("span", { className: "doing" }, session.status === "idle" ? (alone ? "" : stateOf(session)[1]) : doing || stateOf(session)[1]),
    ]);
    this.caption.hidden = alone && !doing;
    this.open.hidden = large;
    this.open.href = `#/task/${this.task}/${session.id}`;
    this.open.setAttribute("aria-label", t`Show the browser of “${title}”`);
    if (this.live) {
      this.live.locked = !large || ["running", "queued"].includes(session.status);
      this.live.quality = large ? 8 : 4;
    } else this.picture.lastChild.textContent = note;
  }

  close() {
    this.live?.close();
    this.root.remove();
  }
}

class TaskPage {
  constructor(id) {
    this.id = id;
    this.tiles = new Map();
    this.team = null;
    this.wanted = "";
    this.drafts = new Map();
    $("windows").replaceChildren();
    for (const slot of ["task-title", "task-state", "task-controls", "side-head", "asks"]) { $(slot).replaceChildren(); $(slot).key = null; }
    this.lead = new Conversation(id, (team) => { if (team) this.team = team; this.render(); });
    this.lead.rowChanged = (event) => this.rows?.put(event);
    this.attach(this.lead);
    $("tab-rows").hidden = true;
    $("tab-repl").hidden = false;
    $("rows").replaceChildren();
    if ($("tab-rows").ariaSelected === "true") choose($("tab-watch"));
    this.watcher = new ResizeObserver(() => this.arrange());
    this.watcher.observe($("windows"));
    api("GET", `sessions/${id}`).catch(() => { if (page === this) location.hash = "#/tasks"; });
  }

  close() {
    this.closed = true;
    this.watcher.disconnect();
    this.lead.close();
    this.helper?.close();
    for (const tile of this.tiles.values()) tile.close();
  }

  attach(conversation) {
    $("log-slot").append(conversation.log);
    $("cells-slot").append(conversation.cells);
  }

  focus(id) {
    if (id === this.wanted) return;
    this.drafts.set(this.wanted, $("message").value);
    this.wanted = id;
    $("message").value = this.drafts.get(id) || "";
    this.pausing = false;
    if (this.rows) choose($(id ? "tab-watch" : "tab-rows"));
    this.render();
  }

  /** A task for every row has its table instead of the notebook. */
  showRows(task) {
    if (!this.rows) {
      this.rows = new RowsView(this.id);
      $("rows").replaceChildren(this.rows.root);
      $("tab-rows").hidden = false;
      $("tab-repl").hidden = true;
      choose($(this.wanted ? "tab-watch" : "tab-rows"));
    }
    this.rows.update(task);
  }

  /** The session whose conversation is shown. */
  get shown() {
    return this.team.helpers.find((helper) => helper.id === this.wanted) || this.team.task;
  }

  get conversation() { return this.helper || this.lead; }

  /** The browsers to show: those that are open, or what they showed last. */
  views() {
    const { task, windows, helpers } = this.team;
    const views = windows.map(({ browser, session }) => ({ key: browser, browser, session }));
    const still = (session) => ({ key: `still-${session}`, session });
    if (this.wanted && !views.some((view) => view.session === this.wanted)) views.unshift(still(this.wanted));
    if (views.length) return views;
    const past = helpers.filter((helper) => helper.browser || helper.outcome).slice(0, 16);
    return past.length ? past.map((helper) => still(helper.id)) : [still(task.id)];
  }

  render() {
    if (!this.team || this.closed) return;
    const { task, helpers } = this.team, shown = this.shown;
    if (shown.status !== "running") this.pausing = false;
    if (task.rows) this.showRows(task);

    // The conversation
    const helper = shown === task ? "" : shown.id;
    if ((this.helper?.id || "") !== helper) {
      this.helper?.close();
      this.helper = helper ? new Conversation(helper, () => this.render(), false) : null;
      if (this.helper) this.attach(this.helper);
    }
    this.lead.show(!this.helper);

    // The browsers
    const views = this.views(), alone = views.length === 1 && !helpers.length;
    const sessions = new Map([task, ...helpers].map((session) => [session.id, session]));
    const large = alone ? views[0] : this.wanted && views.find((view) => view.session === this.wanted);
    for (const [key, tile] of this.tiles) if (!views.some((view) => view.key === key)) { tile.close(); this.tiles.delete(key); }
    for (const view of views) {
      const session = sessions.get(view.session) || task;
      const place = helpers.indexOf(session);
      let tile = this.tiles.get(view.key);
      if (!tile || (tile.place < 0 && place >= 0)) {
        // In the order of the plan. It stays there when another part gets this browser.
        tile ||= new Tile(view, session, this.id);
        tile.place = place;
        this.tiles.set(view.key, tile);
        const next = [...this.tiles.values()].filter((other) => other.place > place).sort((a, b) => a.place - b.place)[0];
        $("windows").insertBefore(tile.root, next ? next.root : null);
      }
      tile.update({
        session, number: task.rows ? session.row : place + 1, title: session === task ? t("Main agent") : session.title, large: view === large, alone,
        note: { queued: t("All browsers are in use. This starts as soon as one is free."), running: t("The browser opens in a moment."), waiting: session.pending?.kind === "plan" ? t("The browser opens when you agree to the plan.") : "" }[session.status] || t("This browser is closed. Your next message opens it again."),
      });
      if (!view.browser) tile.picture.classList.toggle("over", session.status === "idle");
    }
    $("windows").classList.toggle("focused", Boolean(large));
    this.arrange();

    this.renderBars(task, shown, views, Boolean(large));
    this.renderComposer(task, shown);
  }

  /** Give the browsers as much room as there is. */
  arrange() {
    const grid = $("windows"), width = grid.clientWidth, height = grid.clientHeight, count = this.tiles.size;
    if (!width) return;
    const set = (name, value) => grid.style.setProperty(name, value);
    if (!grid.classList.contains("focused")) {
      const { best, size } = columns(count, width, height, SHAPE, CAPTION, GAP);
      set("--columns", best);
      set("--size", `${Math.max(120, Math.floor(size))}px`);
      return;
    }
    const others = count - 1;
    const small = others ? Math.min(168, Math.max(72, (width - GAP * (others - 1)) / others)) : 0;
    const strip = others ? small / SHAPE + CAPTION + GAP : 0;
    set("--columns", Math.max(1, others));
    set("--small", `${Math.floor(small)}px`);
    set("--size", `${Math.max(200, Math.floor(Math.min(width, (height - strip - CAPTION) * SHAPE)))}px`);
  }

  renderBars(task, shown, views, large) {
    const { windows, helpers } = this.team;
    keep($("task-title"), [task.title], () => task.title);
    $("task-title").title = task.title;
    const open = windows.length;
    keep($("task-state"), [stateOf(shown), this.pausing, task.browsers, open, large, task.sites, task.use_sites, serviceNames(task.services), task.spent, task.tokens, task.cost], () => [
      this.pausing ? h("span", { className: "state live" }, t("Finishing this step…")) : stateChip(shown),
      task.browsers > 1 && open && !large ? h("span", { className: "hint" }, t`${open} of ${task.browsers} browsers open`) : null,
      task.sites.length ? h("span", { className: "tag", title: t`Opens only: ${task.sites.join(", ")}` }, icon("lock", "small"), siteWords(task.sites)) : null,
      task.services.length ? h("span", { className: "tag", title: t`It may use ${serviceNames(task.services)}` }, icon("plug", "small"), serviceNames(task.services)) : null,
      task.use_sites.length ? h("span", { className: "tag", title: t`Fills in and sends only on: ${task.use_sites.join(", ")}` }, icon("mouse-pointer-click", "small"), siteWords(task.use_sites)) : null,
      costTag(task),
      ...Object.entries(task.spent).map(([currency, amount]) => h("span", { className: "tag", title: task.spend ? t`Spent, of at most ${moneyWords(task.spend)}` : t("Spent in this task") }, icon("wallet", "small"), moneyWords(`${amount} ${currency}`))),
    ]);

    const own = views.find((view) => view.session === shown.id);
    const live = own?.browser && large ? this.tiles.get(own.key).live : null;
    const post = (action) => attempt(() => api("POST", `sessions/${shown.id}/${action}`));
    keep($("task-controls"), [shown.id, shown.status, shown.outcome, shown.started, shown.finished, this.pausing, Boolean(live), large, helpers.length, task.routine], () => {
      const working = shown.status === "running";
      return [
        shown.started ? clock(shown) : null,
        live && !working && shown.status !== "queued" ? watchButton(own.browser, live.root) : null,
        live && !working && shown.status !== "queued" ? live.pasteButton() : null,
        live && working ? button("hand", t("Take over"), { className: "outline", disabled: this.pausing, onclick: attempt(async () => {
          this.pausing = true;
          this.render();
          await api("POST", `sessions/${shown.id}/pause`);
        }) }) : null,
        shown.status === "paused" ? button("play", t("Hand back"), { className: "primary", onclick: post("resume") }) : null,
        shown.status !== "idle" ? button("square", shown === task ? t("Stop") : t("Stop this part"), { className: "danger", onclick: post("stop") }) : null,
        large && helpers.length ? h("a", { className: "button outline", href: `#/task/${task.id}` }, icon("layout-grid"), t("All browsers")) : null,
        shown === task ? this.menu(task) : null,
      ];
    });

    const place = task.rows ? shown.row : helpers.indexOf(shown) + 1;
    keep($("side-head"), [shown.id, shown.title, task.routine], () => (shown !== task
      ? [h("a", { className: "button bare", href: `#/task/${task.id}`, "aria-label": t("Back"), title: t("Back") }, icon("arrow-left")), place ? h("span", { className: "number" }, place) : null, h("h2", {}, shown.title)]
      : [h("h2", {}, t("Conversation")), task.routine ? h("a", { className: "button quiet end", href: `#/routines/${task.routine}` }, icon("repeat"), t("Routine")) : null]));

    // Helpers that wait for the user, so that nobody has to look for them.
    const asking = shown === task ? helpers.filter((helper) => helper.pending) : [];
    keep($("asks"), asking.map((helper) => [helper.id, helper.pending]), () => asking.map((helper) => h("a", { href: `#/task/${task.id}/${helper.id}` },
      h("strong", {}, t`${helper.title} needs you`), h("span", {}, plain(said(helper.pending.question)) || t("It wants to run some code.")))));
  }

  /** What can be done with a task as a whole. */
  menu(task) {
    const idle = task.status === "idle", { first, acted } = this.lead;
    return actions(button("ellipsis", t("More"), { bare: true }), () => [
      acted || this.team.helpers.length ? { icon: "film", label: t("Watch what happened"), run: () => playFilm(task.id, task.title) } : null,
      idle && first ? { icon: "rotate-ccw", label: t("Do it again"), run: () => startAgain(task.id) } : null,
      idle && first && !task.rows ? { icon: "play", label: t("Do it again with changes"), run: () => changeAndStart(task.id, first) } : null,
      idle && task.outcome === "done" ? { icon: "file-text", label: t("Save the result as a PDF"), run: () => saveAs(task.id, "pdf") } : null,
      first ? { icon: "bookmark", label: t("Save as an example"), run: () => editExample({ title: task.title.slice(0, 80), text: first, browsers: task.browsers, logins: task.logins }, examplesChanged) } : null,
      idle && task.outcome === "done" && !task.routine && !task.rows ? { icon: "repeat", label: t("Make this a routine"), run: () => makeRoutine(task) } : null,
      { icon: "pencil", label: t("Rename"), run: () => dialog(t("Rename task"), (close) => {
        const title = h("input", { value: task.title, required: true, maxLength: 120 });
        return h("form", { className: "fields", onsubmit: attempt(async (event) => {
          event.preventDefault();
          await api("PATCH", `sessions/${task.id}`, { title: title.value });
          task.title = title.value.trim();
          this.render();
          close();
        }) }, field(t("Name"), title, null, "wide"), h("footer", { className: "wide" }, h("button", { type: "button", className: "outline", onclick: close }, t("Cancel")), h("button", { className: "primary" }, t("Save"))));
      }, { className: "narrow" }) },
      { icon: "trash", label: t("Delete"), danger: true, run: attempt(async () => {
        if (!await sure(t("Delete this task?"), idle ? t("Its conversation and answer will be gone. Files that it saved stay.") : t("It is still running. It will be stopped and deleted."), t("Delete"))) return;
        await api("DELETE", `sessions/${task.id}`);
        location.hash = "#/tasks";
      }) },
    ]);
  }

  renderComposer(task, shown) {
    const over = shown !== task && shown.status === "idle";
    $("composer").hidden = over;
    $("part-over").hidden = !over;
    $("part-over-link").href = `#/task/${task.id}`;
    $("message").placeholder = shown.pending?.session === shown.id && shown.pending.kind === "ask" ? t("Answer the agent")
      : shown.status === "idle" ? t("Ask for more, or for something else") : t("Add something for the agent");
    if (approve.value !== task.approve) approve.value = task.approve;
    $("meter").textContent = this.conversation.meter.text;
    $("meter").title = this.conversation.meter.title;
  }
}

export function initTask() {
  const tabs = [$("tab-rows"), $("tab-watch"), $("tab-repl")];
  choose = (tab) => {
    for (const one of tabs) {
      one.setAttribute("aria-selected", one === tab);
      one.tabIndex = one === tab ? 0 : -1;
      $(one.getAttribute("aria-controls")).hidden = one !== tab;
    }
  };
  for (const tab of tabs) {
    tab.addEventListener("click", () => choose(tab));
    tab.addEventListener("keydown", (event) => {
      if (!["ArrowLeft", "ArrowRight"].includes(event.key)) return;
      const other = tabs.find((one) => one !== tab && !one.hidden);
      choose(other);
      other.focus();
    });
  }

  const message = $("message"), fit = autosize(message);
  const send = attempt(async () => {
    const text = message.value.trim();
    if (!text || !page) return;
    await page.conversation.post("message", { text });
    message.value = "";
    fit();
  });
  $("composer").addEventListener("submit", (event) => { event.preventDefault(); send(); });
  message.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) { event.preventDefault(); send(); }
  });
  approve = approvalPicker("important", attempt((value) => api("PATCH", `sessions/${page.id}`, { approve: value })));
  $("composer-row").prepend(...microphone(message), approve);

  const input = $("repl-input"), fitInput = autosize(input);
  const run = attempt(async () => {
    const code = input.value;
    if (!code.trim() || !page) return;
    input.value = "";
    fitInput();
    $("repl-run").disabled = true;
    try { await page.conversation.post("run", { code }); }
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
}
