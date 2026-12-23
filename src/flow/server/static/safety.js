// Settings: what is checked, what is asked about, and what is always allowed.
import { siteList } from "./choices.js";
import { blank, field, toggle } from "./controls.js";
import { api, attempt, h, icon, toast } from "./dom.js";
import { locale, t } from "./words.js";

export const showSafety = attempt(async (render) => {
  const now = await api("GET", "safety");
  const change = attempt(async (values) => { await api("PUT", "safety", values); });
  const more = h("textarea", { rows: 3, value: now.more.join("\n"), placeholder: "my-club.example", spellcheck: false });
  const forget = (rule) => attempt(async () => {
    await api("DELETE", `safety/always/${rule.id}`);
    showSafety(render);
  });
  render(
    h("section", { className: "block" }, h("h2", {}, t("Before a step that matters")),
      h("p", {}, t("Clicks that send, buy, publish or delete something are stopped in the page until they are decided.")),
      h("div", { className: "panel pad" },
        toggle(t("Take a second look"), now.second_look, (on) => change({ second_look: on }), t("Your model is asked once more, without the page: does this step fit what you asked for? If not, it is stopped. That protects you from pages that trick the agent. Each look is one short request."))),
      h("div", { className: "callout plain" }, icon("wallet"), h("p", {}, t("Before it presses a button that pays, Flow always asks you, whatever you choose here or for a task.")))),
    h("section", { className: "block" }, h("h2", {}, t("Sensitive sites")),
      h("div", { className: "panel pad" },
        toggle(t("Ask before opening a bank or the like with my login"), now.sensitive, (on) => change({ sensitive: on }), t("Banks, payments, health, taxes and proof of identity, from a list that comes with Flow. Sites that you name for a task need no question.")),
        h("form", { onsubmit: attempt(async (event) => {
          event.preventDefault();
          more.value = (await api("PUT", "safety", { more: siteList(more.value) })).more.join("\n");
          toast(t("Saved"));
        }) }, field(t("Ask about these sites too"), more, t("One per line.")), h("footer", {}, h("button", { className: "outline" }, t("Save")))))),
    h("section", { className: "block" }, h("h2", {}, t("Always allowed")),
      h("p", {}, t("What you have allowed for good when Flow asked. It applies to every task.")),
      h("div", { className: "panel" }, now.always.length ? now.always.map((rule) => h("div", { className: "item" }, icon({ visit: "landmark", details: "id-card" }[rule.kind] || "shield-check"),
        h("span", {}, h("strong", {}, rule.kind === "visit" ? t("Open with my login") : rule.kind === "details" ? t`Fill in my ${rule.label.replaceAll("_", " ")}` : t`Press “${rule.label}”`), h("small", {}, t`${rule.site}, since ${new Date(rule.added * 1000).toLocaleDateString(locale)}`)),
        h("button", { type: "button", className: "quiet", onclick: forget(rule) }, t("Ask again"))))
        : blank("shield-check", t("Nothing yet"), t("When Flow asks about a click, you can choose to always allow it on that site.")))));
});
