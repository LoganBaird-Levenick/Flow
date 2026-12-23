// Saved logins, and the sites where the user's browser is signed in.
import { importFile } from "./bring.js";
import { actions, blank, dialog, field, segments, select, sure } from "./controls.js";
import { detailsBlock } from "./details.js";
import { $, api, attempt, button, h, icon, remember, toast } from "./dom.js";
import { locale, plural, t } from "./words.js";

const FIRST = 12; // how many are shown before "Show all"

export const showLogins = attempt(async () => {
  const [saved, mailbox, manager, details] = await Promise.all(["logins", "mailbox", "manager", "details"].map((path) => api("GET", path)));
  let sites = [], trouble = "";
  try { sites = await api("GET", "browser/sites"); } catch (error) { trouble = error.message; }
  const known = new Set(saved.map((login) => login.site));
  $("logins").replaceChildren(
    h("header", { className: "page-head" }, h("h1", { id: "logins-title" }, t("Logins")), h("div", { className: "row" },
      h("button", { type: "button", className: "outline", onclick: () => importFile(showLogins, ".csv,text/csv") }, icon("upload"), t("Import passwords")),
      h("button", { type: "button", className: "primary", onclick: () => edit({}) }, icon("plus"), t("Add login")))),
    h("p", { className: "lead" }, t("With these, tasks can work on sites that need you to sign in. You decide for each task whether it may use them.")),
    h("section", { className: "block" }, h("h2", {}, t("Saved logins")),
      saved.length ? list(saved, savedItem, (login) => `${login.site} ${login.username}`)
        : h("div", { className: "panel" }, blank("key-round", t("No saved logins"), t("Save one, and Flow signs in by itself when a task needs it. Your passwords are typed in by the sandbox: the model never sees them."))),
      h("div", { className: "callout plain" }, icon("shield-check"), h("p", {}, t("Passwords and passkeys are encrypted on this computer, and only used on the site they belong to. No model gets to see them, and none of the agent's code runs while Flow signs in.")))),
    detailsBlock(details, showLogins),
    h("section", { className: "block" }, h("h2", {}, t("Help with signing in")), h("div", { className: "panel" }, passkeyItem(), mailboxItem(mailbox), managerItem(manager))),
    h("section", { className: "block" }, h("div", { className: "block-head" }, h("h2", {}, t("Signed in")), h("a", { className: "button outline", href: "#/browser/bring" }, icon("puzzle"), t("Bring over from my browser"))),
      h("p", {}, t`Sites that your browser in Flow has a session for. Sign in to more in ${h("a", { href: "#/browser" }, t("your browser"))}.`),
      trouble ? h("p", { className: "problem" }, trouble)
        : sites.length ? list(sites.toSorted((a, b) => b.login - a.login || a.site.localeCompare(b.site)), (site) => siteItem(site, known), (site) => site.site)
          : h("div", { className: "panel" }, blank("cookie", t("Not signed in anywhere"), t("Open your browser and sign in, or bring your sessions over from the browser you use every day."), h("a", { className: "button outline", href: "#/browser" }, t("Open your browser"))))));
});

// -- what helps with signing in -----------------------------------------------------------

const helper = (picture, title, text, ...more) => h("div", { className: "item wraps" }, icon(picture), h("span", {}, h("strong", {}, title), h("small", {}, text)), ...more);

function passkeyItem() {
  return helper("user-key", t("Passkeys"), t("Make one for Flow in the settings of your account, in your browser here. Flow keeps it and signs in with it, also where there is no password any more."),
    h("button", { type: "button", className: "outline", onclick: () => { remember("flow-passkeys", true); location.hash = "#/browser"; } }, t("Add a passkey")));
}

function mailboxItem(box) {
  const change = () => editMailbox(box);
  return helper("mail", t("Codes from your mail"), box.username ? t`Read from ${box.username} while Flow signs in` : t("When a site mails you a code to confirm a sign-in, Flow can take it from your mailbox."),
    box.username ? actions(button("ellipsis", t("More about your mailbox"), { bare: true }), () => [
      { icon: "pencil", label: t("Edit"), run: change },
      { icon: "trash", label: t("Disconnect"), danger: true, run: attempt(async () => { await api("DELETE", "mailbox"); showLogins(); }) },
    ]) : h("button", { type: "button", className: "outline", onclick: change }, t("Connect")));
}

const REACHED = { ask: t("Asks you on your computer for each login"), vault: t("Looks up logins while “bw serve” is running") };

function managerItem(manager) {
  const change = () => editManager(manager);
  return helper("vault", t("Bitwarden"), REACHED[manager.kind] || t("Flow can ask your password manager for the one login that a task needs. It does not keep it."),
    manager.kind ? actions(button("ellipsis", t("More about Bitwarden"), { bare: true }), () => [
      { icon: "pencil", label: t("Connect in another way"), run: change },
      { icon: "trash", label: t("Disconnect"), danger: true, run: attempt(async () => { await api("DELETE", "manager"); showLogins(); }) },
    ]) : h("button", { type: "button", className: "outline", onclick: change }, t("Connect")));
}

