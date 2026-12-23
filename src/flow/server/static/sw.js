// Runs in the background of the browser: shows alerts, and takes a yes or no on them.
// It keeps no copies of pages, so an update of Flow is there at once.

addEventListener("install", () => skipWaiting());
addEventListener("activate", (event) => event.waitUntil(clients.claim()));

/** The message brings translations along, as Flow may be out of reach when they are needed. */
const say = (answer, text) => answer.words?.[text] ?? text;

addEventListener("push", (event) => {
  const { notification, answer } = event.data.json();
  const { title, navigate, ...rest } = notification;
  event.waitUntil(registration.showNotification(title, {
    ...rest,
    icon: "/static/icons/192.png",
    badge: "/static/icons/badge.png",
    renotify: true,
    requireInteraction: Boolean(answer),
    actions: answer ? [{ action: "yes", title: say(answer, "Allow") }, { action: "no", title: say(answer, "Refuse") }] : [],
    data: { navigate, answer },
  }));
});

addEventListener("notificationclick", (event) => {
  event.notification.close();
  const { navigate, answer } = event.notification.data;
  event.waitUntil(event.action && answer ? reply(answer, event.action === "yes", navigate) : open(navigate));
});

async function reply(answer, approved, navigate) {
  const { session, id } = answer;
  const place = new URL(navigate, location.href).search; // whose question it was
  const response = await fetch(`/api/sessions/${session}/answer${place}`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ approved, id }),
  }).catch(() => null);
  if (response?.ok) return;
  // Nobody would notice otherwise that the answer has not arrived.
  const late = response?.status === 409;
  await registration.showNotification(say(answer, late ? "This has been answered already" : "Flow could not be reached"), {
    body: late ? "" : say(answer, "Your answer did not get through. Open Flow to try again."),
    icon: "/static/icons/192.png", badge: "/static/icons/badge.png", tag: navigate, data: { navigate },
  });
}

async function open(address) {
  const windows = await clients.matchAll({ type: "window", includeUncontrolled: true });
  const mine = windows.find((one) => new URL(one.url).origin === location.origin);
  if (!mine) return clients.openWindow(address);
  await mine.focus();
  mine.postMessage({ go: address });
}
