// What can be done with an answer: keep it, look at its files, watch how it came about, do it again.
import { actions } from "./controls.js";
import { api, attempt, button, copy, h, icon } from "./dom.js";
import { playFilm } from "./film.js";
import { fileIcon, fileName, openFile, save } from "./viewer.js";

export const startAgain = attempt(async (id) => {
  const session = await api("POST", `sessions/${id}/again`);
  location.hash = `#/task/${session.id}`;
});

/** Back to the start page, with everything filled in as it was. */
export const changeAndStart = attempt(async (id, text) => {
  const { fillIn } = await import("./home.js");
  fillIn({ ...await api("GET", `sessions/${id}`), text });
});

export const saveAs = (id, format) => save(`/api/sessions/${id}/page?format=${format}`);

/** Those files that an answer names and that are there. */
async function filesIn(text) {
  const files = await api("GET", "files").catch(() => []);
  const newest = new Map();
  for (const file of files.sort((a, b) => a.mtime - b.mtime)) {
    const name = fileName(file.path);
    if (name.length > 3 && name.includes(".") && text.includes(name)) newest.set(name, file.path);
  }
  return [...newest.values()].slice(-8);
}

/** A row below the last answer. `first` is what the user asked for at the beginning. */
export function answerTools({ id, text, first, acted, rows }) {
  const files = h("div", { className: "answer-files", hidden: true });
  filesIn(text).then((found) => {
    files.hidden = !found.length;
    files.replaceChildren(...found.map((path) => h("button", { type: "button", className: "outline", title: `Open ${path}`, onclick: () => openFile(path) }, icon(fileIcon(path)), h("span", {}, fileName(path)))));
  });
  return h("div", { className: "answer-tools" }, files, h("div", { className: "row" },
    button("copy", "Copy", { className: "quiet", onclick: () => copy(text) }),
    actions(button("file-down", "Save", { className: "quiet" }), () => [
      { icon: "file-text", label: "As a PDF", hint: "To print or to send", run: () => saveAs(id, "pdf") },
      { icon: "globe", label: "As a web page", hint: "One file, with its sources", run: () => saveAs(id, "html") },
    ]),
    acted ? button("film", "Watch", { className: "quiet", title: "See what happened, step by step", onclick: () => playFilm(id) }) : null,
    actions(button("rotate-ccw", "Again", { className: "quiet" }), () => [
      { icon: "play", label: "Just like this", hint: rows ? "The same task for the same table" : "The same task and the same choices", run: () => startAgain(id) },
      rows ? null : { icon: "pencil", label: "With changes", hint: "You can edit it before the start", run: () => changeAndStart(id, first) },
    ])));
}
