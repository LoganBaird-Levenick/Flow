// Files in the shared workspace.
import { $, api, attempt, h } from "./dom.js";

const size = (bytes) => {
  const units = ["B", "KB", "MB", "GB"];
  let n = 0;
  for (; bytes >= 1000 && n < 3; n++) bytes /= 1000;
  return `${n && bytes < 10 ? bytes.toFixed(1) : Math.round(bytes)} ${units[n]}`;
};
const url = (path) => `files/${path.split("/").map(encodeURIComponent).join("/")}`;

export const showFiles = attempt(async () => {
  const files = (await api("GET", "files")).sort((a, b) => b.mtime - a.mtime);
  const picker = h("input", { type: "file", multiple: true, hidden: true, onchange: () => upload(picker.files) });
  $("files-tools").replaceChildren(picker, h("button", { className: "outline", onclick: () => picker.click() }, "Upload files"));
  $("files").replaceChildren(
    h("p", { className: "hint" }, "Everything in /workspace. All tasks and browsers share these files."),
    files.length
      ? h("table", {},
          h("thead", {}, h("tr", {}, h("th", {}, "Name"), h("th", { className: "num" }, "Size"), h("th", { className: "num when" }, "Changed"), h("th"))),
          h("tbody", {}, files.map((file) => h("tr", {},
            h("td", {}, h("a", { href: `/api/${url(file.path)}`, download: file.path.split("/").pop() }, file.path)),
            h("td", { className: "num" }, size(file.size)),
            h("td", { className: "num when" }, new Date(file.mtime * 1000).toLocaleString([], { dateStyle: "short", timeStyle: "short" })),
            h("td", { className: "num" }, h("button", { className: "quiet", "aria-label": `Delete ${file.path}`, onclick: attempt(async () => { await api("DELETE", url(file.path)); showFiles(); }) }, "Delete"))))))
      : h("p", { className: "empty" }, "No files yet. Downloads and everything a task saves appear here. Drop files here to use them in a task."));
});

const upload = attempt(async (list) => {
  for (const file of list) await api("PUT", url(file.name), file);
  showFiles();
});

export function initFiles() {
  const area = $("files");
  for (const type of ["dragenter", "dragover"]) area.addEventListener(type, (e) => { e.preventDefault(); area.classList.add("drop"); });
  for (const type of ["dragleave", "drop"]) area.addEventListener(type, (e) => { e.preventDefault(); area.classList.remove("drop"); });
  area.addEventListener("drop", (e) => upload(e.dataTransfer.files));
}
