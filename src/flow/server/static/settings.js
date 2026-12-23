// Settings: models, how the user is told, what other programs can use, and this installation.
import { actions, dialog, field, select, toggle } from "./controls.js";
import { alertItem, showDevices } from "./devices.js";
import { $, api, attempt, button, copy, h, icon, toast } from "./dom.js";
import { showInstallation } from "./installation.js";
import { showModels } from "./models.js";
import { showNotes } from "./notes.js";
import { showPeople } from "./people.js";
import { showSafety } from "./safety.js";
import { showServices } from "./services.js";
import { telegramItem } from "./telegram.js";
import { said, t } from "./words.js";

const TABS = [["models", t("Models"), "cpu"], ["safety", t("Safety"), "shield"], ["sites", t("Notes"), "notebook-pen"], ["alerts", t("Alerts"), "bell"], ["devices", t("Devices"), "smartphone"], ["people", t("People"), "users"], ["services", t("Services"), "plug"], ["programs", t("Agents"), "terminal"], ["system", t("System"), "server"]];

export function showSettings(tab, state) {
  tab = TABS.some(([name]) => name === tab) ? tab : "models";
  $("settings-tabs").replaceChildren(...TABS.map(([name, text, picture]) => h("a", { href: `#/settings/${name}`, "aria-current": name === tab ? "page" : null }, icon(picture), text)));
  ({ models: () => showModels(state), safety: () => showSafety(render), sites: () => showNotes(render), alerts: showAlerts, devices: () => showDevices(render), people: () => showPeople(render), services: () => showServices(render), programs: showPrograms, system: () => showInstallation(render, state) })[tab]();
}

const render = (...sections) => $("settings").replaceChildren(...sections.flat().filter(Boolean));

// -- alerts -------------------------------------------------------------------------------

const CHANNELS = {
  ntfy: { icon: "smartphone", title: t("Phone, with ntfy"), about: t("A free app that shows messages. No account needed."), detail: (c) => c.topic },
  email: { icon: "mail", title: t("Email"), about: t("Through your own mail account."), detail: (c) => c.to },
  webhook: { icon: "webhook", title: t("Webhook"), about: t("For Slack, Discord, Home Assistant and others."), detail: (c) => new URL(c.url).host },
};

const showAlerts = attempt(async () => {
  const now = await api("GET", "alerts");
  const known = Object.fromEntries(now.channels.map((channel) => [channel.kind, channel]));
  render(
    h("section", { className: "block" }, h("h2", {}, t("How Flow reaches you")),
      h("p", {}, t("When you are not looking at Flow. Routines tell you about changes this way too.")),
      now.failure ? h("div", { className: "callout" }, icon("circle-exclamation-point"), h("p", {}, t`The last message did not get through. ${said(now.failure)}`)) : null,
      h("div", { className: "panel" },
        alertItem(),
        await telegramItem(showAlerts),
        Object.entries(CHANNELS).map(([kind, channel]) => channelItem(kind, channel, known[kind])))),
    h("section", { className: "block" }, h("h2", {}, t("When")),
      h("div", { className: "panel pad" },
        toggle(t("When a task needs you"), now.events.question, (on) => tellAbout({ question: on }), t("A question, or a click that you have to allow. After 20 seconds without an answer.")),
        toggle(t("When a longer task is finished"), now.events.finished, (on) => tellAbout({ finished: on }), t("If it took more than a minute.")),
        h("p", { className: "hint" }, t`Each routine has its own choice. Messages link to the task; where a phone finds it is set up under ${h("a", { href: "#/settings/devices" }, t("Devices"))}.`))));
});

const tellAbout = attempt(async (events) => { await api("PUT", "alerts", { events }); });

function channelItem(kind, about, channel) {
  const turn = channel ? toggle("", channel.on, attempt(async (on) => { await api("PUT", "alerts", { ...channel, on }); })) : null;
  turn?.input.setAttribute("aria-label", about.title);
  return h("div", { className: "item" }, icon(about.icon), h("span", {}, h("strong", {}, about.title), h("small", {}, channel ? about.detail(channel) : about.about)),
    channel ? [actions(button("ellipsis", t`More about ${about.title}`, { bare: true }), () => [
      { icon: "bell-ring", label: t("Send a test"), run: attempt(async () => { await api("POST", `alerts/${kind}/test`); toast(t("Sent")); }) },
      { icon: "pencil", label: t("Edit"), run: () => editChannel(kind, channel) },
      { icon: "trash", label: t("Remove"), danger: true, run: attempt(async () => { await api("DELETE", `alerts/${kind}`); showAlerts(); }) },
    ]), turn] : h("button", { type: "button", className: "outline", onclick: () => editChannel(kind, {}) }, t("Set up")));
}

