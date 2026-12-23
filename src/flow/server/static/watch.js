// Watch a part of a page: click it in the live window, and a routine reads it again and again.
import { NOTIFY } from "./choices.js";
import { dialog, field, segments, select } from "./controls.js";
import { api, attempt, button, h, icon, toast } from "./dom.js";
import { scheduleFields, zone } from "./schedule.js";
import { table } from "./tables.js";
import { t } from "./words.js";

/** Wait for a click in a live window. `root` is where the hint appears. Gives `found`, or nothing after `stop()`. */
export function pickPart(browser, root, words) {
  let stopped = false;
  const hint = h("div", { className: "picking", role: "status" }, icon("mouse-pointer-click"), h("span", {}, words), h("button", { type: "button", className: "outline", onclick: () => stop() }, t("Cancel")));
  const over = () => { hint.remove(); removeEventListener("keydown", escape); };
  const stop = () => { stopped = true; over(); api("DELETE", `browsers/${browser}/pick`).catch(() => {}); };
  const escape = (event) => { if (event.key === "Escape") stop(); };
  addEventListener("keydown", escape);
  root.append(hint);
  const found = api("POST", `browsers/${browser}/pick`).then((answer) => (stopped || answer.stopped ? null : answer)).finally(over);
  return { found, stop };
}

/** What was clicked, to choose from, and when to tell the user about it. */
export function partFields(found, changed = () => {}) {
  let chosen = found.choices[0];
  const view = h("div", { className: "picked" });
  const tell = select([], "changes"), limit = h("input", { type: "number", step: "any", placeholder: t("Amount"), "aria-label": t("Amount"), required: true });
  const arrange = () => { limit.hidden = !/below|above/.test(tell.value); limit.disabled = limit.hidden; };
  tell.addEventListener("change", arrange);
  const show = () => {
    const { clues, value, picture, number } = chosen;
    view.replaceChildren(picture ? h("img", { src: `data:image/jpeg;base64,${picture}`, alt: t("The part of the page") }) : "",
      clues.kind === "picture" || !value ? h("p", { className: "hint" }, t("Flow tells you when it looks different.")) : clues.kind === "text" ? h("p", {}, value) : h("div", { className: "scroll" }, table(value.slice(0, 5)), value.length > 5 ? h("p", { className: "hint" }, t`and ${value.length - 5} more`) : null));
    tell.replaceChildren(...[...NOTIFY.slice(0, 1), ...(number ? [["below", t("When it is below…")], ["above", t("When it is above…")]] : []), ...NOTIFY.slice(1)].map(([value, name]) => h("option", { value }, name)));
    arrange();
    changed(chosen);
  };
  const which = segments(t("What to watch"), found.choices.map((one, i) => [String(i), one.name]), "0", (key) => { chosen = found.choices[Number(key)]; show(); });
  show();
  return {
    part: [found.choices.length > 1 ? h("div", { className: "wide" }, which) : null, h("div", { className: "wide" }, view)],
    tell: field(t("Tell me"), h("div", { className: "row" }, tell, limit), null, "wide"),
    get choices() {
      const limited = !limit.hidden;
      return { clues: chosen.clues, notify: limited ? "changes" : tell.value, alert: limited ? { when: tell.value, limit: limit.value } : null };
    },
  };
}

/** A button for a live window. */
export function watchButton(browser, root) {
  let picking = null;
  const node = button("scan-search", t("Watch a part of this page"), { bare: true, onclick: attempt(async () => {
    if (picking) return picking.stop();
    node.classList.add("on");
    try {
      picking = pickPart(browser, root, t("Click the price, table or picture that you want to watch."));
      const found = await picking.found;
      if (found && node.isConnected) choose(browser, found);
    } finally { picking = null; node.classList.remove("on"); }
  }) });
  return node;
}

function choose(browser, found) {
  dialog(t("Watch this"), (close) => {
    const host = new URL(found.url).hostname.replace(/^www\./, "");
    const title = h("input", { required: true, maxLength: 120 });
    const schedule = scheduleFields({ every: 60 });
    const fields = partFields(found, ({ clues, value }) => { title.value = t`${(clues.label || (clues.kind === "text" ? value : "") || t("Picture")).split("\n")[0].slice(0, 50)} on ${host}`; });
    return h("form", { className: "fields", onsubmit: attempt(async (event) => {
      event.preventDefault();
      const routine = await api("POST", `browsers/${browser}/watch`, { url: found.url, title: title.value, schedule: schedule.value, zone: zone(), ...fields.choices });
      close();
      toast(t`Flow watches “${routine.title}”`, "scan-search");
      location.hash = `#/routines/${routine.id}`;
    }) },
      fields.part,
      field(t("Name"), title, null, "wide"), field(t("Look"), schedule, null, "wide"), fields.tell,
      h("p", { className: "hint wide" }, t("A small script does this, without a model. It opens the page anew each time, so it sees what the address shows, not what you have typed or filtered. If the part moves, Flow looks for it, and if it is gone, the agent does.")),
      h("footer", { className: "wide" }, h("button", { type: "button", className: "outline", onclick: close }, t("Cancel")), h("button", { className: "primary" }, t("Watch"))));
  });
}
