// Settings → Devices: Flow as an app on this device, alerts on it, and who else may open Flow.
import { actions, dialog, field, sure, toggle } from "./controls.js";
import { api, attempt, button, copy, h, icon, recall, remember, toast, who } from "./dom.js";
import { ago } from "./tasks.js";

const LOCAL = ["localhost", "127.0.0.1", "[::1]"].includes(location.hostname);
const APPLE = /iPhone|iPad/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
const isApp = () => matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;
const step = (...content) => h("li", {}, h("div", {}, content));
const canPush = () => "serviceWorker" in navigator && "PushManager" in globalThis;

// -- this device --------------------------------------------------------------------------

let install = null; // what Chrome gives us if the page can become an app
addEventListener("beforeinstallprompt", (event) => { event.preventDefault(); install = event; dispatchEvent(new Event("flow-installable")); });
addEventListener("appinstalled", () => { install = null; toast("Flow is an app on this device now"); });

export function initDevices() {
  navigator.serviceWorker?.register("/sw.js").catch(() => { /* only over https, or on this computer */ });
  navigator.serviceWorker?.addEventListener("message", ({ data }) => {
    if (!data.go) return;
    const address = new URL(data.go, location.href), place = address.searchParams.get("in");
    if (place && place !== who.id) location.assign(address); else location.hash = address.hash || "#/";
  });
}

function appItem() {
  if (isApp()) return null;
  const row = (action) => h("div", { className: "item" }, icon("smartphone"), h("span", {}, h("strong", {}, "Flow as an app"), h("small", {}, "With its own window and a place on the home screen")), action);
  if (install) return row(button("download", "Install", { className: "outline", onclick: async () => { await install.prompt(); } }));
  if (APPLE) return row(button("plus", "Show how", { className: "outline", onclick: appleSteps }));
  return null; // this browser cannot, or it has offered it itself
}

const appleSteps = attempt(async () => {
  const { code } = await api("POST", "devices/invitation", {});
  dialog("Put Flow on the home screen", (close) => [
    h("ol", { className: "steps" },
      step("Tap Share, then ", h("b", {}, "Add to Home Screen"), "."),
      step("Open Flow from there. The first time, it asks for a code:", h("div", { className: "snippet" }, h("pre", { className: "code" }, code), button("copy", "Copy the code", { bare: true, onclick: () => copy(code) }))),
      step("Come back to this page in the app, and switch on alerts.")),
    h("p", { className: "hint" }, "The code is good for ten minutes. An app does not share the sign-in of Safari, so it needs its own."),
    h("footer", {}, h("button", { type: "button", className: "primary", onclick: close }, "Done")),
  ]);
});

// -- alerts on this device ----------------------------------------------------------------

const pushIsOn = () => recall("flow-push", false) && globalThis.Notification?.permission === "granted";
const tabIsOn = () => recall("flow-notify", false) && globalThis.Notification?.permission === "granted";

/** Switch alerts on. Returns whether they arrive even when Flow is not open. */
async function switchOn() {
  if (!globalThis.Notification) throw new Error(APPLE && !isApp() ? "On an iPhone or iPad this works in the app. Put Flow on the home screen first." : "This browser cannot show alerts here. It needs an address that starts with https.");
  if (await Notification.requestPermission() !== "granted") throw new Error("Your browser does not allow notifications from this page. You can change that next to the address.");
  if (canPush()) {
    try {
      const { pushManager } = await navigator.serviceWorker.ready;
      const { key } = await api("GET", "devices/push");
      const subscription = await pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key });
      await api("PUT", "devices/push", subscription.toJSON());
      return true;
    } catch (error) { console.warn("no push service", error); } // some browsers come without one
  }
  return false;
}

async function switchOff() {
  if (!canPush()) return;
  const registration = await navigator.serviceWorker.getRegistration();
  await (await registration?.pushManager.getSubscription())?.unsubscribe();
  await api("DELETE", "devices/push");
}

export function alertItem() {
  const note = h("small");
  const describe = () => { note.textContent = pushIsOn() ? "Even when Flow is not open here" : tabIsOn() ? "While Flow is open in a tab" : "Alerts of this device itself, without another app"; };
  const turn = toggle("", pushIsOn() || tabIsOn(), async (on) => {
    turn.input.disabled = true;
    try {
      const push = on ? await switchOn() : (await switchOff(), false);
      remember("flow-push", push);
      remember("flow-notify", on && !push);
      if (push) { await api("POST", "devices/push/test"); toast("A test message is on its way"); }
    } catch (error) { turn.input.checked = !on; toast(error); }
    turn.input.disabled = false;
    describe();
  });
  turn.input.setAttribute("aria-label", "Alerts on this device");
  describe();
  return h("div", { className: "item" }, icon("bell-ring"), h("span", {}, h("strong", {}, "Alerts on this device"), note), turn);
}

/** A notification from this page. Devices with real alerts get them from the server instead. */
export function notify(title, text, href) {
  if (pushIsOn() || !tabIsOn() || !document.hidden) return;
  try {
    const note = new Notification(title, { body: text, icon: "/static/icon.svg", tag: href });
    note.onclick = () => { focus(); location.hash = href; note.close(); };
  } catch { /* phones only allow them from a service worker */ }
}

// -- the others ---------------------------------------------------------------------------

