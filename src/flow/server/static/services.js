// Other programs whose tools Flow may use, such as a calendar: connecting them, and choosing them for a task.
import { actions, blank, dialog, field, popover, select, sure, toggle } from "./controls.js";
import { api, attempt, button, copy, h, icon, toast } from "./dom.js";
import { plural, said, t } from "./words.js";

const KNOWN = [
  { icon: "calendar-days", title: t("Google Calendar"), about: t("Reads your calendar and puts events in"), name: "Calendar", url: "https://calendarmcp.googleapis.com/mcp/v1",
    help: t`Google wants you to register Flow as an app of your own first. ${h("a", { href: "https://developers.google.com/workspace/calendar/api/guides/configure-mcp-server", target: "_blank", rel: "noreferrer" }, t("Google's guide"))} shows how. You get a client ID and a secret there, and Flow asks for both when you sign in.` },
  { icon: "mail", title: t("Fastmail"), about: t("Mail, contacts and calendar"), name: "Fastmail", url: "https://api.fastmail.com/mcp" },
  { icon: "house", title: t("Home Assistant"), about: t("Devices, lists and scenes at home"), name: "Home Assistant", url: "", placeholder: "http://192.168.1.10:8123/api/mcp",
    help: t`In Home Assistant, open Settings, System, AI, enable the Model Context Protocol, and copy its URL. If it has ${h("code", {}, "homeassistant.local")} in it, put the IP address there instead: Flow runs in a container that does not know this name.` },
  { icon: "plug", title: t("Another service"), about: t("Anything with an MCP server on the web or at home"), name: "", url: "", placeholder: "https://example.com/mcp" },
];
const RULES = [["ask", t("Ask me first")], ["free", t("Use without asking")], ["off", t("Do not use")]];
const tools = (n) => plural(n, "1 tool", "{0} tools");

let known = []; // those that are connected, as of the last look
async function load() {
  const found = await api("GET", "services");
  known = found.services;
  return found;
}

/** What is meant by the ids that tasks and routines have. */
export const serviceNames = (ids) => ids.map((id) => known.find((one) => one.id === id)?.name || t("a service that was removed")).join(", ");

// -- in the settings ----------------------------------------------------------------------

export const showServices = attempt(async (render) => {
  const again = () => showServices(render);
  const [{ services, unreadable }, search] = await Promise.all([load(), api("GET", "search")]);
  render(
    h("section", { className: "block" }, h("h2", {}, t("Programs that Flow may use")),
      h("p", {}, t("So a booking also lands in your calendar. You choose for each task which of them it may use. What only reads runs by itself; before anything is changed, Flow asks you.")),
      unreadable ? h("p", { className: "problem" }, t("The connected services cannot be read, because FLOW_SECRET_KEY has changed. Connect them again.")) : null,
      h("div", { className: "panel" }, services.length ? services.map((one) => item(one, again))
        : blank("plug", t("Nothing is connected yet"), t("Pick a service below. It has to speak the Model Context Protocol, MCP for short.")))),
    h("section", { className: "block" }, h("h2", {}, t("Connect")),
      h("div", { className: "panel" }, KNOWN.map((one) => h("div", { className: "item" }, icon(one.icon), h("span", {}, h("strong", {}, one.title), h("small", {}, one.about)),
        h("button", { type: "button", className: "outline", "aria-label": t`Connect ${one.title}`, onclick: () => edit(one, again) }, t("Connect")))))),
    h("section", { className: "block" }, h("h2", {}, t("Searching the web")),
      h("p", {}, t("Without a service, Flow opens a search page in the browser. These pages are made for people and soon want to see a CAPTCHA. A service for programs is quicker and does not do that. The key stays in Flow, and the service gets to know what is searched for.")),
      h("div", { className: "panel" }, SEARCHES.map((one) => searchItem(one, search, again)))));
});

const SEARCHES = [
  { kind: "brave", title: "Brave Search", about: t("With a key of your own. You see on their page what it costs.") },
  { kind: "searxng", title: "SearXNG", about: t("A free search engine that you run yourself, at home for example.") },
];

function searchItem(one, now, again) {
  const used = now.kind === one.kind;
  return h("div", { className: "item" }, icon(used ? "circle-check" : "search"), h("span", {}, h("strong", {}, one.title), h("small", {}, used ? now.url || t("In use") : one.about)),
    used ? h("button", { type: "button", className: "outline", "aria-label": t`Stop using ${one.title}`, onclick: attempt(async () => { await api("DELETE", "search"); again(); }) }, t("Stop using it")) : null,
    h("button", { type: "button", className: "outline", "aria-label": used ? t`Change ${one.title}` : t`Set up ${one.title}`, onclick: () => setUpSearch(one, now, again) }, used ? t("Change") : t("Set up")));
}