function editMailbox(box) {
  dialog(t("Codes from your mail"), (close) => {
    const input = (name, props = {}) => h("input", { value: box[name] || "", spellcheck: false, autocapitalize: "off", autocomplete: "off", ...props });
    const username = input("username", { required: true, placeholder: "you@example.com", inputMode: "email" });
    const password = h("input", { type: "password", autocomplete: "new-password", required: !box.username, placeholder: box.username ? t("Saved. Leave empty to keep it.") : "" });
    const host = input("host", { placeholder: t("Known for most addresses") }), port = input("port", { placeholder: "993", inputMode: "numeric" });
    const security = select([["ssl", "TLS"], ["starttls", "STARTTLS"], ["none", t("None")]], box.security || "ssl");
    return h("form", { className: "fields", onsubmit: attempt(async (event) => {
      event.preventDefault();
      const go = event.submitter;
      if (go) go.disabled = true;
      try {
        await api("PUT", "mailbox", { username: username.value.trim(), password: password.value, host: host.value.trim(), port: port.value.trim(), security: security.value });
      } finally { if (go) go.disabled = false; }
      close();
      toast(t("Connected"), "mail");
      showLogins();
    }) },
      h("p", { className: "wide" }, t("Flow looks for a new mail from the site while it signs in there, and types in the code. It reads only then, changes nothing, and no model gets to see your mail.")),
      field(t("Mail address"), username, null, "wide"),
      field(t("Password"), password, t("Gmail, iCloud, Yahoo and others want an app password here. You make one in the security settings of your account. Outlook.com does not offer this."), "wide"),
      h("details", { className: "wide", open: Boolean(box.host) }, h("summary", { className: "hint" }, t("Mail server")),
        h("div", { className: "fields" }, field(t("Server (IMAP)"), host, null, "wide"), field(t("Port"), port), field(t("Encryption"), security))),
      h("footer", { className: "wide" }, h("button", { type: "button", className: "outline", onclick: close }, t("Cancel")), h("button", { className: "primary" }, t("Connect"))));
  });
}

function editManager(manager) {
  dialog(t("Connect Bitwarden"), (close) => {
    const token = h("input", { autocomplete: "off", spellcheck: false, placeholder: t("ABC-DEF-GHI") });
    const address = h("input", { value: manager.address || "", spellcheck: false, placeholder: "http://host.docker.internal:8087" });
    const command = (text) => h("code", {}, text);
    const ask = h("div", { className: "fields wide" },
      h("ol", { className: "steps wide" },
        h("li", {}, h("div", {}, h("p", {}, t`Install Bitwarden's tools ${command("bw")} and ${command("aac")} on your computer, and sign in with ${command("bw login")}.`))),
        h("li", {}, h("div", {}, h("p", {}, t`Run ${command("aac listen")}. It asks you there each time Flow needs a login, so it has to be running.`))),
        h("li", {}, h("div", {}, h("p", {}, t("Enter the code that it shows."))))),
      field(t("Pairing code"), token, t("Bitwarden calls this “Agent Access”, and it is an early preview. The login travels encrypted through Bitwarden's server."), "wide"));
    const vault = h("div", { className: "fields wide" },
      h("p", { className: "wide" }, t`Works with Bitwarden and Vaultwarden. Run ${command("bw unlock")} and then ${command("bw serve --hostname all")} on your computer. As long as it runs, Flow and every other program that reaches it can look up all your logins without asking.`),
      field(t("Address"), address, null, "wide"));
    const way = segments(t("How"), [["ask", t("Asks me each time")], ["vault", t("Unlocked vault")]], manager.kind || (manager.can_ask ? "ask" : "vault"), (kind) => show(kind));
    const show = (kind) => { ask.hidden = kind !== "ask"; vault.hidden = kind !== "vault"; };
    show(way.value);
    return h("form", { className: "fields", onsubmit: attempt(async (event) => {
      event.preventDefault();
      const go = event.submitter;
      if (go) go.disabled = true;
      try {
        await api("PUT", "manager", { kind: way.value, token: token.value.trim(), address: address.value.trim() });
      } finally { if (go) go.disabled = false; }
      close();
      toast(t("Connected to Bitwarden"), "vault");
      showLogins();
    }) },
      h("div", { className: "wide" }, way), ask, vault,
      h("footer", { className: "wide" }, h("button", { type: "button", className: "outline", onclick: close }, t("Cancel")), h("button", { className: "primary" }, t("Connect"))));
  });
}

/** A long list is shown in part, and can be searched. */
function list(items, make, words) {
  const box = h("div", { className: "panel" });
  let all = false, search = "";
  const finder = items.length > FIRST ? h("label", { className: "search" }, icon("search"), h("input", { type: "search", placeholder: t("Search"), "aria-label": t("Search this list"), oninput: (event) => { search = event.target.value.toLowerCase(); show(); } })) : null;
  function show() {
    const found = items.filter((item) => words(item).toLowerCase().includes(search));
    const visible = all || search ? found : found.slice(0, FIRST);
    box.replaceChildren(...visible.map(make), ...(visible.length < found.length ? [h("button", { type: "button", className: "quiet more", onclick: () => { all = true; show(); } }, t`Show all ${found.length}`)] : []),
      ...(found.length ? [] : [h("p", { className: "empty" }, t("Nothing matches."))]));
  }
  show();
  return h("div", { className: "stack" }, finder, box);
}

