// Renders a session's event stream: the conversation on the right, the notebook in REPL.
import { $, api, attempt, h, seconds } from "./dom.js";
import { markdown } from "./markdown.js";

const FAILED = { error: "Error", timeout: "Timed out", "timeout-died": "Timed out, REPL restarted", interrupted: "Interrupted", died: "The REPL crashed" };

export class Conversation {
  constructor(id, onstatus) {
    this.id = id;
    this.onstatus = onstatus;
    this.steps = new Map(); // tool-call id -> nodes
    this.live = null;
    this.status = "idle";
    this.lastSeq = 0;
    $("log").replaceChildren();
    $("cells").replaceChildren(h("p", { className: "empty" }, "The agent's Python session. Everything it runs shows up here, and you can run code in the same session."));
    $("meter").textContent = "";
    this.source = new EventSource(`/api/sessions/${id}/events`);
    this.source.onmessage = (message) => this.handle(JSON.parse(message.data));
  }

  close() { this.source.close(); }

  post(action, body = {}) { return api("POST", `sessions/${this.id}/${action}`, body); }

  add(node) {
    const log = $("log");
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
      $("log").append(root);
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
    this.status = status;
    if (status === "idle") this.clearLive();
    this.onstatus(status);
  }

  on_user({ text }) { this.add(h("div", { className: "user" }, text)); }

  on_reply({ text, thinking, usage }) {
    this.clearLive();
    if (thinking) this.add(h("details", { className: "thinking" }, h("summary", {}, "Thought ▸"), h("div", {}, thinking)));
    if (text) this.add(markdown(text));
    if (usage?.input && usage.context) {
      const used = usage.input + usage.output;
      $("meter").textContent = `${Math.min(100, Math.round((used / usage.context) * 100))}% of context`;
      $("meter").title = `${used.toLocaleString()} of ${usage.context.toLocaleString()} tokens`;
    }
  }

  on_code({ id, code, by }) {
    const what = code.split("\n").map((l) => l.trim()).find((l) => l && !/^(import|from) /.test(l)) || code;
    const mark = h("span", { className: "mark busy" });
    const time = h("span", { className: "time" });
    const output = h("pre", { hidden: true });
    const body = h("div", { className: "step-body" }, h("pre", { className: "code" }, code), output);
    const node = h("details", { className: "step" }, h("summary", {}, mark, h("span", { className: "what" }, what.replace(/^#\s*/, "")), time), body);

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
    const cells = $("cells");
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
    $("cells").scrollTop = $("cells").scrollHeight;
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
    if (document.hidden === false) input.focus({ preventScroll: true });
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
