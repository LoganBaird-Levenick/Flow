// Settings: models, how the user is told, what other programs can use, and this installation.
import { actions, dialog, field, select, toggle } from "./controls.js";
import { $, api, attempt, button, copy, h, icon, keep, recall, remember, toast } from "./dom.js";
import { showModels } from "./models.js";

const TABS = [["models", "Models", "cpu"], ["alerts", "Alerts", "bell"], ["programs", "Other programs", "plug"], ["system", "This installation", "server"]];

export function showSettings(tab, state) {
  tab = TABS.some(([name]) => name === tab) ? tab : "models";
  $("settings-tabs").replaceChildren(...TABS.map(([name, text, picture]) => h("a", { href: `#/settings/${name}`, "aria-current": name === tab ? "page" : null }, icon(picture), text)));
  ({ models: () => showModels(state), alerts: showAlerts, programs: showPrograms, system: () => showSystem(state) })[tab]();
}

const render = (...sections) => $("settings").replaceChildren(...sections.flat().filter(Boolean));

// -- alerts -------------------------------------------------------------------------------

const CHANNELS = {
  ntfy: { icon: "smartphone", title: "Phone, with ntfy", about: "A free app that shows messages. No account needed.", detail: (c) => c.topic },
  email: { icon: "mail", title: "Email", about: "Through your own mail account.", detail: (c) => c.to },
  webhook: { icon: "webhook", title: "Webhook", about: "For Slack, Discord, Home Assistant and others.", detail: (c) => new URL(c.url).host },
};

const showAlerts = attempt(async () => {
  const now = await api("GET", "alerts");
  const known = Object.fromEntries(now.channels.map((channel) => [channel.kind, channel]));
  const address = h("input", { type: "url", value: now.address, placeholder: location.origin, onchange: attempt(async () => { await api("PUT", "alerts", { address: address.value }); toast("Saved"); }) });
  render(
    h("section", { className: "block" }, h("h2", {}, "How Flow reaches you"),
      h("p", {}, "When you are not looking at Flow. Routines tell you about changes this way too."),
      now.failure ? h("div", { className: "callout" }, icon("circle-exclamation-point"), h("p", {}, `The last message did not get through. ${now.failure}`)) : null,
      h("div", { className: "panel" },
        h("div", { className: "item" }, icon("monitor"), h("span", {}, h("strong", {}, "This browser"), h("small", {}, "While Flow is open in a tab")), desktopSwitch()),
        Object.entries(CHANNELS).map(([kind, channel]) => channelItem(kind, channel, known[kind])))),
    h("section", { className: "block" }, h("h2", {}, "When"),
      h("div", { className: "panel pad" },
        toggle("When a task needs you", now.events.question, (on) => tellAbout({ question: on }), "A question, or a click that you have to allow. After 20 seconds without an answer."),
        toggle("When a longer task is finished", now.events.finished, (on) => tellAbout({ finished: on }), "If it took more than a minute."),
        h("p", { className: "hint" }, "Each routine has its own choice."))),
    h("section", { className: "block" }, h("h2", {}, "Address in messages"),
      field("Where you open Flow", address, "Messages link to the task. If you use Flow from other devices, enter the address that works there.")));
});

const tellAbout = attempt(async (events) => { await api("PUT", "alerts", { events }); });

function channelItem(kind, about, channel) {
  const turn = channel ? toggle("", channel.on, attempt(async (on) => { await api("PUT", "alerts", { ...channel, on }); })) : null;
  turn?.input.setAttribute("aria-label", about.title);
  return h("div", { className: "item" }, icon(about.icon), h("span", {}, h("strong", {}, about.title), h("small", {}, channel ? about.detail(channel) : about.about)),
    channel ? [actions(button("ellipsis", `More about ${about.title}`, { bare: true }), () => [
      { icon: "bell-ring", label: "Send a test", run: attempt(async () => { await api("POST", `alerts/${kind}/test`); toast("Sent"); }) },
      { icon: "pencil", label: "Edit", run: () => editChannel(kind, channel) },
      { icon: "trash", label: "Remove", danger: true, run: attempt(async () => { await api("DELETE", `alerts/${kind}`); showAlerts(); }) },
    ]), turn] : h("button", { type: "button", className: "outline", onclick: () => editChannel(kind, {}) }, "Set up"));
}

function editChannel(kind, channel) {
  dialog(CHANNELS[kind].title, (close) => {
    const input = (name, props = {}) => h("input", { name, value: channel[name] || "", spellcheck: false, autocomplete: "off", ...props });
    const secret = (name) => input(name, { type: "password", autocomplete: "new-password", placeholder: channel[`has_${name}`] ? "Saved. Leave empty to keep it." : "" });
    const security = select([["ssl", "TLS"], ["starttls", "STARTTLS"], ["none", "None"]], channel.security || "ssl");
    security.name = "security";
    const fields = {
      ntfy: () => [
        h("p", { className: "wide" }, "Install the ntfy app on your phone and subscribe to the topic that Flow shows after you save. Anyone who knows the topic can read the messages, so keep it to yourself."),
        field("Topic", input("topic", { placeholder: "Made up for you" }), "Leave it empty to get one that nobody can guess.", "wide"),
        field("Server", input("server", { placeholder: "https://ntfy.sh" }), "Your own server keeps the messages private."), field("Access token", secret("token"), "Only for protected topics."),
      ],
      email: () => [
        field("Send to", input("to", { type: "email", required: true }), null, "wide"),
        field("Mail server", input("host", { required: true, placeholder: "smtp.example.com" })), field("Port", input("port", { placeholder: "465", inputMode: "numeric" })),
        field("User name", input("username")), field("Password", secret("password"), "Most providers want an app password here."),
        field("Encryption", security), field("From", input("sender", { placeholder: "Your address" })),
      ],
      webhook: () => [field("Address", input("url", { type: "url", required: true, placeholder: "https://" }), "Flow sends title, message, link and urgent as JSON. An incoming webhook of Slack or Discord works as it is.", "wide")],
    }[kind]();
    const form = h("form", { className: "fields", onsubmit: attempt(async (event) => {
      event.preventDefault();
      const saved = await api("PUT", "alerts", { kind, on: true, ...Object.fromEntries(new FormData(form)) });
      close();
      showAlerts();
      if (kind === "ntfy") dialog("Subscribe on your phone", () => subscribe(saved.channels.find((one) => one.kind === "ntfy")));
      else { await api("POST", `alerts/${kind}/test`); toast("Saved. A test message is on its way."); }
    }) }, fields, h("footer", { className: "wide" }, h("button", { type: "button", className: "outline", onclick: close }, "Cancel"), h("button", { className: "primary" }, "Save")));
    return form;
  });
}

