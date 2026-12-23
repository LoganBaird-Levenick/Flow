// Several people share one Flow: who is here, going to another place of one's own, and Settings → People.
import { actions, dialog, field, segments, sure } from "./controls.js";
import { showCode } from "./devices.js";
import { $, api, attempt, button, h, icon, keep, toast, who } from "./dom.js";
import { ago } from "./tasks.js";
import { plural, t } from "./words.js";

const HUES = [172, 262, 28, 338, 205, 96, 48, 300];
const called = (person) => person.name || (person.first ? t("You") : t("Somebody"));

/** The first letter in a circle. Everybody keeps their colour. */
export function face(person) {
  const sum = [...person.id].reduce((total, letter) => total + letter.charCodeAt(0), 0);
  const node = h("span", { className: "face", "aria-hidden": "true" }, person.name ? [...person.name][0].toUpperCase() : icon("user-round"));
  node.style.setProperty("--hue", person.first ? HUES[0] : HUES[1 + (sum % (HUES.length - 1))]);
  return node;
}

const enter = attempt(async (id) => {
  await api("POST", `people/${id}/enter`);
  location.assign("/"); // everything on this page is about the other place
});

/** What the server says about who is here. The name is only shown if there is somebody else. */
export function peopleAre({ person, places, people }) {
  Object.assign(who, { id: person.id, first: person.first });
  const box = $("me");
  box.hidden = people < 2;
  keep(box, [person, places], () => {
    if (places.length < 2) return [h("a", { href: "#/settings/people", title: called(person) }, face(person), h("span", {}, called(person)))];
    const change = h("button", { type: "button", title: t`${called(person)}. Go to another place` }, face(person), h("span", {}, called(person)), icon("chevron-down", "small"));
    return [actions(change, () => [
      ...places.map((one) => ({ icon: one.id === person.id ? "check" : "user-round", label: called(one), hint: one.second ? t("A place of its own") : "", run: () => (one.id === person.id ? null : enter(one.id)) })),
      { icon: "users", label: t("People"), run: () => { location.hash = "#/settings/people"; } },
    ])];
  });
}

// -- the page -----------------------------------------------------------------------------

export const showPeople = attempt(async (render) => {
  const now = await api("GET", "people");
  const again = () => { showPeople(render); dispatchEvent(new Event("flow-learn")); };
  const host = now.all.find((one) => one.first);
  render(h("section", { className: "block" },
    h("div", { className: "block-head" }, h("h2", {}, t("Who uses this Flow")), now.may_change && now.all.length < now.most ? button("user-plus", t("Add somebody"), { className: "outline", onclick: () => add(host, again) }) : null),
    h("p", {}, t("Everybody has their own logins, tasks, files, routines and alerts, and cannot see those of the others. The models and what they may cost are for all together.")),
    h("div", { className: "panel" }, now.all.map((one) => item(one, now, again))),
    now.all.length > 1 || !now.may_change ? h("p", { className: "hint" }, t("The pages of Flow keep people apart. Whoever has the password of this computer can still read what is stored on it."))
      : h("p", { className: "hint" }, t("You can also add a second place for yourself, for example to keep work and private accounts apart."))));
});