function editChannel(kind, channel) {
  dialog(CHANNELS[kind].title, (close) => {
    const input = (name, props = {}) => h("input", { name, value: channel[name] || "", spellcheck: false, autocomplete: "off", ...props });
    const secret = (name) => input(name, { type: "password", autocomplete: "new-password", placeholder: channel[`has_${name}`] ? t("Saved. Leave empty to keep it.") : "" });
    const security = select([["ssl", "TLS"], ["starttls", "STARTTLS"], ["none", t("None")]], channel.security || "ssl");
    security.name = "security";
    const answers = toggle(t("Buttons to allow or refuse"), channel.answers ?? true, null, t("A click that waits for you can be answered from the message. The answer travels through the same server, so whoever knows the topic could press them too."));
    const fields = {
      ntfy: () => [
        h("p", { className: "wide" }, t("Install the ntfy app on your phone and subscribe to the topic that Flow shows after you save. Anyone who knows the topic can read the messages, so keep it to yourself.")),
        field(t("Topic"), input("topic", { placeholder: t("Made up for you") }), t("Leave it empty to get one that nobody can guess."), "wide"),
        field(t("Server"), input("server", { placeholder: "https://ntfy.sh" }), t("Your own server keeps the messages private.")), field(t("Access token"), secret("token"), t("Only for protected topics.")),
        h("div", { className: "wide" }, answers),
      ],
      email: () => [
        field(t("Send to"), input("to", { type: "email", required: true }), null, "wide"),
        field(t("Mail server"), input("host", { required: true, placeholder: "smtp.example.com" })), field(t("Port"), input("port", { placeholder: "465", inputMode: "numeric" })),
        field(t("User name"), input("username")), field(t("Password"), secret("password"), t("Most providers want an app password here.")),
        field(t("Encryption"), security), field(t("From"), input("sender", { placeholder: t("Your address") })),
      ],
      webhook: () => [field(t("Address"), input("url", { type: "url", required: true, placeholder: "https://" }), t("Flow sends title, message, link and urgent as JSON. An incoming webhook of Slack or Discord works as it is."), "wide")],
    }[kind]();
    const form = h("form", { className: "fields", onsubmit: attempt(async (event) => {
      event.preventDefault();
      const saved = await api("PUT", "alerts", { kind, on: true, answers: answers.input.checked, ...Object.fromEntries(new FormData(form)) });
      close();
      showAlerts();
      if (kind === "ntfy") dialog(t("Subscribe on your phone"), () => subscribe(saved.channels.find((one) => one.kind === "ntfy")));
      else { await api("POST", `alerts/${kind}/test`); toast(t("Saved. A test message is on its way.")); }
    }) }, fields, h("footer", { className: "wide" }, h("button", { type: "button", className: "outline", onclick: close }, t("Cancel")), h("button", { className: "primary" }, t("Save"))));
    return form;
  });
}

const subscribe = ({ server, topic }) => [
  h("p", {}, server === "https://ntfy.sh" ? t("In the ntfy app, add a subscription to this topic.") : t`In the ntfy app, add a subscription to this topic on ${server}.`),
  h("div", { className: "snippet" }, h("pre", {}, topic), button("copy", t("Copy the topic"), { bare: true, onclick: () => copy(topic) })),
  h("footer", {}, h("button", { type: "button", className: "primary", onclick: attempt(async () => { await api("POST", "alerts/ntfy/test"); toast(t("Sent. It should be on your phone now.")); }) }, t("Send a test"))),
];

// -- other agents -------------------------------------------------------------------------

const showPrograms = attempt(async () => {
  const [{ mcp, address }, safety] = await Promise.all([api("GET", "connections"), api("GET", "safety")]);
  render(
    h("section", { className: "block" }, h("h2", {}, t("Let other agents use Flow")),
      h("p", {}, t("Flow speaks MCP. Assistants and coding agents can hand it tasks for the browser, or run Python in it. Their tasks show up here like yours, and follow the same rules.")),
      Object.entries(mcp).map(([name, text]) => h("div", { className: "field" }, h("span", { className: "label" }, name), h("div", { className: "snippet" }, h("pre", {}, text), button("copy", t`Copy for ${name}`, { bare: true, onclick: () => copy(text) })))),
      h("div", { className: "panel pad" },
        toggle(t("Let me allow clicks from there"), safety.programs_allow, attempt(async (on) => { await api("PUT", "safety", { programs_allow: on }); }), t("If a program can show you what Flow asks, you can answer there. Payments, banks and your personal details stay here, whatever you choose. Without this, only plain questions are passed on."))),
      h("div", { className: "callout plain" }, icon("key-round"), h("p", {}, t("This key only opens the MCP connection. A program that has it can start tasks, also with your logins if it asks for them. It cannot see your passwords, your settings or your own tasks.")))),
    h("section", { className: "block" }, h("h2", {}, t("Bring over your browser")),
      h("p", {}, t("The extension for Chrome, Edge and Brave copies logins, bookmarks and settings into Flow.")),
      h("div", {}, h("a", { className: "button outline", href: "#/browser/bring" }, icon("puzzle"), t("Set up the extension")))),
    h("section", { className: "block" }, h("h2", {}, t("From the command line")),
      h("div", { className: "snippet" }, h("pre", {}, './flow run "Find the three cheapest flights to Lisbon in May"\n./flow routines\n./flow check')), h("p", { className: "hint" }, t`Flow runs at ${address}.`)));
});