function setUpSearch(one, now, again) {
  dialog(one.title, (close) => {
    const brave = one.kind === "brave", used = now.kind === one.kind;
    const value = brave ? h("input", { type: "password", autocomplete: "new-password", required: !used, autofocus: true, placeholder: used ? t("Saved. Leave empty to keep it.") : "" })
      : h("input", { type: "url", required: true, autofocus: true, value: used ? now.url : "", placeholder: "http://192.168.1.10:8080", spellcheck: false });
    return h("form", { className: "fields", onsubmit: attempt(async (event) => {
      event.preventDefault();
      await api("PUT", "search", { kind: one.kind, [brave ? "api_key" : "url"]: value.value });
      close();
      again();
      toast(t`Flow searches with ${one.title} now`, "search");
    }) },
      brave ? field(t("Key"), value, t`You get one at ${h("a", { href: "https://api-dashboard.search.brave.com", target: "_blank", rel: "noreferrer" }, "api-dashboard.search.brave.com")}.`, "wide")
        : field(t("Address"), value, t`In its settings.yml, ${h("code", {}, "search.formats")} has to contain ${h("code", {}, "json")}. For one on this computer, take the computer's IP address, not localhost.`, "wide"),
      h("p", { className: "hint wide" }, t("Flow makes one search to see whether it works.")),
      h("footer", { className: "wide" }, h("button", { type: "button", className: "outline", onclick: close }, t("Cancel")), h("button", { className: "primary" }, t("Save"))));
  });
}

function item(one, again) {
  const host = new URL(one.url).host;
  const state = said(one.trouble) || (one.wants ? t("Not signed in yet") : `${tools(one.tools.length)}, ${host}`);
  const signIn = one.wants && !one.has_key;
  return h("div", { className: "item" }, icon(one.trouble ? "circle-exclamation-point" : "plug"), h("span", {}, h("strong", {}, one.name), h("small", { className: one.trouble ? "problem" : "" }, state)),
    actions(button("ellipsis", t`More about ${one.name}`, { bare: true }), () => [
      one.signed_in || signIn ? { icon: "key-round", label: t("Sign in again"), run: () => signInTo(one, again) } : null,
      { icon: "refresh-cw", label: t("Look for new tools"), run: attempt(async () => { await api("POST", `services/${one.id}/refresh`); again(); }) },
      { icon: "pencil", label: t("Edit"), run: () => edit(one, again) },
      { icon: "trash", label: t("Remove"), danger: true, run: attempt(async () => {
        if (!await sure(t`Remove ${one.name}?`, t("Flow forgets its key, and tasks and routines cannot use it any more."), t("Remove"))) return;
        await api("DELETE", `services/${one.id}`);
        again();
      }) },
    ]),
    signIn ? h("button", { type: "button", className: "primary", onclick: () => signInTo(one, again) }, t("Sign in"))
      : one.tools.length ? h("button", { type: "button", className: "outline", onclick: () => rules(one, again) }, t("Tools")) : null);
}

function edit(one, again) {
  dialog(one.id ? one.name : t`Connect ${one.title === t("Another service") ? t("a service") : one.title}`, (close) => {
    const name = h("input", { value: one.name, required: true, maxLength: 40, placeholder: t("Calendar") });
    const url = h("input", { type: "url", value: one.url, required: true, placeholder: one.placeholder || "", spellcheck: false, autocapitalize: "off", autofocus: !one.url });
    const key = h("input", { type: "password", autocomplete: "new-password", placeholder: one.has_key ? t("Saved. Leave empty to keep it.") : "" });
    const header = h("input", { value: one.header || "", placeholder: t("Authorization"), spellcheck: false });
    return h("form", { className: "fields", onsubmit: attempt(async (event) => {
      event.preventDefault();
      const saved = await api("POST", "services", { id: one.id || "", name: name.value, url: url.value, key: key.value, header: header.value });
      close();
      again();
      if (saved.wants && !saved.has_key) return signInTo(saved, again);
      if (!saved.trouble) toast(t`${saved.name} is connected`, "plug");
    }) },
      one.help ? h("p", { className: "wide" }, one.help) : null,
      field(t("Name"), name, t("The agent and you know it by this name."), "wide"), field(t("Address"), url, null, "wide"),
      h("details", { className: "wide", open: Boolean(one.has_key) }, h("summary", {}, t("With a key instead of signing in")),
        h("div", { className: "fields" }, field(t("Key or token"), key), field(t("Header"), header, t("Only if the service wants another one.")))),
      h("p", { className: "hint wide" }, t("Connect only services that you trust: Flow believes what they say about their tools.")),
      h("footer", { className: "wide" }, h("button", { type: "button", className: "outline", onclick: close }, t("Cancel")), h("button", { className: "primary" }, one.id ? t("Save") : t("Connect"))));
  });
}

