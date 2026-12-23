// Files in the shared workspace.
import { actions, blank, sure } from "./controls.js";
import { $, api, attempt, button, dropZone, h, icon } from "./dom.js";
import { fileIcon, fileName, fileUrl as url, openFile, save } from "./viewer.js";
import { locale, t } from "./words.js";

const size = (bytes) => {
  const units = ["B", "KB", "MB", "GB"];
  let n = 0;
  for (; bytes >= 1000 && n < 3; n++) bytes /= 1000;
  return `${n && bytes < 10 ? bytes.toFixed(1) : Math.round(bytes)} ${units[n]}`;
};


export const showFiles = attempt(async () => {
  const files = (await api("GET", "files")).sort((a, b) => b.mtime - a.mtime);
  const chooser = h("input", { type: "file", multiple: true, hidden: true, onchange: () => upload(chooser.files) });
  $("files-tools").replaceChildren(chooser, button("upload", t("Upload files"), { className: "outline", onclick: () => chooser.click() }));
  $("files").replaceChildren(
    h("p", { className: "lead" }, t("What tasks download and save, and what you give them. Tasks that may use your logins share one folder. Tasks without logins have one of their own, called without-logins, so that files from unknown sites stay apart from yours.")),
    files.length
      ? h("table", {},
          h("thead", {}, h("tr", {}, h("th", {}, t("Name")), h("th", { className: "num" }, t("Size")), h("th", { className: "num when" }, t("Changed")), h("th", {}, h("span", { className: "sr" }, t("Actions"))))),
          h("tbody", {}, files.map(row)))
      : h("div", { className: "panel" }, blank("folder", t("No files yet"), t("Downloads and everything a task saves appear here. Drop files here to use them in a task."))));
});

function row(file) {
  const download = () => save(`/api/${url(file.path)}`, fileName(file.path));
  const more = actions(button("ellipsis", t`More about ${file.path}`, { bare: true }), () => [
    { icon: "download", label: t("Download"), run: download },
    { icon: "trash", label: t("Delete"), danger: true, run: attempt(async () => {
      if (!await sure(t("Delete this file?"), t`${file.path} will be gone for all tasks.`, t("Delete"))) return;
      await api("DELETE", url(file.path));
      showFiles();
    }) },
  ]);
  return h("tr", {}, h("td", {}, h("button", { type: "button", className: "name", title: t`Open ${file.path}`, onclick: () => openFile(file.path) }, icon(fileIcon(file.path)), h("span", {}, file.path))),
    h("td", { className: "num" }, size(file.size)),
    h("td", { className: "num when" }, new Date(file.mtime * 1000).toLocaleString(locale, { dateStyle: "medium", timeStyle: "short" })),
    h("td", { className: "num" }, more));
}

const upload = attempt(async (list) => {
  for (const file of list) await api("PUT", url(file.name), file);
  showFiles();
});

export function initFiles() { dropZone($("files"), upload); }
