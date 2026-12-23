// Renders a session's event stream: as a conversation, and as a notebook of what ran.
import { answerTools } from "./answer.js";
import { select } from "./controls.js";
import { askedDetails } from "./details.js";
import { api, attempt, dollars, h, icon, seconds, toast } from "./dom.js";
import { citing } from "./sources.js";
import { markdown } from "./markdown.js";
import { makeRoutine } from "./routines.js";
import { describe, plain, stateOf } from "./tasks.js";
import { locale, said, t } from "./words.js";

const FAILED = { error: t("Error"), timeout: t("Timed out"), "timeout-died": t("Timed out, REPL restarted"), interrupted: t("Interrupted"), died: t("The REPL crashed") };
const AUTHORS = { agent: t("Agent"), user: t("You"), routine: t("Script of the routine"), script: t("Script, tried out"), program: t("Another program") };
const SIGNED_IN = {
  signed_in: t("Signed in"), needs_code: t("The site asks for a code"), rejected: t("The site refused the login"),
  wrong_code: t("The site refused the code"), no_password: t("The site asks for a password"),
  elsewhere: t("The form is on another site"), no_form: t("Found no form"), already: t("Was signed in already"), failed: t("Did not work"),
};

const SENSITIVE = { bank: t("a bank"), money: t("a payment or investment service"), health: t("a health service"), state: t("a government service"), added: t("one of the sites that you want to be asked about") };
const OFTEN = {
  hour: [t("Do this every hour? It changes within hours."), t("Every hour…")],
  day: [t("Do this every day? It changes from day to day."), t("Every day…")],
  week: [t("Do this every week? It changes from week to week."), t("Every week…")],
  month: [t("Do this every month? It changes from month to month."), t("Every month…")],
};
const hostOf = (url) => { try { return new URL(url).hostname || url; } catch { return url; } };

/** Set the small sign in front of a step. */
function setMark(node, name, kind = "") {
  node.className = `mark ${name ? kind : "busy"}`.trim();
  node.replaceChildren(...(name ? [icon(name)] : []));
}

const heading = (picture, text) => h("h3", {}, icon(picture), text);

export class Conversation {
  /** `changed` is called with the state of the team whenever there is a new one. */
  constructor(id, changed = () => {}, whole = true) {
    this.id = id;
    this.whole = whole; // not just a part of a task
    this.first = ""; // what the user asked for at the beginning
    this.changed = changed;
    this.steps = new Map(); // tool-call id -> nodes
    this.parts = new Map(); // session id of a helper -> its row in the plan
    this.sources = new Map(); // number -> where a fact comes from
    this.live = null;
    this.lastSeq = 0;
    this.meter = { text: "", title: "" };
    this.log = h("div", { className: "log", tabIndex: 0, "aria-label": t("Conversation") });
    this.cells = h("div", { className: "cells" }, h("p", { className: "empty" }, t("All code that runs for this task shows up here. You can run your own in the same session.")));
    this.source = new EventSource(`/api/sessions/${id}/events`);
    this.source.onmessage = (message) => this.handle(JSON.parse(message.data));
  }

  close() {
    this.source.close();
    this.log.remove();
    this.cells.remove();
  }

  /** Hidden elements lose their scroll position in some browsers. */
  show(visible) {
    if (visible === !this.log.hidden && this.log.isConnected) return;
    if (!visible) this.at = [this.log.scrollTop, this.cells.scrollTop];
    this.log.hidden = this.cells.hidden = !visible;
    if (visible && this.at) [this.log.scrollTop, this.cells.scrollTop] = this.at;
  }

  post(action, body = {}) { return api("POST", `sessions/${this.id}/${action}`, body); }

  add(node) {
    const log = this.log;
    const atEnd = log.scrollHeight - log.scrollTop - log.clientHeight < 80;
    if (node) this.live ? this.live.root.before(node) : log.append(node);
    if (atEnd) log.scrollTop = log.scrollHeight;
  }

  handle(event) {
    if (event.seq) {
      if (event.seq <= this.lastSeq) return;
      this.lastSeq = event.seq;
    }
    this[`on_${event.type}`]?.(event);
    this.add(null);
  }

  // -- while something is being generated --

