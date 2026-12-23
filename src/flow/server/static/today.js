// One page a day with everything that the routines have found.
import { blank, dialog, field, toggle } from "./controls.js";
import { $, api, attempt, h, icon, keep, toast } from "./dom.js";
import { markdown } from "./markdown.js";
import { zone } from "./schedule.js";
import { table } from "./tables.js";

let shown = null;

const clock = (time) => new Date(time * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
const path = (day) => `#/today${day ? `/${day}` : ""}`;

export function leaveToday() { shown = null; }

export const showToday = attempt(async (day) => {
  shown = day;
  const page = await api("GET", `today?zone=${encodeURIComponent(zone())}${day ? `&day=${day}` : ""}`);
  if (shown === day) show(page);
});

function show(page) {
  const at = new Date(`${page.day}T12:00`), today = at.toDateString() === new Date().toDateString();
  const news = page.routines.filter((one) => one.changes.length).length, broken = page.routines.filter((one) => one.trouble).length;
  keep($("today"), [page], () => [
    h("a", { className: "back", href: "#/routines" }, icon("arrow-left"), "Routines"),
    h("header", { className: "page-head" },
      h("div", {}, h("h1", { id: "today-title" }, today ? "Today" : at.toLocaleDateString([], { weekday: "long", day: "numeric", month: "long" })),
        today ? h("p", { className: "hint" }, at.toLocaleDateString([], { weekday: "long", day: "numeric", month: "long", year: "numeric" })) : null),
      h("div", { className: "row" },
        h("button", { type: "button", className: "outline", onclick: () => send(page.alert) }, icon("bell"), page.alert.time ? `Sent at ${page.alert.time}` : "Send me this"),
        step("chevron-left", "Earlier", page.before), step("chevron-right", "Later", page.after))),
    page.routines.length ? h("p", { className: "lead" }, [
      `${page.routines.length} ${page.routines.length === 1 ? "routine has" : "routines have"} run.`,
      news ? ` ${news} found something new.` : " Nothing is new.", broken ? ` ${broken} did not work.` : "",
    ].join("")) : null,
    ...(page.routines.length ? page.routines.map(entry) : [h("div", { className: "panel" }, blank("newspaper", today ? "Nothing has run yet today" : "Nothing ran on this day",
      "What your routines find comes together here, one page for each day.", h("a", { className: "button outline", href: page.before ? path(page.before) : "#/routines" }, page.before ? "The last day with results" : "To the routines")))]),
  ]);
}

const step = (picture, name, day) => (day ? h("a", { className: "button bare outline", href: path(day), title: name, "aria-label": name }, icon(picture)) : h("button", { type: "button", className: "bare outline", disabled: true, "aria-label": name }, icon(picture)));

function entry(one) {
  const found = one.value !== null && one.value !== undefined ? table(one.value) : one.text ? markdown(one.text) : null;
  return h("article", { className: "panel pad day" },
    h("header", {}, h("h2", {}, h("a", { href: `#/routines/${one.id}` }, one.title)), h("small", {}, one.runs > 1 ? `${one.runs} runs, the last at ${clock(one.last)}` : clock(one.last))),
    one.trouble ? h("p", { className: "problem" }, icon("circle-x"), h("span", {}, one.trouble, " ", h("a", { href: `#/task/${one.session}` }, "See what happened"))) : null,
    one.changes.length ? h("ul", { className: "news" }, one.changes.map((change) => h("li", {}, h("time", {}, clock(change.time)), h("a", { href: `#/task/${change.session}` }, change.text)))) : null,
    found ? h("details", { open: !one.changes.length && !one.trouble }, h("summary", { className: "hint" }, "The latest result", icon("chevron-right", "small")), found) : null);
}

/** One alert a day instead of many. */
function send(alert) {
  dialog("Send me this page", (close) => {
    const time = h("input", { type: "time", value: alert.time || "18:00", required: true });
    const on = toggle("Once a day, with everything that is new", Boolean(alert.time), (value) => { time.closest(".field").hidden = !value; });
    const at = field("At", time);
    at.hidden = !alert.time;
    return h("form", { className: "fields", onsubmit: attempt(async (event) => {
      event.preventDefault();
      await api("PUT", "today", on.input.checked ? { time: time.value, zone: zone() } : {});
      close();
      toast(on.input.checked ? `You get this page every day at ${time.value}` : "You do not get this page any more", "bell");
      showToday(shown);
    }) },
      h("div", { className: "wide" }, on), at,
      h("p", { className: "hint wide" }, "It comes the way your other alerts do. For routines that should not send anything on their own, choose “Once a day, on the page of the day”."),
      h("footer", { className: "wide" }, h("a", { className: "button quiet", href: "#/settings/alerts", onclick: close }, "Where alerts go"), h("button", { className: "primary" }, "Save")));
  }, { className: "narrow" });
}
