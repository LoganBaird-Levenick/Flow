// Settings → Alerts: a bot in Telegram that takes tasks, asks Flow's questions and sends answers.
import { actions, dialog, field, sure, toggle } from "./controls.js";
import { api, attempt, button, copy, h, icon, toast } from "./dom.js";

const TITLE = "Telegram";
const step = (text, below) => h("li", {}, h("div", {}, h("p", {}, text), below));
const out = (href, text) => h("a", { href, target: "_blank", rel: "noreferrer" }, text);

/** Its row in the list of ways to reach the user. `again` draws the list anew. */
export async function telegramItem(again) {
  const now = await api("GET", "telegram");
  const about = now.failure || (now.paired ? `${now.chat || "You"} and @${now.bot}`
    : now.bot ? `@${now.bot} does not know you yet` : "Give Flow tasks from your phone, and answer its questions there.");
  const remove = async () => {
    if (!await sure("Disconnect Telegram?", "Flow stops listening to the bot. The bot itself stays yours; you can delete it with BotFather.", "Disconnect")) return;
    await api("DELETE", "telegram");
    again();
  };
  return h("div", { className: "item" }, icon("send"), h("span", {}, h("strong", {}, TITLE), h("small", { className: now.failure ? "bad" : "" }, about)),
    !now.bot ? h("button", { type: "button", className: "outline", onclick: () => connect(again) }, "Set up") : [
      actions(button("ellipsis", `More about ${TITLE}`, { bare: true }), () => [
        { icon: "settings", label: "Options", run: () => options(now) },
        { icon: "qr-code", label: now.paired ? "Let it listen to someone else" : "Connect your account", run: () => pair(again) },
        { icon: "key-round", label: "New token", run: () => connect(again) },
        { icon: "trash", label: "Disconnect", danger: true, run: attempt(remove) },
      ]),
      now.paired ? null : h("button", { type: "button", className: "outline", onclick: () => pair(again) }, "Connect")]);
}

function connect(again) {
  dialog("A bot of your own", (close) => {
    const token = h("input", { name: "token", type: "password", required: true, spellcheck: false, autocomplete: "off", placeholder: "123456:ABC-DEF…" });
    return h("form", { onsubmit: attempt(async (event) => {
      event.preventDefault();
      await api("PUT", "telegram", { token: token.value });
      close();
      again();
      pair(again);
    }) },
    h("ol", { className: "steps" },
      step(["In Telegram, open ", out("https://t.me/BotFather", "@BotFather"), " and send it ", h("b", {}, "/newbot"), ". It asks for a name."]),
      step("It answers with a token. Paste it here.", field("Token", token)),
      step("Next, you connect your own account. The bot listens to nobody else.")),
    h("p", { className: "hint" }, "What you write to a bot, and what Flow answers, passes through Telegram. It is not end-to-end encrypted there."),
    h("footer", {}, h("button", { type: "button", className: "outline", onclick: close }, "Cancel"), h("button", { className: "primary" }, "Next")));
  });
}

const pair = attempt(async (again) => {
  const before = await api("GET", "telegram");
  const { link, image } = await api("POST", "telegram/pair");
  dialog("Say hello to your bot", (close, box) => {
    const watch = setInterval(async () => {
      const now = await api("GET", "telegram").catch(() => ({}));
      if (!now.paired || !now.greeted || now.greeted === before.greeted) return;
      close();
      toast(`@${now.bot} listens to ${now.chat || "you"} now`);
      again();
    }, 1500);
    box.addEventListener("close", () => clearInterval(watch));
    return [
      h("p", {}, "Scan this with the camera of your phone, and tap ", h("b", {}, "Start"), " in Telegram. Then Flow knows whom to listen to."),
      h("img", { className: "qr", src: image, alt: `A code with the address ${link}` }),
      h("p", { className: "hint" }, "Is Telegram on this device? ", out(link, "Open the bot"), ". The code is good for ten minutes and one person."),
      h("footer", {}, button("copy", "Copy the link", { className: "outline", onclick: () => copy(link) })),
    ];
  }, { className: "narrow" });
});

const options = (now) => dialog(TITLE, (close) => {
  const change = (name) => attempt(async (on) => { await api("PUT", "telegram", { [name]: on }); now[name] = on; });
  return [
    toggle("Use my logins for tasks from there", now.logins, change("logins"), "The rules under Safety apply as always, and Flow asks before it buys something."),
    toggle("Tell me there about other tasks too", now.alerts, change("alerts"), "Those that you start here, and routines."),
    h("footer", {}, h("button", { type: "button", className: "primary", onclick: close }, "Done")),
  ];
});
