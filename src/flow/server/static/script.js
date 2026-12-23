// The script of a routine: read it, change it, try it, go back to an earlier one. And the address
// that starts the routine from outside.
import { dialog, sure } from "./controls.js";
import { api, attempt, button, copy, h, icon, seconds, toast } from "./dom.js";
import { table } from "./tables.js";
import { locale, said, t } from "./words.js";

const when = (time) => new Date(time * 1000).toLocaleString(locale, { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });

const versionWords = (version, latest) => {
  const words = version.by === "you" ? t`${when(version.time)}, by you` : t`${when(version.time)}, by the agent`;
  return latest ? t`Now: ${words}` : words;
};

/** `changed` is called when something was saved. */
export function editScript(routine, changed) {
  dialog(t("Edit the script"), (close) => {
    const text = h("textarea", { className: "code", rows: 14, value: routine.script, spellcheck: false, "aria-label": t("Script"), wrap: "off" });
    text.addEventListener("keydown", (event) => {
      if (event.key !== "Tab" || event.shiftKey || event.ctrlKey || event.altKey || event.metaKey) return;
      if (text.leave) return; // Escape and then Tab leaves the field
      event.preventDefault();
      text.setRangeText("    ", text.selectionStart, text.selectionEnd, "end");
    });
    text.addEventListener("keyup", (event) => { text.leave = event.key === "Escape"; });
    const versions = routine.versions.toReversed();
    const earlier = h("select", { "aria-label": t("Versions"), onchange: () => { text.value = versions[earlier.value].script; } },
      versions.map((one, i) => h("option", { value: i }, versionWords(one, !i))));
    const found = h("div", { className: "tried", "aria-live": "polite" });
    const test = h("button", { type: "button", className: "outline", onclick: attempt(async () => {
      test.disabled = true;
      found.replaceChildren(h("p", { className: "hint row" }, icon("loader-circle", "spin"), t("Running it in a browser of its own…")));
      try { found.replaceChildren(...tried(await api("POST", `routines/${routine.id}/try`, { script: text.value }))); }
      catch (error) { found.replaceChildren(h("p", { className: "problem" }, error.message)); }
      finally { test.disabled = false; }
    }) }, icon("flask-conical"), t("Try it"));
    return h("form", { className: "fields", onsubmit: attempt(async (event) => {
      event.preventDefault();
      await api("PATCH", `routines/${routine.id}`, { script: text.value });
      close();
      changed();
      toast(t("Saved. The next run uses it."), "file-code");
    }) },
      h("p", { className: "hint wide" }, t`It has the same functions as the agent, such as goto() and read(). ${h("code", {}, "report(value)")} hands over what it found, with ${h("code", {}, "alert=\"…\"")} if you should hear about it. ${h("code", {}, "last")} is the result of the run before, ${h("code", {}, "given")} is what the routine was started with.`),
      versions.length > 1 ? h("div", { className: "wide" }, earlier) : null,
      h("div", { className: "wide" }, text),
      h("div", { className: "wide" }, found),
      h("footer", { className: "wide" },
        h("button", { type: "button", className: "quiet apart", onclick: attempt(async () => {
          if (!await sure(t("Let the agent write it again?"), t("The agent does the task the next time that the routine runs, and writes a new script. This one stays in the list of versions."), t("Write it again"))) return;
          await api("PATCH", `routines/${routine.id}`, { script: "" });
          close();
          changed();
        }) }, t("Let the agent write it again")),
        test, h("button", { className: "primary" }, t("Save"))));
  }, { className: "large" });
}

function tried({ trouble, output, held, seconds: took, value, alert, changes }) {
  return [
    trouble ? h("p", { className: "problem" }, icon("circle-x"), h("span", {}, said(trouble))) : h("p", { className: "row" }, icon("circle-check"), t`It works, and took ${seconds(took)}. Nothing was kept.`),
    held.length ? h("p", { className: "hint" }, t`Not pressed, because this was only a trial: ${held.join(", ")}`) : null,
    alert ? h("p", {}, h("strong", {}, t("It would tell you: ")), alert) : null,
    changes.length ? h("ul", { className: "news" }, changes.slice(0, 8).map((text) => h("li", {}, text))) : null,
    value !== null && value !== undefined ? h("div", { className: "panel pad" }, table(value)) : null,
    output.trim() ? h("details", { open: Boolean(trouble) }, h("summary", { className: "hint" }, t("What it printed"), icon("chevron-right", "small")), h("pre", { className: "printed" }, output)) : null,
  ].filter(Boolean);
}

/** The address that starts a routine from outside. */
export function outside(routine, changed) {
  const set = (hook) => attempt(async () => { await api("PATCH", `routines/${routine.id}`, { hook }); changed(); });
  const about = h("p", { className: "hint" }, t("With an address of its own, a shortcut on your phone, Home Assistant or any other program can start this routine. Whoever has the address can start it, and nothing else."));
  if (!routine.hook) return [about, h("button", { type: "button", className: "outline", onclick: set("on") }, icon("webhook"), t("Make an address"))];
  const line = (text, name) => h("div", { className: "snippet" }, h("pre", {}, text), button("copy", name, { bare: true, onclick: () => copy(text) }));
  return [
    about,
    line(routine.hook, t("Copy the address")),
    h("details", {}, h("summary", { className: "hint" }, t("How to use it"), icon("chevron-right", "small")),
      h("p", { className: "hint" }, t`Send a POST request. What you send along is in the variable ${h("code", {}, "given")} of the script, and the agent sees it too. With ${h("code", {}, "?wait=60")} the answer has the result, if it is there within a minute.`),
      line(`curl -X POST '${routine.hook}?wait=60' \\\n  -H 'Content-Type: application/json' \\\n  -d '{"city": "Lisbon"}'`, t("Copy the example"))),
    h("div", { className: "row" },
      h("button", { type: "button", className: "outline", onclick: async () => { if (await sure(t("Make a new address?"), t("The old one stops working at once."), t("New address"))) set("new")(); } }, icon("refresh-cw"), t("New address")),
      h("button", { type: "button", className: "quiet", onclick: set("off") }, t("Turn off"))),
  ];
}