const subscribe = ({ server, topic }) => [
  h("p", {}, "In the ntfy app, add a subscription to this topic", server === "https://ntfy.sh" ? "." : ` on ${server}.`),
  h("div", { className: "snippet" }, h("pre", {}, topic), button("copy", "Copy the topic", { bare: true, onclick: () => copy(topic) })),
  h("footer", {}, h("button", { type: "button", className: "primary", onclick: attempt(async () => { await api("POST", "alerts/ntfy/test"); toast("Sent. It should be on your phone now."); }) }, "Send a test")),
];

const desktopOn = () => recall("flow-notify", false) && globalThis.Notification?.permission === "granted";

function desktopSwitch() {
  const turn = toggle("", desktopOn(), async (on) => {
    if (on && (!globalThis.Notification || await Notification.requestPermission() !== "granted")) {
      turn.input.checked = false;
      return toast(new Error("Your browser does not allow notifications from this page. You can change that next to the address."));
    }
    remember("flow-notify", on);
  });
  turn.input.setAttribute("aria-label", "Notifications of this browser");
  return turn;
}

/** A notification of this browser, if the user wants them and is somewhere else. */
export function notify(title, text, href) {
  if (!desktopOn() || !document.hidden) return;
  try {
    const note = new Notification(title, { body: text, icon: "/static/icon.svg", tag: href });
    note.onclick = () => { focus(); location.hash = href; note.close(); };
  } catch { /* phones only allow them from a service worker */ }
}

// -- other programs -----------------------------------------------------------------------

const showPrograms = attempt(async () => {
  const { mcp, address } = await api("GET", "connections");
  render(
    h("section", { className: "block" }, h("h2", {}, "Let other agents use Flow"),
      h("p", {}, "Flow speaks MCP. Assistants and coding agents can hand it tasks for the browser, or run Python in it. Their tasks show up here like yours, and follow the same rules."),
      Object.entries(mcp).map(([name, text]) => h("div", { className: "field" }, h("span", { className: "label" }, name), h("div", { className: "snippet" }, h("pre", {}, text), button("copy", `Copy for ${name}`, { bare: true, onclick: () => copy(text) })))),
      h("div", { className: "callout plain" }, icon("key-round"), h("p", {}, "This key only opens the MCP connection. A program that has it can start tasks, also with your logins if it asks for them. It cannot see your passwords, your settings or your own tasks."))),
    h("section", { className: "block" }, h("h2", {}, "Bring over your browser"),
      h("p", {}, "The extension for Chrome, Edge and Brave copies logins, bookmarks and settings into Flow."),
      h("div", {}, h("a", { className: "button outline", href: "#/browser/bring" }, icon("puzzle"), "Set up the extension"))),
    h("section", { className: "block" }, h("h2", {}, "From the command line"),
      h("div", { className: "snippet" }, h("pre", {}, './flow run "Find the three cheapest flights to Lisbon in May"\n./flow routines\n./flow check')), h("p", { className: "hint" }, `Flow runs at ${address}.`)));
});

// -- this installation --------------------------------------------------------------------

function showSystem({ sandbox, version }) {
  if (!sandbox) return render(h("div", { className: "callout" }, icon("circle-exclamation-point"), h("p", {}, "The sandbox is not running. See ./flow logs.")));
  const facts = [
    ["Browser", sandbox.chrome?.replace("Chrome/", "Chromium ") || "Starting"],
    ["Browsers at the same time", `Up to ${sandbox.max_browsers}`, "Depends on the memory of the sandbox. Set FLOW_SANDBOX_MEMORY or FLOW_MAX_BROWSERS to change it."],
    ["Browser's own sandbox", sandbox.chrome_sandbox ? "On" : "Not available", sandbox.chrome_sandbox ? "" : "This host does not allow it, so only the container separates web pages from the system. See docs/security.md."],
    ["Your local network", sandbox.firewall === "on" ? "Out of reach for browsers and Python" : "Reachable"],
    ["Internet access of Python", sandbox.repl_network === "on" ? "On" : "Off"],
    ["Flow", `Version ${version}`],
  ];
  render(h("section", { className: "block" }, h("dl", { className: "panel facts-list" }, facts.map(([name, value, hint]) => h("div", {}, h("dt", {}, name), h("dd", {}, value, hint ? h("small", {}, hint) : null))))));
}
