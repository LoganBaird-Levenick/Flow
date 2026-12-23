// What a routine has found, for people: a table, a list or a text.
import { h } from "./dom.js";
import { markdown } from "./markdown.js";
import { t } from "./words.js";

/** Release date instead of release_date. */
export const words = (name) => { const text = name.replace(/_+/g, " ").trim() || name; return text[0].toUpperCase() + text.slice(1); };

export function table(value) {
  const rows = Array.isArray(value) ? value : null;
  const cell = (item) => {
    const text = item === null || item === undefined ? "" : typeof item === "object" ? JSON.stringify(item) : String(item);
    return /^https?:\/\/\S+$/.test(text) ? h("a", { href: text, target: "_blank", rel: "noreferrer" }, text.replace(/^https?:\/\/(www\.)?/, "").slice(0, 50)) : text;
  };
  if (rows?.length && rows.every((row) => row && typeof row === "object" && !Array.isArray(row))) {
    const names = [...new Set(rows.flatMap(Object.keys))];
    return h("div", { className: "md" }, h("div", { className: "scroll" }, h("table", {},
      h("thead", {}, h("tr", {}, names.map((name) => h("th", {}, words(name))))),
      h("tbody", {}, rows.slice(0, 100).map((row) => h("tr", {}, names.map((name) => h("td", {}, cell(row[name])))))))),
      rows.length > 100 ? h("p", { className: "hint" }, t`and ${rows.length - 100} more`) : null);
  }
  if (rows) return rows.length ? h("div", { className: "md" }, h("ul", {}, rows.slice(0, 100).map((row) => h("li", {}, cell(row))))) : h("p", { className: "hint" }, t("Nothing found."));
  if (value?.picture && value.look) return h("p", {}, t`The picture is in ${h("a", { href: `/api/files/${value.picture.split("/").map(encodeURIComponent).join("/")}`, download: "" }, value.picture)}.`);
  if (value && typeof value === "object") return h("div", { className: "md" }, h("table", {}, h("tbody", {}, Object.entries(value).map(([name, item]) => h("tr", {}, h("th", {}, words(name)), h("td", {}, cell(item)))))));
  return markdown(String(value));
}
