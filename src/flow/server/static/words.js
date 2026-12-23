// The languages of the interface. The texts are in English in the code, inside of t(), and
// languages/<code>.json has the translation of each. tests/test_languages.py finds what is missing.

export const LANGUAGES = { en: "English", de: "Deutsch", es: "Español", fr: "Français", it: "Italiano", pt: "Português" };

const wanted = () => { try { return localStorage.getItem("flow-language"); } catch { return null; } };
const known = (code) => code?.split("-")[0].toLowerCase() in LANGUAGES;

/** The language of this page: the one that was chosen, or the first one of the browser that Flow knows. */
export const lang = (wanted() || navigator.languages.find(known) || "en").split("-")[0].toLowerCase();

/** For dates and numbers, which also depend on the country. */
export const locale = navigator.languages.find((code) => code.split("-")[0].toLowerCase() === lang) || lang;

// Other modules wait for this one, so their texts are in the right language from the start.
const { page = {}, server = {} } = lang === "en" ? {} : await fetch(`/static/languages/${lang}.json`).then((response) => response.json()).catch(() => ({}));

const plain = (value) => typeof value !== "object" || value === null;

function fill(text, values) {
  const parts = text.split(/\{(\d)\}/).map((part, i) => (i % 2 ? values[Number(part)] ?? "" : part));
  return values.every(plain) ? parts.join("") : parts.filter((part) => part !== "");
}

/**
 * A text of the interface: t("Save"), or t`Open ${site}` with something in it. If that is an element, the
 * result is a list for h(). Where English has one word for two things, t("Open|a state") tells them apart.
 */
export function t(text, ...values) {
  const key = typeof text === "string" ? text : text.reduce((all, part, i) => `${all}{${i - 1}}${part}`);
  return fill(page[key] ?? key.split("|")[0], values);
}

const rules = new Intl.PluralRules(lang);

/** plural(n, "one file", "{0} files"): {0} is the number, and what comes after them is {1}, {2} … */
export function plural(count, one, many, ...values) {
  const key = rules.select(count) === "one" ? one : many;
  return fill(page[key] ?? key, [count.toLocaleString(locale), ...values]);
}

const escaped = (text) => text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
let patterns;

/** What the server says. It speaks English, and its texts may have something in them. */
export function said(text) {
  if (lang === "en" || !text) return text;
  if (text in server) return server[text];
  patterns ??= Object.keys(server).filter((key) => /\{\d\}/.test(key)).sort((a, b) => b.length - a.length)
    .map((key) => [key, new RegExp(`^${key.split(/\{\d\}/).map(escaped).join("([^]*?)")}$`)]);
  for (const [key, pattern] of patterns) {
    const found = pattern.exec(text);
    if (found) return fill(server[key], found.slice(1).map(said));
  }
  return text;
}

/** Translate what is written in the HTML. If a text goes on after an element, that is {0} in it. */
export function translatePage(root = document.documentElement) {
  root.lang = lang;
  if (lang !== "en") {
    for (const element of root.querySelectorAll("*")) {
      for (const name of ["title", "placeholder", "aria-label"]) if (element.getAttribute(name)) element.setAttribute(name, t(element.getAttribute(name)));
      const texts = [...element.childNodes].filter((node) => node.nodeType === Node.TEXT_NODE && node.data.trim());
      if (["SCRIPT", "STYLE"].includes(element.tagName) || !texts.length) continue;
      if (texts.length === 1) texts[0].data = texts[0].data.replace(texts[0].data.trim(), (text) => t(text.replace(/\s+/g, " ")));
      else element.replaceChildren(...[t([...element.childNodes].map((node) => (node.data ?? `{${[...element.children].indexOf(node)}}`).replace(/\s+/g, " ")).join("").trim(), ...element.children)].flat());
    }
  }
  delete root.dataset.wait;
}

export function chooseLanguage(code) {
  try { if (code) localStorage.setItem("flow-language", code); else localStorage.removeItem("flow-language"); } catch { /* private mode */ }
  location.reload();
}
