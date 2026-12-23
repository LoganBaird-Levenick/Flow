// What the user has saved about themselves, for forms: name, address and the like.
import { actions, blank, dialog, field, select, sure } from "./controls.js";
import { api, attempt, button, h, icon, toast } from "./dom.js";
import { t } from "./words.js";

// With these, the user's own browser can fill in this form.
const KNOWN_AS = {
  first_name: "given-name", last_name: "family-name", email: "email", phone: "tel", birthday: "bday", company: "organization", street: "address-line1",
  address_extra: "address-line2", postcode: "postal-code", city: "address-level2", state: "address-level1",
};
const TYPES = { email: "email", phone: "tel", birthday: "date" };
const NARROW = new Set(["first_name", "last_name", "email", "phone", "birthday", "company", "postcode", "city", "state", "country"]);
// The country is a menu on most sites, in the language of the site.
const LANGUAGES = ["en", "de", "fr", "es", "it", "nl", "pt", "pl", "sv", "da", "nb", "fi", "cs", "hu", "ro", "tr", "el", "ru", "uk", "ja", "zh", "ko"];
const NO_COUNTRIES = new Set(["AC", "CP", "CQ", "DG", "EA", "EU", "EZ", "IC", "QO", "TA", "UN", "XA", "XB", "ZZ"]);

const regions = (language) => new Intl.DisplayNames([language], { type: "region", fallback: "none" });

function countries() {
  // A country that is no more has the code of the one after it, and is left out.
  const here = regions(navigator.language), letters = [..."ABCDEFGHIJKLMNOPQRSTUVWXYZ"];
  return letters.flatMap((a) => letters.map((b) => a + b)).filter((code) => !NO_COUNTRIES.has(code) && here.of(code) && new Intl.Locale(`und-${code}`).region === code)
    .map((code) => [code, here.of(code)]).sort((a, b) => a[1].localeCompare(b[1]));
}

/** The part of the page with the logins that is about these. `again` shows the page anew. */
export function detailsBlock({ sets, fields, unreadable }, again) {
  const labels = Object.fromEntries(fields.map((one) => [one.name, one.label]));
  const add = (first) => h("button", { type: "button", className: "outline", onclick: () => edit({ name: first ? t("Me") : "" }, fields, again) }, first ? t("Add your details") : [icon("plus"), t("Another set")]);
  return h("section", { className: "block" },
    h("div", { className: "block-head" }, h("h2", {}, t("Your details for forms")), sets.length ? add(false) : null),
    unreadable ? h("p", { className: "problem" }, t("Your details cannot be read, because FLOW_SECRET_KEY has changed. Enter them again.")) : null,
    h("div", { className: "panel" }, sets.length ? sets.map((one) => item(one, labels, fields, again))
      : blank("id-card", t("Nothing saved yet"), t("Save your name, address and the like, and Flow puts them into forms. It asks you before a site gets them, and the model is not told what they are."), add(true))));
}

function item(one, labels, fields, again) {
  const names = [...Object.keys(one.values).map((name) => labels[name]), ...one.own.map((own) => own.label)];
  return h("div", { className: "item" }, icon("id-card"), h("span", {}, h("strong", {}, one.name), h("small", {}, names.join(", "))),
    actions(button("ellipsis", t`More about ${one.name}`, { bare: true }), () => [
      { icon: "pencil", label: t("Edit"), run: () => edit(one, fields, again) },
      { icon: "trash", label: t("Delete"), danger: true, run: attempt(async () => {
        if (!await sure(t`Delete “${one.name}”?`, t("Flow forgets these details."), t("Delete"))) return;
        await api("DELETE", `details/${one.id}`);
        again();
      }) },
    ]));
}

function edit(one, fields, again) {
  dialog(one.id ? t("Your details") : t("Add your details"), (close) => {
    const name = h("input", { value: one.name || "", required: true, maxLength: 40, placeholder: t("Work") });
    const all = countries(), saved = one.values?.country || "";
    const code = all.find(([code, country]) => country === saved || one.country_names?.includes(code))?.[0] || "";
    const inputs = Object.fromEntries(fields.map((one_) => [one_.name, one_.name === "country" ? select([["", "–"], ...all], code)
      : h("input", { type: TYPES[one_.name] || "text", value: one.values?.[one_.name] || "", maxLength: 500, autocomplete: KNOWN_AS[one_.name] || "off" })]));
    const own = h("div", { className: "own wide" });
    const addOwn = ({ label = "", value = "" } = {}) => {
      const row = h("div", { className: "row" }, h("input", { value: label, maxLength: 60, placeholder: t("Customer number"), "aria-label": t("What it is") }), h("input", { value, maxLength: 500, "aria-label": t("Its value") }), button("x", t("Remove"), { bare: true, onclick: () => row.remove() }));
      own.append(row);
      return row;
    };
    (one.own || []).forEach(addOwn);
    return h("form", { className: "fields", onsubmit: attempt(async (event) => {
      event.preventDefault();
      const values = Object.fromEntries(Object.entries(inputs).map(([key, input]) => [key, input.value.trim()]));
      const country = values.country;
      if (country) values.country = all.find(([code_]) => code_ === country)[1];
      await api("POST", "details", {
        id: one.id || "", name: name.value, values, country_names: country ? [...new Set([country, ...LANGUAGES.map((language) => regions(language).of(country))])] : [],
        own: [...own.children].map((row) => ({ label: row.children[0].value, value: row.children[1].value })),
      });
      close();
      toast(t("Saved"), "id-card");
      again();
    }) },
      field(t("Name of this set"), name, t("You can have several, such as one for work."), "wide"),
      fields.map((one_) => field(one_.label, inputs[one_.name], null, NARROW.has(one_.name) ? "" : "wide")),
      own, h("div", { className: "wide" }, h("button", { type: "button", className: "quiet", onclick: () => addOwn().children[0].focus() }, icon("plus"), t("Something of your own"))),
      h("p", { className: "hint wide" }, t("All of it is encrypted on this computer. Leave out what no site should get. Card numbers cannot be saved here.")),
      h("footer", { className: "wide" }, h("button", { type: "button", className: "outline", onclick: close }, t("Cancel")), h("button", { className: "primary" }, t("Save"))));
  });
}

/** A list of the fields that a site wants to have, with what would be filled in. */
export function askedDetails(fields, profile) {
  const list = h("dl", {}, fields.flatMap(([label, name]) => [h("dt", {}, label || name.replaceAll("_", " ")), h("dd", { "data-name": name }, "…")]));
  api("GET", "details").then(({ sets }) => {
    const known = sets.find((one) => one.name === profile)?.all || {};
    for (const node of list.querySelectorAll("dd")) node.textContent = known[node.dataset.name] ?? t("Not saved any more");
  }).catch(() => { for (const node of list.querySelectorAll("dd")) node.textContent = node.dataset.name.replaceAll("_", " "); });
  return list;
}