export const showDevices = attempt(async (render) => {
  const { devices, address } = await api("GET", "devices");
  const again = () => showDevices(render);
  addEventListener("flow-installable", again, { once: true });
  const reachable = address || !LOCAL;
  render(
    h("section", { className: "block" }, h("h2", {}, "This device"), h("div", { className: "panel" }, appItem(), alertItem())),
    h("section", { className: "block" }, h("h2", {}, "Who may open Flow"),
      h("p", {}, "Each device has a key of its own. Sign one out if you lose it or do not use it any more."),
      h("div", { className: "panel" }, devices.map((device) => deviceItem(device, again)),
        devices.length ? null : h("div", { className: "item" }, icon("key-round"), h("span", {}, "Nobody has signed in yet."))),
      h("div", {}, button("qr-code", "Add a device", { className: "outline", onclick: () => (reachable || !who.first ? invite(again) : dialog("Reach this computer first", () => steps(address, again))) }))),
    who.first ? h("section", { className: "block" }, h("h2", {}, "How others reach this computer"), steps(address, again)) : null);
});

function deviceItem(device, again) {
  const picture = /iPhone|Android|iPad/.test(device.name) ? "smartphone" : "monitor";
  return h("div", { className: "item" }, icon(picture),
    h("span", {}, h("strong", {}, device.name), h("small", {}, [device.this ? "This device" : `Last here ${ago(device.seen)}`, device.alerts ? "gets alerts" : ""].filter(Boolean).join(", "))),
    actions(button("ellipsis", `More about ${device.name}`, { bare: true }), () => [
      { icon: "pencil", label: "Rename", run: () => rename(device, again) },
      { icon: "log-out", label: "Sign out", danger: true, run: attempt(async () => {
        if (!await sure(`Sign out ${device.name}?`, device.this ? "This is the device you are using. You will need a new link or code to get back in." : "It will need a new code to get back in.", "Sign out")) return;
        await api("DELETE", `devices/${device.id}`);
        if (device.this) location.reload(); else again();
      }) },
    ]));
}

function rename(device, again) {
  dialog("Rename the device", (close) => {
    const name = h("input", { value: device.name, required: true, maxLength: 60 });
    return h("form", { className: "fields", onsubmit: attempt(async (event) => {
      event.preventDefault();
      await api("PATCH", `devices/${device.id}`, { name: name.value });
      close();
      again();
    }) }, field("Name", name, null, "wide"), h("footer", { className: "wide" }, h("button", { type: "button", className: "outline", onclick: close }, "Cancel"), h("button", { className: "primary" }, "Save")));
  });
}

const invite = attempt(async (again) => {
  const known = new Set((await api("GET", "devices")).devices.map(({ id }) => id));
  const made = await api("POST", "devices/invitation", LOCAL ? {} : { address: location.origin });
  showCode("Add a device", made, async () => {
    const added = (await api("GET", "devices")).devices.find(({ id }) => !known.has(id));
    return added ? `${added.name} is signed in` : "";
  }, again);
});

/** A code that lets in one device. `arrived` is asked whether that has happened, and says it in words. */
export function showCode(title, { code, link, image }, arrived, again, note = null) {
  dialog(title, (close, box) => {
    const watch = setInterval(async () => {
      const words = await arrived().catch(() => "");
      if (!words || !box.open) return;
      close();
      toast(words);
      again();
    }, 2000);
    box.addEventListener("close", () => clearInterval(watch));
    return [
      h("p", {}, "Scan this with the camera of the phone, and open the link in its browser."),
      h("img", { className: "qr", src: image, alt: `A code with the address ${link}` }),
      h("p", {}, "Or open ", h("b", {}, new URL(link).origin), " there and enter ", h("b", { className: "code" }, code), "."),
      note,
      h("p", { className: "hint" }, "It is good for ten minutes and one device."),
      h("footer", {}, button("copy", "Copy the link", { className: "outline", onclick: () => copy(link) })),
    ];
  }, { className: "narrow" });
}

function steps(address, again) {
  const input = h("input", { type: "url", value: address, placeholder: "https://my-pc.tail1234.ts.net", spellcheck: false });
  const save = h("form", { className: "row", onsubmit: attempt(async (event) => {
    event.preventDefault();
    await api("PUT", "devices/address", { address: input.value });
    toast("Saved");
    again();
  }) }, field("Address", input, "Messages to your phone link to it as well. Without https, apps and alerts do not work on phones."), h("button", { className: "outline" }, "Save"));
  return h("div", { className: "panel pad" },
    h("p", {}, "Flow listens on this computer only. ", h("a", { href: "https://tailscale.com/download", target: "_blank", rel: "noreferrer" }, "Tailscale"), " connects your own devices with each other, encrypted and closed to everybody else. It is free for personal use."),
    h("ol", { className: "steps" },
      step("Install Tailscale on this computer and on the phone, and sign in to the same account on both."),
      step("On this computer, in the folder of Flow, run", h("div", { className: "snippet" }, h("pre", {}, "./flow phone"), button("copy", "Copy the command", { bare: true, onclick: () => copy("./flow phone") }))),
      step("Scan the code that it shows with your phone.")),
    h("details", { className: "more" }, h("summary", {}, address ? `The address is ${address}` : "Another way, with an address of your own"),
      h("p", { className: "hint" }, "If you have a VPN or a web server that hands requests on to Flow, enter where that is."), save));
}