/** The service has a page where the user agrees. It leads back to these settings. */
const signInTo = attempt(async (one, again) => {
  const { page, needs_client: why, back } = await api("POST", `services/${one.id}/sign-in`);
  if (page) return void location.assign(page);
  dialog(t("Register Flow there first"), (close) => {
    const id = h("input", { required: true, autocomplete: "off", spellcheck: false }), secret = h("input", { type: "password", autocomplete: "new-password" });
    return h("form", { className: "fields", onsubmit: attempt(async (event) => {
      event.preventDefault();
      const saved = await api("POST", "services", { id: one.id, name: one.name, client_id: id.value, client_secret: secret.value });
      close();
      await signInTo(saved, again);
    }) },
      h("p", { className: "wide" }, why),
      h("div", { className: "field wide" }, h("span", { className: "label" }, t("The address to send you back to")), h("div", { className: "snippet" }, h("pre", {}, back), button("copy", t("Copy the address"), { bare: true, onclick: () => copy(back) }))),
      field(t("Client ID"), id, null, "wide"), field(t("Client secret"), secret, t("If you got one."), "wide"),
      h("footer", { className: "wide" }, h("button", { type: "button", className: "outline", onclick: close }, t("Cancel")), h("button", { className: "primary" }, t("Sign in"))));
  });
});

function rules(one, again) {
  dialog(t`Tools of ${one.name}`, (close) => {
    const choices = one.tools.map((tool) => { const node = select(RULES, tool.rule); node.name = tool.name; node.setAttribute("aria-label", tool.title); return node; });
    return h("form", { onsubmit: attempt(async (event) => {
      event.preventDefault();
      await api("PATCH", `services/${one.id}`, { rules: Object.fromEntries(choices.map((node) => [node.name, node.value])) });
      close();
      again();
    }) },
      h("div", { className: "tools-list" }, one.tools.map((tool, i) => h("div", { className: "item" }, h("span", {}, h("strong", {}, tool.title, tool.reads ? h("span", { className: "tag" }, t("only reads")) : null), h("small", { title: tool.about }, tool.about)), choices[i]))),
      h("footer", {}, h("button", { type: "button", className: "outline", onclick: close }, t("Cancel")), h("button", { className: "primary" }, t("Save"))));
  });
}

// -- for a task ---------------------------------------------------------------------------

const boxes = (services, chosen) => services.map((one) => {
  const line = toggle(one.name, chosen.includes(one.id), null, said(one.trouble) || (one.wants ? t("Not signed in") : tools(one.tools.length)));
  line.input.value = one.id;
  return line;
});
const ticked = (lines) => lines.filter((line) => line.input.checked).map((line) => line.input.value);

/** A chip for the start page. It is only there if there is something to choose. */
export function servicesPicker() {
  let chosen = [];
  const root = button("plug", t("No services"), { className: "chip" });
  const show = () => {
    const names = known.filter((one) => chosen.includes(one.id)).map((one) => one.name);
    root.hidden = !known.length;
    root.lastChild.textContent = names.length > 1 ? t`Uses ${names[0]} and ${names.length - 1} more` : names.length ? t`Uses ${names[0]}` : t("No services");
    root.classList.toggle("on", names.length > 0);
    root.title = t("Other programs that it may use, such as your calendar");
    root.setAttribute("aria-label", t`Services: ${root.lastChild.textContent}`);
  };
  popover(root, (close) => {
    const lines = boxes(known, chosen);
    return [...lines, h("footer", {}, h("a", { className: "button quiet", href: "#/settings/services", onclick: close }, t("Settings")),
      h("button", { type: "button", className: "primary", onclick: () => { chosen = ticked(lines); show(); close(); } }, t("Apply")))];
  }, { className: "menu form" });
  root.load = attempt(async () => { await load(); show(); });
  Object.defineProperty(root, "choices", { get: () => ({ services: chosen.filter((id) => known.some((one) => one.id === id)) }), set: (next) => { chosen = next.services || []; show(); } });
  show();
  return root;
}

/** The same choice in a form. Empty if there are no services. */
export function serviceFields(chosen) {
  const root = h("div", { className: "wide", hidden: true });
  let lines = [];
  load().then(({ services }) => {
    lines = boxes(services, chosen);
    root.hidden = !lines.length;
    root.append(h("span", { className: "label" }, t("Services that it may use")), ...lines, h("p", { className: "hint" }, t("The agent does each run itself then, because a script cannot use them.")));
  }).catch(() => {});
  return { root, read: () => (lines.length ? ticked(lines) : chosen) };
}
