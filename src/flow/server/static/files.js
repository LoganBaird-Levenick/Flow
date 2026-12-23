// Files in the shared workspace.
import { actions, blank, sure } from "./controls.js";
import { $, api, attempt, button, dropZone, h, icon } from "./dom.js";

const size = (bytes) => {
  const units = ["B", "KB", "MB", "GB"];
  let n = 0;
  for (; bytes >= 1000 && n < 3; n++) bytes /= 1000;
  return `${n && bytes < 10 ? bytes.toFixed(1) : Math.round(bytes)} ${units[n]}`;
};
const url = (path) => `files/${path.split("/").map(encodeURIComponent).join("/")}`;

const KINDS = [[/\.(png|jpe?g|gif|webp|svg|avif)$/i, "image"], [/\.(xlsx?|csv|ods|tsv)$/i, "file-spreadsheet"], [/\.(pdf|docx?|md|txt|odt|rtf)$/i, "file-text"], [/\.(py|js|json|html?|xml|sh|ya?ml)$/i, "file-code"]];
const kindOf = (path) => KINDS.find(([pattern]) => pattern.test(path))?.[1] || "file";

export const showFiles = attempt(async () => {
  const files = (await api("GET", "files")).sort((a, b) => b.mtime - a.mtime);
  const chooser = h("input", { type: "file", multiple: true, hidden: true, onchange: () => upload(chooser.files) });
  $("files-tools").replaceChildren(chooser, button("upload", "Upload files", { className: "outline", onclick: () => chooser.click() }));
  $("files").replaceChildren(
    h("p", { className: "lead" }, "What tasks download and save, and what you give them. Tasks that may use your logins share one folder. Tasks without logins have one of their own, called without-logins, so that files from unknown sites stay apart from yours."),
    files.length
      ? h("table", {},
          h("thead", {}, h("tr", {}, h("th", {}, "Name"), h("th", { className: "num" }, "Size"), h("th", { className: "num when" }, "Changed"), h("th", {}, h("span", { className: "sr" }, "Actions")))),
          h("tbody", {}, files.map(row)))
      : h("div", { className: "panel" }, blank("folder", "No files yet", "Downloads and everything a task saves appear here. Drop files here to use them in a task.")));
});

function row(file) {
  const address = `/api/${url(file.path)}`, name = file.path.split("/").pop();
  const more = actions(button("ellipsis", `More about ${file.path}`, { bare: true }), () => [
    { icon: "download", label: "Download", run: () => h("a", { href: address, download: name }).click() },
    { icon: "trash", label: "Delete", danger: true, run: attempt(async () => {
      if (!await sure("Delete this file?", `${file.path} will be gone for all tasks.`, "Delete")) return;
      await api("DELETE", url(file.path));
      showFiles();
    }) },
  ]);
  return h("tr", {}, h("td", {}, h("a", { href: address, download: name }, icon(kindOf(file.path)), file.path)),
    h("td", { className: "num" }, size(file.size)),
    h("td", { className: "num when" }, new Date(file.mtime * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" })),
    h("td", { className: "num" }, more));
}

const upload = attempt(async (list) => {
  for (const file of list) await api("PUT", url(file.name), file);
  showFiles();
});

export function initFiles() { dropZone($("files"), upload); }
