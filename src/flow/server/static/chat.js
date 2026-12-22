// Renders a session's event stream: as a conversation, and as a notebook of what ran.
import { api, attempt, h, seconds } from "./dom.js";
import { markdown } from "./markdown.js";
import { describe, plain, stateOf } from "./tasks.js";

const FAILED = { error: "Error", timeout: "Timed out", "timeout-died": "Timed out, REPL restarted", interrupted: "Interrupted", died: "The REPL crashed" };

export class Conversation {
  /** `changed` is called with the state of the team whenever there is a new one. */
  constructor(id, changed = () => {}) {
    this.id = id;
    this.changed = changed;
    this.steps = new Map(); // tool-call id -> nodes
    this.parts = new Map(); // session id of a helper -> its row in the plan
    this.live = null;
    this.lastSeq = 0;
    this.meter = { text: "", title: "" };
    this.log = h("div", { className: "log", tabIndex: 0, "aria-label": "Conversation" });
    this.cells = h("div", { className: "cells" }, h("p", { className: "empty" }, "Everything the agent runs shows up here. You can run code in the same session."));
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
        live.root.append(h("details", { className: "thinking live", open: true }, h("summary", {}, "Thinking…"), live.thinking));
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
        const said = helper.pending?.question || helper.trouble || (helper.status === "idle" && helper.answer);
        line.textContent = said ? plain(said) : describe(helper.step);
      } });
      return h("li", {}, row);
    });
    this.add(h("section", { className: "plan" }, h("h3", {}, parts.length > 1 ? `Split into ${parts.length} parts` : "Handed on one part"), h("ol", {}, rows)));
  }

  on_user({ text }) { this.add(h("div", { className: "user" }, text)); }

  on_reply({ text, thinking, usage }) {
    this.clearLive();
    if (thinking) this.add(h("details", { className: "thinking" }, h("summary", {}, "Thought ▸"), h("div", {}, thinking)));
    if (text) this.add(markdown(text));
    if (usage?.input && usage.context) {
      const used = usage.input + usage.output;
      this.meter = {
        text: `${Math.min(100, Math.round((used / usage.context) * 100))}% of context`,
        title: `${used.toLocaleString()} of ${usage.context.toLocaleString()} tokens`,
      };
      this.changed();
    }
  }

  on_code({ id, code, by }) {
    const what = describe(code);
    const mark = h("span", { className: "mark busy" });
    const time = h("span", { className: "time" });
    const output = h("pre", { hidden: true });
    const body = h("div", { className: "step-body" }, h("pre", { className: "code" }, code), output);
    const node = h("details", { className: "step" }, h("summary", {}, mark, h("span", { className: what.isCode ? "what code" : "what" }, String(what)), time), body);

    const cellOutput = h("pre", { hidden: true });
    const label = h("span", {}, "running");
    const cell = h("article", { className: `cell by-${by}` }, h("header", {}, h("span", {}, by === "user" ? "You" : "Agent"), label), h("pre", { className: "code" }, code), cellOutput);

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
    if (by === "agent") this.add(node);
    const cells = this.cells;
    cells.querySelector(".empty")?.remove();
    cells.append(cell);
    cells.scrollTop = cells.scrollHeight;
  }

  on_result({ id, status, output, state, images, duration }) {
    const step = this.steps.get(id);
    if (!step) return;
    const failed = FAILED[status];
    step.mark.className = failed ? "mark bad" : "mark";
    step.mark.textContent = failed ? "✕" : "✓";
    step.mark.title = failed || "Done";
    step.time.textContent = step.label.textContent = seconds(duration);
    if (failed) step.label.textContent += `, ${failed.toLowerCase()}`;
    for (const pre of [step.output, step.cellOutput]) {
      pre.textContent = output.trimEnd();
      pre.hidden = !output.trim();
    }
    const image = (name) => h("img", { src: `/api/sessions/${this.id}/images/${name}`, alt: "Image shown by the code", loading: "lazy" });
    for (const name of images || []) {
      step.body.append(image(name));
      step.cell.append(image(name));
    }
    if (state) step.body.append(h("details", {}, h("summary", {}, "What the agent sees now"), h("pre", {}, state)));
    if (this.running === step) this.running = null;
    this.cells.scrollTop = this.cells.scrollHeight;
  }

  on_ask({ id, question }) {
    const input = h("textarea", { rows: 1, placeholder: "Your answer" });
    const send = attempt(() => this.post("answer", { text: input.value.trim() || "Done." }));
    input.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); } });
    const row = h("div", { className: "row" }, input, h("button", { className: "primary", onclick: send }, "Reply"),
      h("button", { className: "outline", onclick: () => { input.value = ""; send(); } }, "Done"));
    const node = h("div", { className: "card" }, h("h3", {}, "The agent asks"), markdown(question), row);
    this.steps.set(`ask-${id}`, { node, row });
    this.add(node);
    if (!document.hidden && this.log.checkVisibility?.()) input.focus({ preventScroll: true });
  }

  on_answer({ id, text }) {
    const step = this.steps.get(`ask-${id}`);
    step?.row.replaceWith(h("p", {}, `You: ${text}`));
    step?.node.classList.add("done");
  }

  on_approval({ id }) {
    const step = this.steps.get(id);
    if (!step) return;
    step.node.open = true;
    step.mark.className = "mark";
    step.mark.textContent = "?";
    const input = h("input", { placeholder: "Say what to do instead (optional)" });
    const decide = (approved) => attempt(() => this.post("answer", { approved, text: approved ? "" : input.value }));
    const card = h("div", { className: "card" }, h("h3", {}, "Run this code?"),
      h("div", { className: "row" }, h("button", { className: "primary", onclick: decide(true) }, "Run"), input, h("button", { className: "outline", onclick: decide(false) }, "Don't run")));
    step.approval = card;
    this.add(card);
  }

  on_decision({ id, approved, text }) {
    const step = this.steps.get(id);
    step?.approval?.remove();
    if (!step) return;
    step.node.open = false;
    step.mark.className = approved ? "mark busy" : "mark bad";
    step.mark.textContent = approved ? "" : "–";
    if (!approved) {
      step.time.textContent = "not run";
      step.label.textContent = "not run";
      if (text) this.add(h("div", { className: "user" }, text));
    }
  }

  on_notice({ level, text }) {
    if (level === "error" || text === "Stopped.") this.settle();
    this.add(h("div", { className: `notice ${level}` }, text));
  }

  /** The run ended: nothing is in progress any more. */
  settle() {
    this.clearLive();
    for (const step of this.steps.values()) {
      if (step.mark?.classList.contains("busy") || step.approval?.isConnected) {
        step.mark.className = "mark bad";
        step.mark.textContent = "–";
        step.label.textContent = "stopped";
        step.approval?.remove();
      }
      if (step.row?.isConnected) { step.row.remove(); step.node.classList.add("done"); }
    }
    this.running = null;
  }
}
