// This installation: what it is made of, how it stays fresh, what it deletes, and backups.
import { dialog, field, select } from "./controls.js";
import { api, attempt, button, copy, h, icon, toast, who } from "./dom.js";
import { plural, t } from "./words.js";

const OLD_DAYS = 45; // a browser gets security fixes every week or two
const KEEP = { 0: t("Never"), 7: t("After a week"), 30: t("After a month"), 90: t("After three months"), 365: t("After a year") };

const age = (days) => (days < 1 ? t("from today") : plural(days, "one day old", "{0} days old"));

export const showInstallation = attempt(async (render, { sandbox, version }) => {
  if (!sandbox) return render(h("div", { className: "callout" }, icon("circle-exclamation-point"), h("p", {}, t("The sandbox is not running. See ./flow logs."))));
  const { keep_days: keepDays, choices } = await api("GET", "upkeep");
  const days = sandbox.chrome_built ? Math.max(0, Math.floor((Date.now() / 1000 - sandbox.chrome_built) / 86400)) : null;
  const chrome = sandbox.regular;
  const way = !chrome ? "" : chrome.in_use ? t("It comes from Google, and Flow looks for a newer one every day.")
    : !chrome.wanted ? t("Regular Chrome is switched off with FLOW_BROWSER.")
      : chrome.done !== null ? t`Regular Chrome is on its way from Google (${Math.round(chrome.done * 100)}%). Until then, Flow works with Chromium.`
        : chrome.trouble ? t`Regular Chrome could not be fetched, so Flow works with Chromium and tries again. ${chrome.trouble}`
          : t("Regular Chrome is here. Your browser changes to it once its tabs are closed, or when Flow starts again.");
  const facts = [
    [t("Flow"), t`Version ${version}`],
    [t("Browser"), [sandbox.chrome?.replace("/", " ").replace("Chrome", chrome?.in_use ? "Chrome" : "Chromium") || t("Starting"), days === null ? "" : age(days)].filter(Boolean).join(", "), way],
    [t("Browsers at the same time"), t`Up to ${sandbox.max_browsers}`, t("Depends on the memory of the sandbox. Set FLOW_SANDBOX_MEMORY or FLOW_MAX_BROWSERS to change it.")],
    [t("Around the browsers"), sandbox.machine ? t("A virtual machine") : t("A container"), sandbox.machine ? t("With a system of its own, apart from that of this computer.") : t("On Linux, ./flow up --vm puts them into a small virtual machine, which is a stronger wall.")],
    [t("Browser's own sandbox"), sandbox.chrome_sandbox ? t("On") : t("Not available"), sandbox.chrome_sandbox ? "" : t("This host does not allow it, so only the container separates web pages from the system. See docs/security.md.")],
    [t("Your local network"), sandbox.firewall === "on" ? t("Out of reach for browsers and Python") : t("Reachable")],
    [t("Internet access of Python"), sandbox.repl_network === "on" ? t("On") : t("Off")],
  ];
  render(
    days > OLD_DAYS ? h("div", { className: "callout" }, icon("circle-exclamation-point"), h("p", {}, t`The browser is ${days} days old. It gets security fixes every week or two, so an update is worth it: ./flow update`)) : null,
    h("section", { className: "block" }, h("dl", { className: "panel facts-list" }, facts.map(([name, value, hint]) => h("div", {}, h("dt", {}, name), h("dd", {}, value, hint ? h("small", {}, hint) : null))))),
    h("section", { className: "block" }, h("h2", {}, t("Updates")),
      h("p", {}, t("This gets the newest Flow and starts the newest browser. Your tasks, logins and files stay.")),
      h("div", { className: "snippet" }, h("pre", {}, "./flow update"), button("copy", t("Copy the command"), { bare: true, onclick: () => copy("./flow update") }))),
    h("section", { className: "block" }, h("h2", {}, t("Backup")),
      h("p", {}, who.first ? t("One file with your settings, model keys, saved logins, routines, and the cookies and bookmarks of your browser. It is locked with a password. Tasks and files are not in it, and neither is anything of the other people here.") : t("One file with your settings, saved logins, routines, and the cookies and bookmarks of your browser. It is locked with a password. Tasks and files are not in it, and neither is anything of the other people here.")),
      h("div", { className: "row" }, button("download", t("Save a backup"), { className: "outline", onclick: save }), button("rotate-ccw", t("Restore one"), { className: "outline", onclick: restore }))),
    h("section", { className: "block" }, h("h2", {}, t("Clean-up")),
      h("div", { className: "panel pad" }, field(t("Delete finished tasks"), select(choices.map((value) => [value, KEEP[value]]), keepDays, attempt(async (value) => {
        const { deleted } = await api("PUT", "upkeep", { keep_days: Number(value) });
        toast(deleted ? plural(deleted, "Saved. One old task was deleted.", "Saved. {0} old tasks were deleted.") : t("Saved"));
      })), t("Counted from when you last used them. Files that they saved stay, and so do routines.")))));
});

const password = (props) => h("input", { type: "password", autocomplete: "new-password", required: true, minLength: 8, ...props });
const footer = (close, action) => h("footer", { className: "wide" }, h("button", { type: "button", className: "outline", onclick: close }, t("Cancel")), h("button", { className: "primary" }, action));

function save() {
  dialog(t("Save a backup"), (close) => {
    const first = password(), again = password();
    return h("form", { className: "fields", onsubmit: attempt(async (event) => {
      event.preventDefault();
      if (first.value !== again.value) throw new Error(t("These are two different passwords."));
      const link = h("a", { href: URL.createObjectURL(await api("POST", "backup", { password: first.value })), download: `flow-${new Date().toISOString().slice(0, 10)}.backup` });
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 60000);
      close();
      toast(t("Saved to your downloads"));
    }) },
    h("p", { className: "wide" }, t("Choose a password for the file. Without it, nobody can read the backup, and that includes you.")),
    field(t("Password"), first, t("At least 8 characters.")), field(t("Once more"), again), footer(close, t("Save")));
  });
}

function restore() {
  dialog(t("Restore a backup"), (close) => {
    const file = h("input", { type: "file", required: true }), key = password({ autocomplete: "off" });
    return h("form", { className: "fields", onsubmit: attempt(async (event) => {
      event.preventDefault();
      const count = await api("POST", "restore", new Blob([`${JSON.stringify({ password: key.value })}\n`, file.files[0]]));
      close();
      toast(t`Restored: ${Object.entries(count).map(([what, number]) => `${number} ${what}`).join(", ")}`);
      for (const name of ["flow-learn", "flow-changed"]) dispatchEvent(new Event(name));
    }) },
    h("p", { className: "wide" }, t("What is in the backup is added to what is here. The same logins, models and routines are replaced.")),
    field(t("File"), file, null, "wide"), field(t("Password"), key, null, "wide"), footer(close, t("Restore")));
  });
}