  on_delta({ kind, text }) {
    if (kind === "reset") return this.clearLive();
    if (kind === "output") return this.running?.write(text);
    if (!this.live) {
      const root = h("div", { className: "live" });
      this.log.append(root);
      this.live = { root };
    }
    const live = this.live;
    if (kind === "thinking") {
      if (!live.thinking) {
        live.thinking = h("div");
        live.root.append(h("details", { className: "thinking live", open: true }, h("summary", {}, t("Thinking…")), live.thinking));
      }
      live.thinking.append(text);
      live.thinking.scrollTop = live.thinking.scrollHeight;
    } else if (kind === "text") {
      live.text = (live.text || "") + text;
      const node = markdown(live.text);
      live.textNode ? live.textNode.replaceWith(node) : live.root.append(node);
      live.textNode = node;
    } else if (kind === "code") {
      if (!live.code) {
        live.code = h("pre", { className: "code" });
        live.root.append(h("div", { className: "step" }, h("div", { className: "step-body" }, live.code)));
      }
      live.code.append(text);
      live.code.scrollTop = live.code.scrollHeight;
    }
  }

  clearLive() {
    this.live?.root.remove();
    this.live = null;
  }

  // -- recorded events --

  on_status({ status }) {
    if (status === "idle") this.clearLive();
  }

  on_team(team) {
    for (const helper of team.helpers) this.parts.get(helper.id)?.update(helper);
    this.changed(team);
  }

  /** What the agent is going to do. Nothing happens before the user has agreed. */
  on_plan({ id, steps, question }) {
    this.clearLive();
    const list = h("ol", { className: "steps" }, steps.map((step) => h("li", {}, step)));
    const lines = h("textarea", { rows: Math.max(3, steps.length + 1), value: steps.join("\n"), "aria-label": t("Steps, one per line"), hidden: Boolean(steps.length) });
    const input = h("input", { placeholder: question ? t("Your answer") : t("Or say what to change") });
    const send = (body) => attempt(() => this.post("answer", { id, ...body }));
    const ask = attempt(async () => { if (!input.value.trim()) return input.focus(); await this.post("message", { text: input.value.trim() }); });
    input.addEventListener("keydown", (event) => { if (event.key === "Enter") { event.preventDefault(); ask(); } });
    const start = attempt(() => this.post("answer", { id, approved: true, text: question ? input.value.trim() : "", ...(lines.hidden ? {} : { steps: lines.value.split("\n") }) }));
    const edit = h("button", { type: "button", className: "outline", onclick: () => { list.hidden = true; lines.hidden = edit.hidden = false; edit.hidden = true; lines.focus(); } }, t("Edit"));
    edit.hidden = !steps.length;
    const row = h("div", { className: "stack" },
      question ? h("p", { className: "doubt" }, icon("circle-question-mark"), h("span", {}, question)) : null,
      h("div", { className: "row" }, input, h("button", { type: "button", className: "outline", onclick: ask }, question ? t("Answer") : t("Change"))),
      h("div", { className: "row" }, h("button", { type: "button", className: "primary", onclick: start }, t("Start")), edit, h("button", { type: "button", className: "quiet", onclick: send({ approved: false }) }, t("Don't do it"))));
    const node = h("div", { className: "card agree" }, heading("list-checks", steps.length ? t("This is the plan") : t("There is no plan yet")),
      steps.length ? null : h("p", {}, t("The model has not written a usable one. Write the steps yourself, one per line, or start without.")), list, lines, row);
    this.steps.set(`plan-${id}`, { node, row, list, lines });
    this.add(node);
  }

  on_planned({ id, approved, steps }) {
    const plan = this.steps.get(`plan-${id}`);
    if (!plan) return;
    plan.row.remove();
    plan.lines.remove();
    plan.list.hidden = false;
    plan.list.replaceChildren(...steps.map((step) => h("li", {}, step)));
    plan.node.classList.add("done");
    if (approved) plan.node.firstChild.lastChild.textContent = t("The plan you agreed to");
    else plan.node.firstChild.lastChild.textContent = t("An earlier plan");
  }

