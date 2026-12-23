// Bring logins, bookmarks and settings over from another browser.
import { $, api, attempt, button, copy, dropZone, h, icon, toast } from "./dom.js";

const count = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

/** What an import has done, in words. */
function importWords(result) {
  const parts = [];
  if (result.passwords) {
    const { added, updated, skipped } = result.passwords;
    parts.push(`${count(added, "login")} added${updated ? `, ${updated} updated` : ""}${skipped ? `, ${skipped} left out because they are incomplete` : ""}`);
  }
  if (result.cookies) parts.push(`sessions of ${count(result.cookies.sites, "site")} brought over`);
  if (result.bookmarks) parts.push(result.bookmarks.added ? `${count(result.bookmarks.added, "bookmark")} added` : "all bookmarks were there already");
  if (result.settings) parts.push("settings applied");
  const text = parts.join(", ") || "nothing new";
  return text[0].toUpperCase() + text.slice(1);
}

export const take = attempt(async (files, done) => {
  for (const file of files) {
    if (file.size > 30e6) throw new Error(`${file.name} is too large for a list of logins or bookmarks.`);
    toast(importWords(await api("POST", "import/file", { text: await file.text() })));
  }
  if (/csv/.test([...files].map((file) => file.name).join())) toast("Delete the exported file now: anyone who has it can read your passwords.", "shield-check");
  done?.();
});

export function importFile(done, accept = ".csv,.json,.txt,.html,.htm") {
  const input = h("input", { type: "file", multiple: true, accept, onchange: () => take(input.files, done) });
  input.click();
}

export const showBring = attempt(async (box) => {
  const { address, import_token: token } = await api("GET", "connections");
  const code = `${address}/#${token}`;
  const zone = h("div", { className: "take" }, icon("upload"), h("strong", {}, "Drop an exported file here"),
    h("p", {}, "Passwords as CSV, bookmarks as HTML, cookies as cookies.txt or JSON. Flow finds out what it is."),
    h("button", { type: "button", className: "outline", onclick: () => importFile() }, "Choose a file"));
  dropZone(zone, take);
  box.replaceChildren(h("div", { className: "column wide" },
    h("section", { className: "block" }, h("h2", {}, "With the extension"),
      h("p", {}, "It copies what you choose from the Chrome, Edge or Brave you use every day: the sites where you are signed in, your bookmarks, languages, time zone, zoom and theme."),
      h("ol", { className: "steps panel pad" },
        h("li", {}, h("div", {}, h("p", {}, "In your browser, open ", h("code", {}, "chrome://extensions"), ", switch on developer mode, choose “Load unpacked” and select the folder ", h("code", {}, "extension"), " in Flow's folder."))),
        h("li", {}, h("div", {}, h("p", {}, "Click Flow in the list of extensions, then “Connect to Flow”, and paste this code:"),
          h("div", { className: "snippet" }, h("pre", { id: "import-code" }, code), button("copy", "Copy the code", { bare: true, onclick: () => copy(code) })))),
        h("li", {}, h("div", {}, h("p", {}, "Choose what to bring over. Nothing is copied before you have chosen it, and it goes to this computer only."))))),
    h("section", { className: "block" }, h("h2", {}, "From a file"),
      h("p", {}, "Extensions cannot read saved passwords. Export them from your browser or password manager instead: in Chrome, under Google Password Manager, Settings, Export passwords."), zone)));
});

const bringing = () => $("import-code");
