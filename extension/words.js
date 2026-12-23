// The extension speaks the language of the browser, if Flow knows it. The texts are in English in the
// code, inside of t(), and languages.js has the others. The interface of Flow does it the same way.
import LANGUAGES from "./languages.js";

const known = (code) => code.split("-")[0].toLowerCase() in LANGUAGES || /^en\b/i.test(code);
export const lang = (navigator.languages.find(known) || "en").split("-")[0].toLowerCase();
const words = LANGUAGES[lang] || {};
const rules = new Intl.PluralRules(lang);

/** t("Save"), or t`Open ${site}` with something in it. */
export function t(text, ...values) {
  const key = typeof text === "string" ? text : text.reduce((all, part, i) => `${all}{${i - 1}}${part}`);
  return (words[key] ?? key).replace(/\{(\d)\}/g, (_, i) => values[i] ?? "");
}

/** plural(n, "one file", "{0} files"): {0} is the number. */
export const plural = (count, one, many) => t(rules.select(count) === "one" ? one : many, count);

/** Translate what is written in the HTML. */
export function translatePage(root = document.documentElement) {
  root.lang = lang;
  for (const element of root.querySelectorAll("*")) {
    for (const name of ["placeholder", "aria-label"]) if (element.getAttribute(name)) element.setAttribute(name, t(element.getAttribute(name)));
    for (const node of element.childNodes) if (node.nodeType === Node.TEXT_NODE && node.data.trim()) node.data = node.data.replace(node.data.trim(), t);
  }
}