  /** The plan: which parts there are, and how each of them is doing. */
  on_delegate({ parts }) {
    this.clearLive();
    const rows = parts.map(({ session, title }, index) => {
      const line = h("span", { className: "line" }), words = h("span", { className: "state" });
      const row = h("a", { href: `#/task/${this.id}/${session}` },
        h("span", { className: "number" }, index + 1), h("strong", {}, title), words, line);
      this.parts.set(session, { update: (helper) => {
        const [kind, text] = stateOf(helper);
        words.className = `state ${kind}`;
        words.textContent = text;
        const says = said(helper.pending?.question) || said(helper.trouble) || (helper.status === "idle" && helper.answer);
        line.textContent = says ? plain(says) : describe(helper.step);
      } });
      return h("li", {}, row);
    });
    this.add(h("section", { className: "plan" }, h("h3", {}, icon("users"), parts.length > 1 ? t`Split into ${parts.length} parts` : t("Handed on one part")), h("ol", {}, rows)));
  }

  on_user({ text }) {
    this.first ||= text;
    this.tools?.remove();
    const limit = this.steps.get("limit");
    if (limit?.row) { limit.row.remove(); limit.node.classList.add("done"); }
    this.steps.get("offer")?.node.remove();
    this.add(h("div", { className: "user" }, text));
  }

  on_source(source) { this.sources.set(source.n, source); }

  /** A fresh look has compared the answer with the task. */
  on_final_check({ outcome, missing }) {
    const good = outcome === "done";
    this.add(h("div", { className: `notice ${good ? "info" : "warning"}` }, icon(good ? "circle-check" : "scan-search"),
      good ? h("span", {}, t("Compared with the task: nothing is missing.")) : h("div", {}, t("Compared with the task, this is missing, so the agent goes on:"), markdown(missing))));
  }

  on_noted({ site }) {
    this.add(h("div", { className: "notice info" }, icon("notebook-pen"), h("span", {}, t`Wrote down what works on ${site}. ${h("a", { href: "#/settings/sites" }, t("Look at it"))}`)));
  }

  /** The task is done for every row of a table. See rows.js. */
  on_rows({ file, count }) {
    this.rows = true;
    this.add(h("div", { className: "notice info" }, icon("table-2"), h("span", {}, t`Does this for each of the ${count} rows in ${file}.`)));
  }

  on_row(event) { this.rowChanged?.(event); }

  /** Doing this again and again might be useful. */
  on_offer({ every }) {
    this.steps.get("offer")?.node.remove();
    if (!OFTEN[every]) return;
    const now = new Date(), time = now.toTimeString().slice(0, 5);
    const schedule = { hour: { every: 60 }, day: { time }, week: { time, days: [(now.getDay() + 6) % 7] }, month: { time, day: now.getDate() } }[every];
    const node = h("div", { className: "offer" }, icon("repeat"), h("p", {}, OFTEN[every][0], " ", t("Flow tells you when something has changed.")),
      h("div", { className: "row" },
        h("button", { type: "button", className: "primary", onclick: attempt(async () => makeRoutine(await api("GET", `sessions/${this.id}`), schedule)) }, OFTEN[every][1]),
        h("button", { type: "button", className: "outline", onclick: attempt(() => api("PATCH", `sessions/${this.id}`, { offer: false })) }, t("No, thanks")),
        h("button", { type: "button", className: "quiet", onclick: attempt(async () => {
          await api("PUT", "models/roles", { offers: false });
          await api("PATCH", `sessions/${this.id}`, { offer: false });
          toast(t("Flow does not offer this any more. The switch is in the settings, under Models."), "repeat");
        }) }, t("Never offer this"))));
    this.steps.set("offer", { node });
    this.add(node);
  }

  /** The model has cost as much as it may. */
  on_limit({ kind, limit, text }) {
    this.settle();
    const more = attempt(async () => {
      await api("PATCH", `sessions/${this.id}`, { budget: limit * 2 });
      await (this.rows ? this.post("rows/continue") : this.post("message", { text: t("Go on.") }));
    });
    const row = kind === "task" ? h("div", { className: "row" }, h("button", { className: "primary", onclick: more }, t`Go on, up to ${dollars(limit * 2)}`)) : null;
    const node = h("div", { className: "card" }, heading("gauge", t("The limit is reached")), h("p", {}, text), row);
    this.steps.set("limit", { node, row });
    this.add(node);
  }