function savedItem(login) {
  const more = actions(button("ellipsis", t`More about ${login.site}`, { bare: true }), () => [
    { icon: "pencil", label: t("Edit"), run: () => edit(login) },
    { icon: "trash", label: t("Delete"), danger: true, run: attempt(async () => {
      if (!await sure(t("Delete this login?"), login.username ? t`Flow forgets the password of ${login.username} on ${login.site}.` : t`Flow forgets the password of this account on ${login.site}.`, t("Delete"))) return;
      await api("DELETE", `logins/${login.id}`);
      showLogins();
    }) },
  ]);
  return h("div", { className: "item" }, h("span", { className: "letter", "aria-hidden": "true" }, login.site[0]),
    h("span", {}, h("strong", {}, login.site), h("small", {}, login.username || t("No user name"))),
    login.passkeys ? h("span", { className: "tag", title: t("Flow signs in with it, and with nothing to type") }, t("Passkey")) : null,
    login.has_password || login.passkeys ? null : h("span", { className: "tag", title: t("The site mails a code instead") }, t("No password")),
    login.has_code ? h("span", { className: "tag", title: t("Flow makes the codes of the second factor itself") }, t("2-step")) : null,
    login.used ? h("small", { className: "hint" }, t`Used ${new Date(login.used * 1000).toLocaleDateString(locale)}`) : null, more);
}

function siteItem(site, known) {
  return h("div", { className: "item" }, h("span", { className: "letter", "aria-hidden": "true" }, site.site[0]),
    h("span", {}, h("strong", {}, site.site), h("small", {}, site.login ? t("Probably signed in") : plural(site.cookies, "1 cookie, probably not signed in", "{0} cookies, probably not signed in"))),
    known.has(site.site) ? h("span", { className: "tag" }, t("Login saved")) : null,
    site.fresh ? h("span", { className: "tag good", title: t`The extension last sent this session on ${new Date(site.fresh * 1000).toLocaleString(locale)}` }, icon("refresh-cw"), t("Kept fresh")) : null,
    h("button", { type: "button", className: "quiet", onclick: attempt(async () => {
      if (site.login && !await sure(t`Sign out of ${site.site}?`, t("This removes its cookies from your browser in Flow. Your other browsers are not affected."), t("Sign out"))) return;
      await api("DELETE", `browser/sites/${encodeURIComponent(site.site)}`);
      showLogins();
    }) }, icon(site.login ? "log-out" : "trash"), site.login ? t("Sign out") : t("Remove")));
}

function edit(login) {
  dialog(login.id ? t("Edit login") : t("Add login"), (close) => {
    const site = h("input", { value: login.site || "", required: true, placeholder: "example.com", autocapitalize: "off", spellcheck: false });
    const username = h("input", { value: login.username || "", autocomplete: "off", autocapitalize: "off", spellcheck: false });
    const password = h("input", { type: "password", autocomplete: "new-password", placeholder: login.has_password ? t("Saved. Leave empty to keep it.") : t("Leave empty if the site mails you a code") });
    const url = h("input", { value: login.url || "", placeholder: t("Found automatically"), spellcheck: false });
    const code = h("input", { type: "password", autocomplete: "off", placeholder: login.has_code ? t("Saved. Leave empty to keep it.") : t("Not set"), spellcheck: false });
    const eye = button("eye", t("Show the password"), { bare: true, onclick: () => {
      password.type = password.type === "password" ? "text" : "password";
      eye.replaceChildren(icon(password.type === "password" ? "eye" : "eye-off"));
    } });
    return h("form", { className: "fields", onsubmit: attempt(async (event) => {
      event.preventDefault();
      const body = { id: login.id, site: site.value, username: username.value, url: url.value };
      if (password.value) body.password = password.value;
      else if (!login.has_password) body.no_password = true;
      if (code.value) body.code = code.value;
      const { site: saved } = await api("POST", "logins", body);
      close();
      toast(t`Saved for ${saved}`, "key-round");
      if ($("logins").isConnected) showLogins();
    }) },
      field(t("Site"), site, null, "wide"),
      field(t("User name or email"), username, null, "wide"),
      field(t("Password"), h("div", { className: "row" }, password, eye), null, "wide"),
      h("details", { className: "wide", open: Boolean(login.url || login.has_code) }, h("summary", { className: "hint" }, t("More")),
        h("div", { className: "fields" },
          field(t("Page with the sign-in form"), url, t("Only needed if Flow does not find it."), "wide"),
          field(t("Key for 2-step codes"), code, t("The secret that sites show when you set up an authenticator app. Flow then makes the codes itself. This gives up the protection of a second device."), "wide"))),
      h("footer", { className: "wide" }, h("button", { type: "button", className: "outline", onclick: close }, t("Cancel")), h("button", { className: "primary" }, t("Save"))));
  });
}
