// A table that Flow works through: what is done, what is left, and what was found.
import { actions, dialog } from "./controls.js";
import { api, attempt, button, copy, h, icon, keep } from "./dom.js";
import { markdown } from "./markdown.js";
import { save } from "./viewer.js";
import { said, t } from "./words.js";

const SHOWN = 200; // rows at first, and more with each click
const STATES = {
  waiting: ["clock", t("Not done yet")], running: ["loader-circle", t("In progress")], done: ["check", t("Done")],
  failed: ["circle-x", t("Did not work")], broken: ["circle-exclamation-point", t("Was cut off. Look whether it has done something before you do it again.")],
};
export const isTable = (name) => /\.(csv|tsv|tab|xlsx|xlsm|txt)$/i.test(name);

const shown = (value) => {
  const text = value === null || value === undefined ? "" : String(value);
  return /^https?:\/\/\S+$/.test(text) ? h("a", { href: text, target: "_blank", rel: "noreferrer" }, text.replace(/^https?:\/\/(www\.)?/, "").replace(/\/$/, "").slice(0, 60)) : text;
};
const rough = (seconds) => (seconds < 90 ? t("about a minute") : seconds < 5400 ? t`about ${Math.round(seconds / 60)} minutes` : t`about ${Math.round(seconds / 3600)} hours`);

export class RowsView {
  constructor(id) {
    this.id = id;
    this.most = SHOWN;
    this.early = []; // changes that came before the table was there
    this.head = h("div", { className: "rows-head" });
    this.body = h("tbody");
    this.titles = h("thead");
    this.more = button("chevron-down", t("Show more rows"), { className: "quiet", hidden: true, onclick: () => { this.most += 5 * SHOWN; this.draw(); } });
    this.root = h("div", { className: "rows-view" }, this.head, h("div", { className: "sheet rows", tabIndex: 0, "aria-label": t("The table") }, h("table", {}, this.titles, this.body), this.more));
    this.load();
  }

  load = attempt(async () => {
    this.data = await api("GET", `sessions/${this.id}/rows`);
    for (const event of this.early.splice(0)) this.put(event);
    this.draw();
    this.bar();
  });

  /** One row has changed. */
  put(event) {
    if (!this.data) return void this.early.push(event);
    const { row, found } = event;
    this.data.rows[row.n - 1] = row;
    if (row.how) this.last = [...(this.last || []), Date.now()].slice(-12);
    if (row.how === "script" && !this.data.script) return void this.load();
    if (String(found) !== String(this.data.found) || (row.note && !this.notes)) { this.data.found = found; this.draw(); return this.bar(); }
    const old = this.body.children[row.n - 1];
    if (old) old.replaceWith(this.line(row));
    this.bar();
  }

  update(task) {
    const idle = task.status === "idle";
    const turn = idle !== this.idle;
    this.task = task;
    this.idle = idle;
    if (!this.data) return;
    if (turn && idle) this.load(); // the script may have come in the meantime
    else if (turn) this.draw();
    this.bar();
  }

  draw() {
    const { columns, found, rows } = this.data;
    this.notes = rows.some((row) => row.note);
    this.titles.replaceChildren(h("tr", {}, h("th", { "aria-label": t("State") }), columns.map((name) => h("th", {}, name)), found.map((name) => h("th", { className: "new" }, name)), h("th", {}, this.notes ? t("Note") : ""), h("th", { "aria-label": t("More") })));
    this.body.replaceChildren(...rows.slice(0, this.most).map((row) => this.line(row)));
    this.more.hidden = rows.length <= this.most;
  }

  line(row) {
    const [name, words] = STATES[row.state];
    const { columns, found } = this.data;
    const cells = (from, names, className = "") => names.map((key) => { const value = from[key]; return h("td", { className: [className, typeof value === "number" ? "num" : "", String(value ?? "").length <= 32 ? "short" : ""].filter(Boolean).join(" ") }, shown(value)); });
    const more = row.session || (this.idle && row.state !== "waiting") ? actions(button("ellipsis", t`More about row ${row.n}`, { bare: true }), () => [
      row.session ? { icon: "eye", label: t("See what the agent did"), run: () => { location.hash = `#/task/${this.id}/${row.session}`; } } : null,
      this.idle ? { icon: "rotate-ccw", label: t("Do this row again"), run: () => this.goOn([row.n]) } : null,
    ]) : null;
    return h("tr", { "data-state": row.state },
      h("td", { className: "state-cell", title: words }, icon(name), h("span", { className: "sr" }, words)),
      cells(row.data, columns), cells(row.result, found, "new"), h("td", { className: "note-cell" }, said(row.note)), h("td", { className: "more-cell" }, more));
  }

  goOn = attempt((again) => api("POST", `sessions/${this.id}/rows/continue`, { again }));

  bar() {
    if (!this.data || !this.task) return;
    const { rows, script } = this.data, all = rows.length;
    const count = (...states) => rows.filter((row) => states.includes(row.state)).length;
    const done = count("done"), failed = count("failed"), broken = count("broken"), wrong = failed + broken, left = count("waiting", "running");
    let wait = "";
    if (!this.idle && left && this.last?.length > 3) wait = t`${rough((this.last.at(-1) - this.last[0]) / 1000 / (this.last.length - 1) * left)} left`;
    const words = [failed ? t`${failed} did not work` : "", broken ? t`${broken} cut off` : "", wait].filter(Boolean).join(", ");
    keep(this.head, [done, wrong, left, words, this.idle, Boolean(script)], () => [
      h("div", { className: "rows-words" }, h("strong", {}, done === all ? t`All ${all} rows are done` : t`${done} of ${all} rows`), h("span", { className: "hint" }, words),
        h("progress", { max: all, value: done + wrong, "aria-label": t("Rows") })),
      h("div", { className: "row" },
        this.idle && count("waiting") ? button("play", t("Go on"), { className: "primary", onclick: () => this.goOn([]) }) : null,
        this.idle && wrong ? button("rotate-ccw", wrong === 1 ? t("Do that row again") : t`Do the ${wrong} again`, { className: "outline", onclick: () => this.goOn("failed") }) : null,
        script ? button("file-code", t("The script"), { className: "quiet", onclick: () => this.showScript() }) : null,
        done ? actions(button("download", t("Save the table"), { className: "outline" }), () => [
          { icon: "file-spreadsheet", label: t("For Excel"), run: () => save(`/api/sessions/${this.id}/rows.xlsx`) },
          { icon: "file-text", label: t("As CSV"), run: () => save(`/api/sessions/${this.id}/rows.csv`) },
        ]) : null)]);
  }

  showScript = attempt(async () => {
    const { script } = await api("GET", `sessions/${this.id}/rows`);
    dialog(t("The script for a row"), () => [
      h("p", {}, t("The agent has written this after the first row. It does the others without a model. If it fails for one, the agent does that row and corrects the script.")),
      markdown(`\`\`\`python\n${script}\n\`\`\``),
      h("footer", {}, button("copy", t("Copy"), { className: "outline", onclick: () => copy(script) })),
    ], { className: "large" });
  });
}