  on_reply({ text, thinking, usage, final }) {
    this.clearLive();
    if (thinking) this.add(h("details", { className: "thinking" }, h("summary", {}, t("Thought"), icon("chevron-right", "small")), h("div", {}, thinking)));
    if (text) this.add(citing(markdown(text), this.sources, (name) => `/api/sessions/${this.id}/images/${name}`, final));
    if (final && text && this.whole) {
      this.tools?.remove();
      this.tools = answerTools({ id: this.id, text, first: this.first, acted: this.acted, rows: this.rows });
      this.add(this.tools);
    }
    if (usage?.input && usage.context) {
      const used = usage.input + usage.output;
      this.meter = {
        text: t`${Math.min(100, Math.round((used / usage.context) * 100))}% of context`,
        title: t`${used.toLocaleString(locale)} of ${usage.context.toLocaleString(locale)} tokens`,
      };
      this.changed();
    }
  }

  on_code({ id, code, by }) {
    this.acted ||= by !== "user";
    const what = describe(code, this.page);
    const mark = h("span", { className: "mark busy" });
    const time = h("span", { className: "time" });
    const output = h("pre", { hidden: true });
    const body = h("div", { className: "step-body" }, h("pre", { className: "code" }, code), output);
    const node = h("details", { className: "step" }, h("summary", {}, mark, h("span", { className: what.isCode ? "what code" : "what" }, String(what)), time), body);

    const cellOutput = h("pre", { hidden: true });
    const label = h("span", {}, t("running"));
    const cell = h("article", { className: `cell by-${by}` }, h("header", {}, h("span", {}, AUTHORS[by] || t("Agent")), label), h("pre", { className: "code" }, code), cellOutput);

    const step = { node, body, mark, time, output, cell, cellOutput, label };
    step.write = (text) => {
      for (const pre of [output, cellOutput]) {
        pre.hidden = false;
        pre.append(text);
        pre.scrollTop = pre.scrollHeight;
      }
    };
    this.steps.set(id, step);
    this.running = step;
    if (by !== "user") this.add(node);
    const cells = this.cells;
    cells.querySelector(".empty")?.remove();
    cells.append(cell);
    cells.scrollTop = cells.scrollHeight;
  }

  /** A tool of another program, such as a calendar. */
  on_tool({ id, service, title, fields }) {
    this.acted = true;
    const mark = h("span", { className: "mark busy" }), time = h("span", { className: "time" });
    const body = h("div", { className: "step-body" }, fields.length ? h("dl", {}, fields.flatMap(([name, value]) => [h("dt", {}, name), h("dd", {}, value)])) : null);
    const node = h("details", { className: "step" }, h("summary", {}, mark, h("span", { className: "what" }, `${title}, ${service}`), time), body);
    this.steps.set(`tool-${id}`, { node, body, mark, time, label: time });
    this.add(node);
  }

  on_tool_result({ id, status, text }) {
    const step = this.steps.get(`tool-${id}`);
    if (!step) return;
    setMark(step.mark, status === "ok" ? "plug" : "x", status === "ok" ? "" : "bad");
    step.time.textContent = { refused: t("not used"), failed: t("failed") }[status] || "";
    step.body.append(h("pre", {}, text));
  }

  on_result({ id, status, output, state, images, duration }) {
    this.page = state || this.page;
    const step = this.steps.get(id);
    if (!step) return;
    const failed = FAILED[status];
    setMark(step.mark, failed ? "x" : "check", failed ? "bad" : "");
    step.mark.title = failed || t("Done");
    step.time.textContent = step.label.textContent = seconds(duration);
    if (failed) step.label.textContent += `, ${failed.toLowerCase()}`;
    for (const pre of [step.output, step.cellOutput]) {
      pre.textContent = output.trimEnd();
      pre.hidden = !output.trim();
    }
    const image = (name) => h("img", { src: `/api/sessions/${this.id}/images/${name}`, alt: t("Image shown by the code"), loading: "lazy" });
    for (const name of images || []) {
      step.body.append(image(name));
      step.cell.append(image(name));
    }
    if (state) step.body.append(h("details", {}, h("summary", {}, t("What the agent sees now")), h("pre", {}, state)));
    if (this.running === step) this.running = null;
    this.cells.scrollTop = this.cells.scrollHeight;
  }

