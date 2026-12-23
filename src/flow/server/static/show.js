// Show it once: Flow writes down what the user does in the live window, and does it again by itself.
import { NOTIFY } from "./choices.js";
import { dialog, field, select, toggle } from "./controls.js";
import { api, attempt, button, h, icon, keep, toast } from "./dom.js";
import { scheduleFields, zone } from "./schedule.js";
import { partFields, pickPart } from "./watch.js";
import { t } from "./words.js";

const LOOK_MS = 700;
const ICONS = { open: "globe", back: "arrow-left", fill: "pencil", secret: "lock", enter: "arrow-up", choose: "chevron-down", tick: "check", untick: "x", file: "paperclip" };

/** Follows what is done in a browser. `desk` holds its live window, `live`. */
export class Showing {
  constructor(browser, desk, live, over) {
    Object.assign(this, { browser, desk, live, over });
    this.dropped = new Set(); // steps that the user has taken out
    this.steps = [];
    this.list = h("ol", { className: "shown" });
    this.more = h("div", { className: "shown-more" });
    this.end = h("footer", {});
    this.panel = h("aside", { className: "showing", "aria-label": t("What Flow has seen") },
      h("header", {}, h("span", { className: "recording" }), h("h2", {}, t("Flow is watching"))),
      h("p", { className: "hint intro" }, t("Do the task in this window, step by step. Flow writes down what you click, type and choose, but no passwords.")),
      this.list, this.more, this.end);
    this.begin();
  }

  get path() { return `browsers/${this.browser}/record`; }

  begin = attempt(async () => {
    try { this.draw(await api("POST", this.path)); } catch (error) { this.close(); throw error; }
    if (this.closed) return void api("DELETE", this.path).catch(() => {});
    this.desk.append(this.panel);
    this.desk.classList.add("shows");
    this.buttons();
    this.timer = setInterval(() => this.look(), LOOK_MS);
  });

  async look() {
    if (this.looking) return;
    this.looking = true;
    try {
      const now = await api("GET", this.path);
      if (this.closed) return;
      if (!now.steps) { toast(new Error(t("The browser was closed, so Flow is not watching any more."))); return this.close(); }
      this.draw(now);
    } catch { /* the next try is soon */ } finally { this.looking = false; }
  }

  draw({ steps, unsaved = [] }) {
    const atEnd = this.list.scrollHeight - this.list.scrollTop - this.list.clientHeight < 40;
    this.steps = steps;
    const shown = steps.filter((step) => !this.dropped.has(step.id));
    keep(this.list, shown, () => shown.map((step) => h("li", { className: step.signs_in ? "left-out" : "", title: step.signs_in ? t("Left out: it belongs to signing in") : "" },
      icon(step.signs_in ? "lock" : ICONS[step.kind] || "mouse-pointer-click"), h("span", {}, step.words),
      button("x", t`Leave out: ${step.words}`, { bare: true, onclick: () => { this.dropped.add(step.id); this.draw({ steps: this.steps, unsaved }); } }))));
    if (atEnd) this.list.scrollTop = this.list.scrollHeight;
    keep(this.more, unsaved, () => unsaved.map((site) => h("p", { className: "hint" }, t`You have signed in to ${site}. Flow leaves that out, because this browser stays signed in. Save the login under Logins, and Flow can sign in again when it has to.`)));
    if (this.done) this.done.disabled = !shown.some((step) => !step.signs_in);
  }

  buttons() {
    this.done = button("check", t("Done"), { className: "primary", disabled: true, onclick: () => this.ask() });
    this.end.replaceChildren(h("button", { type: "button", className: "outline", onclick: () => this.close() }, t("Cancel")), this.done);
    this.look();
  }

  /** What should come out in the end? */
  ask() {
    this.end.replaceChildren(
      h("p", {}, h("strong", {}, t("What do you want to know in the end?"))),
      button("mouse-pointer-click", t("A part of this page"), { className: "outline", onclick: attempt(async () => {
        this.picking = pickPart(this.browser, this.live, t("Click the price, text, table or picture that you want to know."));
        const found = await this.picking.found.finally(() => { this.picking = null; });
        if (found && !this.closed) this.finish(found);
      }) }),
      button("check", t("Only that it is done"), { className: "outline", onclick: () => this.finish(null) }),
      button("arrow-left", t("Show more steps"), { className: "quiet", onclick: () => this.buttons() }));
  }

  finish(found) {
    dialog(t("Save as a routine"), (close) => {
      const title = h("input", { required: true, maxLength: 120, autofocus: true, placeholder: t("Download the invoice") });
      const schedule = scheduleFields({ time: "08:00" });
      const part = found && partFields(found), tell = select(NOTIFY, "always");
      const now = toggle(t("Try it now"), true, null, t("Flow does all of it again. It asks you before it buys, sends or deletes something."));
      return h("form", { className: "fields", onsubmit: attempt(async (event) => {
        event.preventDefault();
        const routine = await api("POST", `${this.path}/routine`, { title: title.value, schedule: schedule.value, zone: zone(), notify: tell.value, drop: [...this.dropped], run: now.input.checked, ...part?.choices });
        this.saved = true;
        close();
        this.close();
        toast(t`Flow has learned “${routine.title}”`, "circle-dot");
        location.hash = `#/routines/${routine.id}`;
      }) },
        field(t("Name"), title, null, "wide"), part ? part.part : null,
        field(t("When"), schedule, null, "wide"), part ? part.tell : field(t("Tell me"), tell, null, "wide"),
        h("div", { className: "wide" }, now),
        h("p", { className: "hint wide" }, t("A script does the same steps, without a model. If the site has changed and a step does not work any more, the agent does the task and repairs the script.")),
        h("footer", { className: "wide" }, h("button", { type: "button", className: "outline", onclick: close }, t("Back")), h("button", { className: "primary" }, t("Save"))));
    });
  }


  close() {
    if (this.closed) return;
    this.closed = true;
    clearInterval(this.timer);
    this.picking?.stop();
    if (!this.saved) api("DELETE", this.path).catch(() => {});
    this.panel.remove();
    this.desk.classList.remove("shows");
    this.over();
  }
}
