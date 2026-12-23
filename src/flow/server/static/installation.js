// This installation: what it is made of, how it stays fresh, what it deletes, and backups.
import { dialog, field, select } from "./controls.js";
import { api, attempt, button, copy, h, icon, toast, who } from "./dom.js";

const OLD_DAYS = 45; // a browser gets security fixes every week or two
const KEEP = { 0: "Never", 7: "After a week", 30: "After a month", 90: "After three months", 365: "After a year" };

const age = (days) => (days < 1 ? "from today" : days === 1 ? "one day old" : `${days} days old`);

export const showInstallation = attempt(async (render, { sandbox, version }) => {
  if (!sandbox) return render(h("div", { className: "callout" }, icon("circle-exclamation-point"), h("p", {}, "The sandbox is not running. See ./flow logs.")));
  const { keep_days: keepDays, choices } = await api("GET", "upkeep");
  const days = sandbox.chrome_built ? Math.max(0, Math.floor((Date.now() / 1000 - sandbox.chrome_built) / 86400)) : null;
  const facts = [
    ["Flow", `Version ${version}`],
    ["Browser", [sandbox.chrome?.replace("Chrome/", "Chromium ") || "Starting", days === null ? "" : `, ${age(days)}`].join("")],
    ["Browsers at the same time", `Up to ${sandbox.max_browsers}`, "Depends on the memory of the sandbox. Set FLOW_SANDBOX_MEMORY or FLOW_MAX_BROWSERS to change it."],
    ["Around the browsers", sandbox.machine ? "A virtual machine" : "A container", sandbox.machine ? "With a system of its own, apart from that of this computer." : "On Linux, ./flow up --vm puts them into a small virtual machine, which is a stronger wall."],
    ["Browser's own sandbox", sandbox.chrome_sandbox ? "On" : "Not available", sandbox.chrome_sandbox ? "" : "This host does not allow it, so only the container separates web pages from the system. See docs/security.md."],
    ["Your local network", sandbox.firewall === "on" ? "Out of reach for browsers and Python" : "Reachable"],
    ["Internet access of Python", sandbox.repl_network === "on" ? "On" : "Off"],
  ];
  render(
    days > OLD_DAYS ? h("div", { className: "callout" }, icon("circle-exclamation-point"), h("p", {}, `The browser is ${age(days)}. Chromium gets security fixes every week or two, so an update is worth it: ./flow update`)) : null,
    h("section", { className: "block" }, h("dl", { className: "panel facts-list" }, facts.map(([name, value, hint]) => h("div", {}, h("dt", {}, name), h("dd", {}, value, hint ? h("small", {}, hint) : null))))),
    h("section", { className: "block" }, h("h2", {}, "Updates"),
      h("p", {}, "This gets the newest Flow and the newest Chromium. Your tasks, logins and files stay."),
      h("div", { className: "snippet" }, h("pre", {}, "./flow update"), button("copy", "Copy the command", { bare: true, onclick: () => copy("./flow update") }))),
    h("section", { className: "block" }, h("h2", {}, "Backup"),
      h("p", {}, `One file with your settings, ${who.first ? "model keys, " : ""}saved logins, routines, and the cookies and bookmarks of your browser. It is locked with a password. Tasks and files are not in it, and neither is anything of the other people here.`),
      h("div", { className: "row" }, button("download", "Save a backup", { className: "outline", onclick: save }), button("rotate-ccw", "Restore one", { className: "outline", onclick: restore }))),
    h("section", { className: "block" }, h("h2", {}, "Clean-up"),
      h("div", { className: "panel pad" }, field("Delete finished tasks", select(choices.map((value) => [value, KEEP[value]]), keepDays, attempt(async (value) => {
        const { deleted } = await api("PUT", "upkeep", { keep_days: Number(value) });
        toast(deleted ? `Saved. ${deleted} old task${deleted > 1 ? "s were" : " was"} deleted.` : "Saved");
      })), "Counted from when you last used them. Files that they saved stay, and so do routines."))));
});

const password = (props) => h("input", { type: "password", autocomplete: "new-password", required: true, minLength: 8, ...props });
const footer = (close, action) => h("footer", { className: "wide" }, h("button", { type: "button", className: "outline", onclick: close }, "Cancel"), h("button", { className: "primary" }, action));

function save() {
  dialog("Save a backup", (close) => {
    const first = password(), again = password();
    return h("form", { className: "fields", onsubmit: attempt(async (event) => {
      event.preventDefault();
      if (first.value !== again.value) throw new Error("These are two different passwords.");
      const link = h("a", { href: URL.createObjectURL(await api("POST", "backup", { password: first.value })), download: `flow-${new Date().toISOString().slice(0, 10)}.backup` });
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 60000);
      close();
      toast("Saved to your downloads");
    }) },
    h("p", { className: "wide" }, "Choose a password for the file. Without it, nobody can read the backup, and that includes you."),
    field("Password", first, "At least 8 characters."), field("Once more", again), footer(close, "Save"));
  });
}

function restore() {
  dialog("Restore a backup", (close) => {
    const file = h("input", { type: "file", required: true }), key = password({ autocomplete: "off" });
    return h("form", { className: "fields", onsubmit: attempt(async (event) => {
      event.preventDefault();
      const count = await api("POST", "restore", new Blob([`${JSON.stringify({ password: key.value })}\n`, file.files[0]]));
      close();
      toast(`Restored: ${Object.entries(count).map(([what, number]) => `${number} ${what}`).join(", ")}`);
      for (const name of ["flow-learn", "flow-changed"]) dispatchEvent(new Event(name));
    }) },
    h("p", { className: "wide" }, "What is in the backup is added to what is here. The same logins, models and routines are replaced."),
    field("File", file, null, "wide"), field("Password", key, null, "wide"), footer(close, "Restore"));
  });
}