function item(one, now, again) {
  const own = one.here ? t("You are here") : one.yours ? (one.second ? t("Your second place") : t("Your first place")) : one.devices ? plural(one.devices, "1 device, last here {1}", "{0} devices, last here {1}", ago(one.seen)) : t("Has not come yet");
  const menu = [
    { icon: "pencil", label: t("Rename"), run: () => rename(one, again) },
    now.may_change && !one.yours && one.devices ? { icon: "log-out", label: t("Sign out all devices"), hint: t("If they are lost. Then you can let in a new one."), run: attempt(async () => {
      if (!await sure(t`Sign out ${called(one)}?`, t("On all of their devices. They will need a new code from you to get back in."), t("Sign out"))) return;
      await api("DELETE", `people/${one.id}/devices`);
      again();
    }) } : null,
    now.may_change && !one.first ? { icon: "trash", label: t("Delete"), danger: true, run: attempt(async () => {
      if (!await sure(t`Delete ${called(one)}?`, t("All of their tasks, files, routines and saved logins are erased from this computer, and their browser as well. This cannot be undone."), t("Delete everything"))) return;
      await api("DELETE", `people/${one.id}`);
      if (one.here) location.assign("/"); else { toast(t`${called(one)} is not here any more`); again(); }
    }) } : null,
  ];
  return h("div", { className: "item" }, face(one), h("span", {}, h("strong", {}, called(one)), h("small", {}, own)),
    one.yours && !one.here ? h("button", { type: "button", className: "outline", onclick: () => enter(one.id) }, t("Go there")) : null,
    now.may_change && !one.yours && !one.devices ? h("button", { type: "button", className: "outline", onclick: () => letIn(one, again) }, t("Let them in")) : null,
    actions(button("ellipsis", t`More about ${called(one)}`, { bare: true }), () => menu));
}

const letIn = attempt(async (person, again) => {
  const local = ["localhost", "127.0.0.1", "[::1]"].includes(location.hostname);
  const made = await api("POST", `people/${person.id}/invitation`, local ? {} : { address: location.origin });
  const only = made.address.startsWith("http://localhost");
  showCode(t`Let ${called(person)} in`, made, async () => {
    const { all } = await api("GET", "people");
    return all.find((one) => one.id === person.id)?.devices ? t`${called(person)} is here` : "";
  }, again, only ? h("p", { className: "hint" }, t`So far, only this computer can reach Flow, so this works in another browser here. For phones and other computers, set up ${h("a", { href: "#/settings/devices" }, t("Devices"))} first.`) : null);
});

function add(host, again) {
  dialog(t("Add somebody"), (close) => {
    const name = h("input", { required: true, maxLength: 40, autocomplete: "off", autofocus: true, placeholder: t("Anna") });
    const me = host.name ? null : h("input", { required: true, maxLength: 40, autocomplete: "name" });
    const kind = segments(t("For whom"), [["other", t("Somebody else")], ["mine", t("Myself, once more")]], "other", (value) => { name.placeholder = value === "mine" ? t("Work") : t("Anna"); });
    const save = h("button", { className: "primary" }, t("Add"));
    return h("form", { className: "fields", onsubmit: attempt(async (event) => {
      event.preventDefault();
      save.disabled = true;
      save.replaceChildren(icon("loader-circle", "spin"), t("Starting their browser…"));
      try {
        const person = await api("POST", "people", { name: name.value, mine: kind.value === "mine", me: me?.value });
        close();
        again();
        if (person.second) toast(t`${person.name} is ready. Your name in the sidebar takes you there.`); else letIn(person, again);
      } finally { save.disabled = false; save.replaceChildren(t("Add")); }
    }) },
    h("div", { className: "wide" }, kind), field(t("Name"), name, null, "wide"),
    me ? field(t("Your own name"), me, t("So that you can tell each other apart."), "wide") : null,
    h("p", { className: "hint wide" }, t("Each one has a browser that stays open. That takes one of the places for browsers that work at the same time.")),
    h("footer", { className: "wide" }, h("button", { type: "button", className: "outline", onclick: close }, t("Cancel")), save));
  }, { className: "narrow" });
}

function rename(person, again) {
  dialog(t("Rename"), (close) => {
    const name = h("input", { value: person.name, required: true, maxLength: 40 });
    return h("form", { className: "fields", onsubmit: attempt(async (event) => {
      event.preventDefault();
      await api("PATCH", `people/${person.id}`, { name: name.value });
      close();
      again();
    }) }, field(t("Name"), name, null, "wide"), h("footer", { className: "wide" }, h("button", { type: "button", className: "outline", onclick: close }, t("Cancel")), h("button", { className: "primary" }, t("Save"))));
  }, { className: "narrow" });
}
