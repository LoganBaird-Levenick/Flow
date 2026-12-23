// Settings → Alerts: a bot in Telegram that takes tasks, asks Flow's questions and sends answers.
import { actions, dialog, field, sure, toggle } from "./controls.js";
import { api, attempt, button, copy, h, icon, toast } from "./dom.js";
import { said, t } from "./words.js";

const TITLE = t("Telegram");
const step = (text, below) => h("li", {}, h("div", {}, h("p", {}, text), below));
const out = (href, text) => h("a", { href, target: "_blank", rel: "noreferrer" }, text);

/** Its row in the list of ways to reach the user. `again` draws the list anew. */
export async function telegramItem(again) {
  const now = await api("GET", "telegram");
  const about = said(now.failure) || (now.paired ? t`${now.chat || t("You")} and @${now.bot}`
    : now.bot ? t`@${now.bot} does not know you yet` : t("Give Flow tasks from your phone, and answer its questions there."));
  const remove = async () => {
    if (!await sure(t("Disconnect Telegram?"), t("Flow stops listening to the bot. The bot itself stays yours; you can delete it with BotFather."), t("Disconnect"))) return;
    await api("DELETE", "telegram");
    again();
  };
  return h("div", { className: "item" }, icon("send"), h("span", {}, h("strong", {}, TITLE), h("small", { className: now.failure ? "bad" : "" }, about)),
    !now.bot ? h("button", { type: "button", className: "outline", onclick: () => connect(again) }, t("Set up")) : [
      actions(button("ellipsis", t`More about ${TITLE}`, { bare: true }), () => [
        { icon: "settings", label: t("Options"), run: () => options(now) },
        { icon: "qr-code", label: now.paired ? t("Let it listen to someone else") : t("Connect your account"), run: () => pair(again) },
        { icon: "key-round", label: t("New token"), run: () => connect(again) },
        { icon: "trash", label: t("Disconnect"), danger: true, run: attempt(remove) },
      ]),
      now.paired ? null : h("button", { type: "button", className: "outline", onclick: () => pair(again) }, t("Connect"))]);
}

function connect(again) {
  dialog(t("A bot of your own"), (close) => {
    const token = h("input", { name: "token", type: "password", required: true, spellcheck: false, autocomplete: "off", placeholder: t("123456:ABC-DEF…") });
    return h("form", { onsubmit: attempt(async (event) => {
      event.preventDefault();
      await api("PUT", "telegram", { token: token.value });
      close();
      again();
      pair(again);
    }) },
    h("ol", { className: "steps" },
      step(t`In Telegram, open ${out("https://t.me/BotFather", "@BotFather")} and send it ${h("b", {}, "/newbot")}. It asks for a name.`),
      step(t("It answers with a token. Paste it here."), field(t("Token"), token)),
      step(t("Next, you connect your own account. The bot listens to nobody else."))),
    h("p", { className: "hint" }, t("What you write to a bot, and what Flow answers, passes through Telegram. It is not end-to-end encrypted there.")),
    h("footer", {}, h("button", { type: "button", className: "outline", onclick: close }, t("Cancel")), h("button", { className: "primary" }, t("Next"))));
  });
}

const pair = attempt(async (again) => {
  const before = await api("GET", "telegram");
  const { link, image } = await api("POST", "telegram/pair");
  dialog(t("Say hello to your bot"), (close, box) => {
    const watch = setInterval(async () => {
      const now = await api("GET", "telegram").catch(() => ({}));
      if (!now.paired || !now.greeted || now.greeted === before.greeted) return;
      close();
      toast(now.chat ? t`@${now.bot} listens to ${now.chat} now` : t`@${now.bot} listens to you now`);
      again();
    }, 1500);
    box.addEventListener("close", () => clearInterval(watch));
    return [
      h("p", {}, t`Scan this with the camera of your phone, and tap ${h("b", {}, t("Start"))} in Telegram. Then Flow knows whom to listen to.`),
      h("img", { className: "qr", src: image, alt: t`A code with the address ${link}` }),
      h("p", { className: "hint" }, t`Is Telegram on this device? ${out(link, t("Open the bot"))}. The code is good for ten minutes and one person.`),
      h("footer", {}, button("copy", t("Copy the link"), { className: "outline", onclick: () => copy(link) })),
    ];
  }, { className: "narrow" });
});

const options = (now) => dialog(TITLE, (close) => {
  const change = (name) => attempt(async (on) => { await api("PUT", "telegram", { [name]: on }); now[name] = on; });
  return [
    toggle(t("Use my logins for tasks from there"), now.logins, change("logins"), t("The rules under Safety apply as always, and Flow asks before it buys something.")),
    toggle(t("Tell me there about other tasks too"), now.alerts, change("alerts"), t("Those that you start here, and routines.")),
    h("footer", {}, h("button", { type: "button", className: "primary", onclick: close }, t("Done"))),
  ];
});
