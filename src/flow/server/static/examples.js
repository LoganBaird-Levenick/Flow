// Tasks to start from: those that come with Flow, and the user's own.
import { actions, dialog, field, select, sure, toggle } from "./controls.js";
import { api, attempt, h, icon, toast } from "./dom.js";
import { save } from "./viewer.js";

// What is in square brackets is for the user to fill in.
export const GAP = /\[[^\]\n]+\](?!\()/g;

/** Write an example, or change one. */
export const editExample = (example = {}, changed = () => {}) => dialog(example.id ? "Change this example" : "Save as an example", (close) => {
  const title = h("input", { value: example.title || "", required: true, maxLength: 80, placeholder: "Compare prices" });
  const text = h("textarea", { rows: 6, value: example.text || "", required: true, placeholder: "Compare [product] at [shops]. Put price and delivery in a table." });
  const browsers = select(Array.from({ length: 16 }, (_, n) => [n + 1, n ? `${n + 1} browsers` : "1 browser"]), example.browsers || 1);
  const logins = toggle("Needs your logins", Boolean(example.logins));
  return h("form", { className: "fields", onsubmit: attempt(async (event) => {
    event.preventDefault();
    const data = { title: title.value, text: text.value, browsers: Number(browsers.value), logins: logins.input.checked };
    await api(example.id ? "PUT" : "POST", example.id ? `examples/${example.id}` : "examples", data);
    close();
    toast(example.id ? "Changed" : "Saved. You find it on the start page.", "bookmark");
    changed();
  }) },
    field("Name", title, null, "wide"),
    field("Task", text, "Put what is different each time in [brackets]. Flow asks for it before the start.", "wide"),
    field("Work with", browsers), h("div", { className: "field" }, logins),
    h("footer", { className: "wide" }, h("button", { type: "button", className: "outline", onclick: close }, "Cancel"), h("button", { className: "primary" }, "Save")));
});

/** Read examples that somebody else has saved as a file. */
export const readExamples = attempt(async (file, changed) => {
  let data;
  try { data = JSON.parse(await file.text()); } catch { throw new Error("This file is not an example from Flow."); }
  const { added } = await api("POST", "examples/file", data);
  toast(added === 1 ? "Added one example" : added ? `Added ${added} examples` : "You have this example already", "bookmark");
  changed();
});

/** One of the user's own, with a menu next to it. */
export function ownExample(example, use, changed) {
  const more = actions(h("button", { type: "button", className: "bare", title: `More about “${example.title}”`, "aria-label": `More about “${example.title}”` }, icon("ellipsis")), () => [
    { icon: "pencil", label: "Change", run: () => editExample(example, changed) },
    { icon: "download", label: "Save as a file", hint: "To give it to somebody else", run: () => save(`/api/examples/file?id=${example.id}`) },
    { icon: "trash", label: "Delete", danger: true, run: attempt(async () => {
      if (!await sure("Delete this example?", `“${example.title}” will be gone from the start page.`, "Delete")) return;
      await api("DELETE", `examples/${example.id}`);
      changed();
    }) },
  ]);
  const text = example.text.length > 90 ? `${example.text.slice(0, 89)}…` : example.text;
  return h("div", { className: "own" }, h("button", { type: "button", onclick: () => use(example) }, icon("bookmark"), h("span", {}, h("strong", {}, example.title), h("small", {}, text))), more);
}
