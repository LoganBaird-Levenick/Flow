// Look into a file without downloading it: pages, pictures, tables and texts.
import { blank, dialog } from "./controls.js";
import { api, attempt, button, h, icon } from "./dom.js";
import { markdown } from "./markdown.js";
import { locale, t } from "./words.js";

const encoded = (path) => path.split("/").map(encodeURIComponent).join("/");
export const fileUrl = (path) => `files/${encoded(path)}`;

const KINDS = [[/\.(png|jpe?g|gif|webp|svg|avif|bmp|tiff?)$/i, "image"], [/\.(xlsx?|csv|ods|tsv)$/i, "file-spreadsheet"], [/\.(pdf|docx?|md|txt|odt|rtf)$/i, "file-text"], [/\.(py|js|json|html?|xml|sh|ya?ml)$/i, "file-code"]];
export const fileIcon = (path) => KINDS.find(([pattern]) => pattern.test(path))?.[1] || "file";
export const fileName = (path) => path.split("/").pop();

export function save(address, name = "") {
  const link = h("a", { href: address, download: name });
  document.body.append(link);
  link.click();
  link.remove();
}

/** A sheet with its first row as the head, as most tables have it. */
function sheet({ rows, count, columns, cut }) {
  if (!rows.length) return h("p", { className: "hint" }, t("This sheet is empty."));
  const [head, ...body] = rows, wide = Math.min(columns, 40);
  const numeric = Array.from({ length: wide }, (_, n) => { const cells = body.map((row) => row[n]).filter((cell) => cell !== "" && cell !== undefined); return cells.length > 0 && cells.every((cell) => typeof cell === "number" || /^-?[\d.,\s]+ ?[%€$£]?$/.test(cell)); });
  const cells = (row, tag) => Array.from({ length: wide }, (_, n) => h(tag, { className: numeric[n] ? "num" : "" }, String(row[n] ?? "")));
  return h("div", {}, h("div", { className: "sheet", tabIndex: 0, role: "region", "aria-label": t("Table") }, h("table", {}, h("thead", {}, h("tr", {}, cells(head, "th"))), h("tbody", {}, body.map((row) => h("tr", {}, cells(row, "td")))))),
    count > rows.length || cut ? h("p", { className: "hint" }, cut ? t`Shown are the first ${rows.length.toLocaleString(locale)} of ${count.toLocaleString(locale)} rows, and ${wide} of the columns. The file has all of them.` : t`Shown are the first ${rows.length.toLocaleString(locale)} of ${count.toLocaleString(locale)} rows. The file has all of them.`) : null);
}

function sheets(list) {
  const place = h("div");
  const show = (index) => place.replaceChildren(sheet(list[index]));
  show(0);
  if (list.length < 2) return [place];
  const tabs = h("div", { className: "tabs", role: "tablist", "aria-label": t("Sheets") }, list.map((one, index) => h("button", { type: "button", role: "tab", "aria-selected": String(!index), onclick: (event) => {
    for (const tab of tabs.children) tab.setAttribute("aria-selected", tab === event.currentTarget);
    show(index);
  } }, one.name)));
  return [tabs, place];
}

/** Pages of a document come a few at a time, as one scrolls down. */
function pictures(path, answer) {
  const root = h("div", { className: "sheets" }), end = h("p", { className: "hint" });
  let shown = 0, busy = false;
  const add = ({ pictures: list, count }) => {
    end.before(...list.map((data, index) => h("img", { src: `data:image/webp;base64,${data}`, alt: count > 1 ? t`Page ${shown + index + 1} of ${count}` : fileName(path) })));
    shown += list.length;
    end.textContent = count > 1 ? t`${shown} of ${count} pages` : answer.note || "";
    if (shown >= count) watcher.disconnect();
  };
  const watcher = new IntersectionObserver(attempt(async ([entry]) => {
    if (!entry.isIntersecting || busy) return;
    busy = true;
    try { add(await api("GET", `preview/${encoded(path)}?first=${shown}`)); } finally { busy = false; }
    if (shown < answer.count) { watcher.unobserve(end); watcher.observe(end); }
  }), { rootMargin: "600px" });
  root.append(end);
  watcher.observe(end);
  add(answer);
  return [root];
}

function content(path, answer) {
  switch (answer.kind) {
    case "sheets": return sheets(answer.sheets);
    case "pictures": return pictures(path, answer);
    case "markdown": return [markdown(answer.text)];
    case "text": return [h("pre", { className: "printed whole" }, answer.text), answer.cut ? h("p", { className: "hint" }, t("This is only the beginning. The file has all of it.")) : null];
    default: return [blank("file", t("Flow cannot show this file"), answer.trouble ? t("It is damaged, protected with a password, or not what its name says.") : t("Download it to open it in another program."))];
  }
}

export function openFile(path) {
  dialog(fileName(path), (close, box) => {
    const body = h("div", { className: "viewed" }, h("p", { className: "hint" }, icon("loader-circle", "spin"), " ", t("Opens the file…")));
    api("GET", `preview/${encoded(path)}`).then((answer) => body.replaceChildren(...content(path, answer).filter(Boolean)),
      (error) => body.replaceChildren(h("p", { className: "problem" }, error.message)));
    return [body, h("footer", {}, button("download", t("Download"), { className: "outline", onclick: () => save(`/api/${fileUrl(path)}`, fileName(path)) }))];
  }, { className: "large viewer" });
}