  on_ask({ id, question, person }) {
    if (person) return this.askForPerson(id, question);
    const input = h("textarea", { rows: 1, placeholder: t("Your answer") });
    const send = attempt(() => this.post("answer", { text: input.value.trim() || t("Done.") }));
    input.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); } });
    const row = h("div", { className: "row" }, input, h("button", { className: "primary", onclick: send }, t("Reply")),
      h("button", { className: "outline", onclick: () => { input.value = ""; send(); } }, t("Done")));
    const node = h("div", { className: "card" }, heading("message-square", t("The agent asks")), markdown(question), row);
    this.steps.set(`ask-${id}`, { node, row });
    this.add(node);
    if (!document.hidden && this.log.checkVisibility?.()) input.focus({ preventScroll: true });
  }

  /** A site wants to see a person. Whether that is done shows by itself, so there is nothing to press. */
  askForPerson(id, question) {
    const skip = attempt(() => this.post("answer", { id, text: "" }));
    const row = h("div", { className: "row" }, h("span", { className: "mark busy" }), h("span", { className: "hint" }, t("Flow notices when it is done")), h("button", { className: "outline", onclick: skip }, t("Go on without this site")));
    const node = h("div", { className: "card" }, heading("user-round", t("Show that you are a person")), h("p", {}, said(question)), row);
    this.steps.set(`ask-${id}`, { node, row });
    this.add(node);
  }

  on_answer({ id, text, solved }) {
    const step = this.steps.get(`ask-${id}`);
    step?.row.replaceWith(h("p", {}, solved ? t("Done, and the page is open.") : text || solved === undefined ? t`You: ${text}` : t("It goes on without this site.")));
    step?.node.classList.add("done");
  }

  on_approval({ id }) {
    const step = this.steps.get(id);
    if (!step) return;
    step.node.open = true;
    setMark(step.mark, "circle-question-mark", "you");
    const input = h("input", { placeholder: t("Or say what to do") });
    const decide = (approved) => attempt(() => this.post("answer", { approved, text: approved ? "" : input.value }));
    const card = h("div", { className: "card" }, heading("hand", t("Run this code?")),
      h("div", { className: "row" }, h("button", { className: "primary", onclick: decide(true) }, t("Run")), input, h("button", { className: "outline", onclick: decide(false) }, t("Don't run"))));
    step.approval = card;
    this.add(card);
  }

  /** A click that would send, buy, publish or delete something, or a visit to a bank. It waits for the user. */
  on_hold({ id, kind, label, url, cost, sure, fields = [], doubt, why, repeats, profile, service, scopes = ["once"] }) {
    const tool = kind === "tool", host = tool ? service : hostOf(url), visit = kind === "visit", details = kind === "details", name = label ? t`“${label}”` : t("a button without words");
    const input = h("input", { placeholder: t("Or say what to do") });
    const scope = select(scopes.map((one) => [one, { once: t("Just this once"), task: repeats ? t("In every run of this routine") : t("For this whole task"), always: tool ? t("Always, in every task") : t`Always on ${host}` }[one]]), scopes[0]);
    scope.setAttribute("aria-label", t("How long this applies"));
    const decide = (approved) => attempt(() => this.post("answer", { approved, scope: scope.value, text: approved ? "" : input.value }));
    const allow = h("button", { className: "primary", onclick: decide(true) }, t("Allow")), several = scopes.length > 1;
    const row = h("div", { className: "stack" }, several ? h("div", { className: "row" }, allow, scope) : null,
      h("div", { className: "row" }, several ? null : allow, input, h("button", { className: "outline", onclick: decide(false) }, t("Don't"))));
    const node = h("div", { className: "card" },
      tool ? heading("plug", t`${label} in ${service}?`) : visit ? heading("landmark", t`Open ${host}?`) : details ? heading("id-card", t`Fill in your details on ${host}?`) : heading(cost ? "wallet" : "hand", cost && sure ? t`Press ${name} for ${cost}?` : t`Press ${name}?`),
      h("p", {}, tool ? t`The agent wants to use this tool of ${service}. Nothing has been sent yet.` : details ? t("The agent needs these for a form. It does not get to see them here. They are only typed in, and not sent yet.") : visit ? t`This is ${SENSITIVE[why] || t("a sensitive site")}, and you are signed in there. If you allow it, the agent sees your data and can act for you.`
        : t`The agent wants to press this on ${host}. Nothing has been sent yet: look at the page before you decide.`),
      cost && !sure ? h("p", {}, t`The page does not say plainly what it costs. The highest amount near the button is ${cost}.`) : null,
      doubt ? h("p", { className: "doubt" }, icon("scan-search"), h("span", {}, doubt)) : null,
      details ? askedDetails(fields, profile) : fields.length ? h("details", { open: fields.length < 4 }, h("summary", {}, t("What goes with it")), h("dl", {}, fields.flatMap(([key, value]) => [h("dt", {}, key), h("dd", {}, value)]))) : null,
      row);
    this.steps.set(`hold-${id}`, { node, row });
    this.add(node);
  }

  /** A click that was settled without the user: allowed before, or stopped by the second look. */
  on_checked({ label, url, outcome, by, reason }) {
    if (by === "choice") return;
    const name = label ? t`“${label}”` : t("a button");
    const text = outcome === "refused" ? t`Not pressed: ${name} on ${hostOf(url)}. ${said(reason)}`
      : by === "look" ? t`Checked and pressed: ${name}` : by === "always" ? t`Pressed ${name}, as you have allowed for good` : t`Pressed ${name}, as you have allowed for this task`;
    this.add(h("div", { className: `notice ${outcome === "refused" ? "warning" : "info"}` }, icon(outcome === "refused" ? "shield" : "shield-check"), h("span", {}, text)));
  }

  on_sign_in({ id, site, account }) {
    const mark = h("span", { className: "mark busy" }), time = h("span", { className: "time" });
    const node = h("div", { className: "step" }, h("div", { className: "step-line" }, mark, h("span", { className: "what" }, account ? t`Signs in to ${site} as ${account}` : t`Signs in to ${site}`), time));
    this.steps.set(`sign-in-${id}`, { mark, time, label: time });
    this.add(node);
  }

  on_sign_in_waits({ id, text }) {
    const step = this.steps.get(`sign-in-${id}`);
    if (step) step.time.textContent = `${said(text)}…`;
  }

  on_signed_in({ id, status, detail }) {
    const step = this.steps.get(`sign-in-${id}`);
    if (!step) return;
    const good = ["signed_in", "already"].includes(status);
    setMark(step.mark, good ? "key-round" : "x", good ? "" : "bad");
    step.time.textContent = SIGNED_IN[status] || SIGNED_IN.failed;
    step.time.title = detail || "";
  }

  on_decision({ id, approved, text }) {
    const held = this.steps.get(`hold-${id}`);
    if (held) {
      held.row.replaceWith(h("p", {}, approved ? t("You allowed it.") : text ? t`You did not allow it. You said: ${text}` : t("You did not allow it.")));
      held.node.classList.add("done");
      return;
    }
    const step = this.steps.get(id);
    step?.approval?.remove();
    if (!step) return;
    step.node.open = false;
    setMark(step.mark, approved ? "" : "x", "bad");
    if (!approved) {
      step.time.textContent = t("not run");
      step.label.textContent = t("not run");
      if (text) this.add(h("div", { className: "user" }, text));
    }
  }

  /** A site wants a pause, or looks at the browser before it opens. */
  on_wait({ host, seconds, until, why }) {
    const time = new Date(until * 1000).toLocaleTimeString(locale, { hour: "2-digit", minute: "2-digit", ...(seconds < 90 ? { second: "2-digit" } : {}) });
    this.add(h("div", { className: "notice info" }, icon("clock"), h("span", {}, why === "check" ? t`${host} takes a look at the browser before it opens the page` : t`${host} wants a pause. It goes on at ${time}`)));
  }

  on_notice({ level, text }) {
    if (level === "error" || text === "Stopped.") this.settle();
    this.add(h("div", { className: `notice ${level}` }, level === "error" ? icon("circle-exclamation-point") : null, h("span", {}, said(text))));
  }

  /** The run ended: nothing is in progress any more. */
  settle() {
    this.clearLive();
    for (const step of this.steps.values()) {
      if (step.mark?.classList.contains("busy") || step.approval?.isConnected) {
        setMark(step.mark, "x", "bad");
        step.label.textContent = t("stopped");
        step.approval?.remove();
      }
      if (step.row?.isConnected) { step.row.remove(); step.node.classList.add("done"); }
    }
    this.running = null;
  }
}
