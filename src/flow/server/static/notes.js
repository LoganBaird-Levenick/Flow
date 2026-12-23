// What Flow has written down about websites: to read, to change, and to take elsewhere.
import { actions, blank, dialog, field, sure, toggle } from "./controls.js";
import { api, attempt, button, h, toast } from "./dom.js";
import { ago } from "./tasks.js";
import { markdown } from "./markdown.js";
import { save } from "./viewer.js";
import { t } from "./words.js";

export const showNotes = attempt(async (render) => {
  const now = await api("GET", "notes");
  const again = () => showNotes(render);
  const file = h("input", { type: "file", accept: ".md,text/markdown", hidden: true, "aria-label": t("A file with notes"), onchange: attempt(async () => {
    const [chosen] = file.files;
    file.value = "";
    if (chosen) edit(await api("POST", "notes/file", new Blob([await chosen.text()])), again, true);
  }) });
  render(
    h("section", { className: "block" },
      h("div", { className: "block-head" }, h("h2", {}, t("What works on which site")),
        h("div", { className: "row" }, button("upload", t("From a file"), { className: "quiet", onclick: () => file.click() }), button("plus", t("Write one"), { className: "outline", onclick: () => edit({}, again, true) }), file)),
      h("p", {}, t("When a task took a while on a site, Flow writes down what would have saved steps. The next task gets these notes when it opens the site.")),
      h("div", { className: "panel pad" }, toggle(t("Write notes after a task"), now.on, attempt(async (on) => { await api("PUT", "notes", { on }); }), t("This costs one more question to the model that makes the checks. When it is off, notes are not used either."))),
      h("div", { className: "panel" }, now.notes.length ? now.notes.map((note) => item(note, again))
        : blank("notebook-pen", t("No notes yet"), t("They appear by themselves. You can also write down what Flow should know about a site."))),
      h("p", { className: "hint" }, t("Each site is a file named SKILL.md, a form that other agents can read as well."))));
});

const item = (note, changed) => h("details", { className: "note" },
  h("summary", {}, h("span", {}, h("strong", {}, note.site), h("small", {}, `${note.by === "you" ? t("By you") : t("By Flow")}, ${ago(note.changed)}`)),
    actions(button("ellipsis", t`More about ${note.site}`, { bare: true, onclick: (event) => event.preventDefault() }), () => [
      { icon: "pencil", label: t("Change"), run: () => edit(note, changed) },
      { icon: "download", label: t("Save as a file"), run: () => save(`/api/notes/${encodeURIComponent(note.site)}/file`) },
      { icon: "trash", label: t("Delete"), danger: true, run: attempt(async () => {
        if (!await sure(t("Delete these notes?"), t`The next task on ${note.site} starts without them.`, t("Delete"))) return;
        await api("DELETE", `notes/${encodeURIComponent(note.site)}`);
        changed();
      }) },
    ])),
  markdown(note.text));

const edit = (note, changed, add = false) => dialog(add ? t("Notes about a site") : t`Notes about ${note.site}`, (close) => {
  const site = h("input", { value: note.site || "", required: true, placeholder: "example.com", spellcheck: false, autocapitalize: "none" });
  const text = h("textarea", { rows: 12, value: note.text || "", required: true, maxLength: 6000, placeholder: t("- The search is at https://example.com/search?q=WORDS\n- Prices are without tax. The total is on the page of the cart.") });
  return h("form", { className: "fields", onsubmit: attempt(async (event) => {
    event.preventDefault();
    await api("PUT", `notes/${encodeURIComponent(site.value.trim())}`, { text: text.value });
    close();
    toast(t("Saved"), "notebook-pen");
    changed();
  }) },
    add ? field(t("Site"), site, null, "wide") : null,
    field(t("What an agent should know"), text, t("Do not write passwords here. Save those under Logins."), "wide"),
    h("footer", { className: "wide" }, h("button", { type: "button", className: "outline", onclick: close }, t("Cancel")), h("button", { className: "primary" }, t("Save"))));
});
