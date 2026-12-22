// Saved logins, and the sites where the user's browser is signed in.
import { importFile } from "./bring.js";
import { actions, blank, dialog, field, sure } from "./controls.js";
import { $, api, attempt, button, h, icon, toast } from "./dom.js";

const FIRST = 12; // how many are shown before "Show all"

export const showLogins = attempt(async () => {
  const saved = await api("GET", "logins");
  let sites = [], trouble = "";
  try { sites = await api("GET", "browser/sites"); } catch (error) { trouble = error.message; }
  const known = new Set(saved.map((login) => login.site));
  $("logins").replaceChildren(
    h("header", { className: "page-head" }, h("h1", { id: "logins-title" }, "Logins"), h("div", { className: "row" },
      h("button", { type: "button", className: "outline", onclick: () => importFile(showLogins, ".csv,text/csv") }, icon("upload"), "Import passwords"),
      h("button", { type: "button", className: "primary", onclick: () => edit({}) }, icon("plus"), "Add login"))),
    h("p", { className: "lead" }, "With these, tasks can work on sites that need you to sign in. You decide for each task whether it may use them."),
    h("section", { className: "block" }, h("h2", {}, "Saved logins"),
      saved.length ? list(saved, savedItem, (login) => `${login.site} ${login.username}`)
        : h("div", { className: "panel" }, blank("key-round", "No saved logins", "Save one, and Flow signs in by itself when a task needs it. Your passwords are typed in by the sandbox: the model never sees them.")),
      h("div", { className: "callout plain" }, icon("shield-check"), h("p", {}, "Passwords are encrypted on this computer, and only used on the site they belong to. No model gets to see them, and none of the agent's code runs while Flow signs in."))),
    h("section", { className: "block" }, h("div", { className: "block-head" }, h("h2", {}, "Signed in"), h("a", { className: "button outline", href: "#/browser/bring" }, icon("puzzle"), "Bring over from my browser")),
      h("p", {}, "Sites that your browser in Flow has a session for. Sign in to more in ", h("a", { href: "#/browser" }, "your browser"), "."),
      trouble ? h("p", { className: "problem" }, trouble)
        : sites.length ? list(sites.toSorted((a, b) => b.login - a.login || a.site.localeCompare(b.site)), (site) => siteItem(site, known), (site) => site.site)
          : h("div", { className: "panel" }, blank("cookie", "Not signed in anywhere", "Open your browser and sign in, or bring your sessions over from the browser you use every day.", h("a", { className: "button outline", href: "#/browser" }, "Open your browser")))));
});

/** A long list is shown in part, and can be searched. */
function list(items, make, words) {
  const box = h("div", { className: "panel" });
  let all = false, search = "";
  const finder = items.length > FIRST ? h("label", { className: "search" }, icon("search"), h("input", { type: "search", placeholder: "Search", "aria-label": "Search this list", oninput: (event) => { search = event.target.value.toLowerCase(); show(); } })) : null;
  function show() {
    const found = items.filter((item) => words(item).toLowerCase().includes(search));
    const visible = all || search ? found : found.slice(0, FIRST);
    box.replaceChildren(...visible.map(make), ...(visible.length < found.length ? [h("button", { type: "button", className: "quiet more", onclick: () => { all = true; show(); } }, `Show all ${found.length}`)] : []),
      ...(found.length ? [] : [h("p", { className: "empty" }, "Nothing matches.")]));
  }
  show();
  return h("div", { className: "stack" }, finder, box);
}

function savedItem(login) {
  const more = actions(button("ellipsis", `More about ${login.site}`, { bare: true }), () => [
    { icon: "pencil", label: "Edit", run: () => edit(login) },
    { icon: "trash", label: "Delete", danger: true, run: attempt(async () => {
      if (!await sure("Delete this login?", `Flow forgets the password of ${login.username || "this account"} on ${login.site}.`, "Delete")) return;
      await api("DELETE", `logins/${login.id}`);
      showLogins();
    }) },
  ]);
  return h("div", { className: "item" }, h("span", { className: "letter", "aria-hidden": "true" }, login.site[0]),
    h("span", {}, h("strong", {}, login.site), h("small", {}, login.username || "No user name")),
    login.has_code ? h("span", { className: "tag", title: "Flow makes the codes of the second factor itself" }, "2-step") : null,
    login.used ? h("small", { className: "hint" }, `Used ${new Date(login.used * 1000).toLocaleDateString()}`) : null, more);
}

function siteItem(site, known) {
  return h("div", { className: "item" }, h("span", { className: "letter", "aria-hidden": "true" }, site.site[0]),
    h("span", {}, h("strong", {}, site.site), h("small", {}, site.login ? "Probably signed in" : `${site.cookies} cookie${site.cookies === 1 ? "" : "s"}, probably not signed in`)),
    known.has(site.site) ? h("span", { className: "tag" }, "Login saved") : null,
    h("button", { type: "button", className: "quiet", onclick: attempt(async () => {
      if (site.login && !await sure(`Sign out of ${site.site}?`, "This removes its cookies from your browser in Flow. Your other browsers are not affected.", "Sign out")) return;
      await api("DELETE", `browser/sites/${encodeURIComponent(site.site)}`);
      showLogins();
    }) }, icon(site.login ? "log-out" : "trash"), site.login ? "Sign out" : "Remove"));
}

function edit(login) {
  dialog(login.id ? "Edit login" : "Add login", (close) => {
    const site = h("input", { value: login.site || "", required: true, placeholder: "example.com", autocapitalize: "off", spellcheck: false });
    const username = h("input", { value: login.username || "", autocomplete: "off", autocapitalize: "off", spellcheck: false });
    const password = h("input", { type: "password", autocomplete: "new-password", required: !login.id, placeholder: login.id ? "Saved. Leave empty to keep it." : "" });
    const url = h("input", { value: login.url || "", placeholder: "Found automatically", spellcheck: false });
    const code = h("input", { type: "password", autocomplete: "off", placeholder: login.has_code ? "Saved. Leave empty to keep it." : "Not set", spellcheck: false });
    const eye = button("eye", "Show the password", { bare: true, onclick: () => {
      password.type = password.type === "password" ? "text" : "password";
      eye.replaceChildren(icon(password.type === "password" ? "eye" : "eye-off"));
    } });
    return h("form", { className: "fields", onsubmit: attempt(async (event) => {
      event.preventDefault();
      const body = { id: login.id, site: site.value, username: username.value, url: url.value };
      if (password.value) body.password = password.value;
      if (code.value) body.code = code.value;
      const { site: saved } = await api("POST", "logins", body);
      close();
      toast(`Saved for ${saved}`, "key-round");
      if ($("logins").isConnected) showLogins();
    }) },
      field("Site", site, null, "wide"),
      field("User name or email", username, null, "wide"),
      field("Password", h("div", { className: "row" }, password, eye), null, "wide"),
      h("details", { className: "wide", open: Boolean(login.url || login.has_code) }, h("summary", { className: "hint" }, "More"),
        h("div", { className: "fields" },
          field("Page with the sign-in form", url, "Only needed if Flow does not find it.", "wide"),
          field("Key for 2-step codes", code, "The secret that sites show when you set up an authenticator app. Flow then makes the codes itself. This gives up the protection of a second device.", "wide"))),
      h("footer", { className: "wide" }, h("button", { type: "button", className: "outline", onclick: close }, "Cancel"), h("button", { className: "primary" }, "Save")));
  });
}
