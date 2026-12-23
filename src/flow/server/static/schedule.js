// When a routine runs: words for it, and the fields to choose it.
import { h } from "./dom.js";
import { select } from "./controls.js";

const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
let routines = []; // those that one can follow
export const routinesAre = (list) => { routines = list; };
/** The routines that start after another. */
export const followers = (id) => routines.filter((one) => one.schedule?.after === id);

export const zone = () => Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";

const same = (a, b) => a.length === b.length && a.every((day) => b.includes(day));
const ordinal = (n) => `${n}${[11, 12, 13].includes(n) ? "th" : { 1: "st", 2: "nd", 3: "rd" }[n % 10] || "th"}`;

/** `where` is the time zone it follows. It is named if it is not the one of the user. */
export function scheduleWords(schedule, where = zone()) {
  const words = plainWords(schedule);
  return schedule?.time && where !== zone() ? `${words}, ${where} time` : words;
}

function plainWords(schedule) {
  if (!schedule) return "Only when you start it";
  if (schedule.after) {
    const name = routines.find((one) => one.id === schedule.after)?.title || "another routine";
    return `After “${name}”${schedule.when === "always" ? "" : ", when it finds something new"}`;
  }
  if (schedule.every) {
    const minutes = schedule.every;
    if (minutes % 1440 === 0) return minutes === 1440 ? "Every 24 hours" : `Every ${minutes / 1440} days`;
    if (minutes % 60 === 0) return minutes === 60 ? "Every hour" : `Every ${minutes / 60} hours`;
    return `Every ${minutes} minutes`;
  }
  if (schedule.day) return `Every month on the ${ordinal(schedule.day)} at ${clockWords(schedule.time)}`;
  const { days } = schedule, time = clockWords(schedule.time);
  if (!days || days.length === 7) return `Every day at ${time}`;
  if (same(days, [0, 1, 2, 3, 4])) return `Weekdays at ${time}`;
  if (same(days, [5, 6])) return `Weekends at ${time}`;
  return `${days.map((day) => DAYS[day]).join(", ")} at ${time}`;
}

/** 08:00 or 8:00 AM, whichever the user is used to. */
const clockWords = (time) => {
  const [hour, minute] = time.split(":").map(Number);
  return new Date(2000, 0, 1, hour, minute).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
};

/** When something happens next, close to how people say it. */
export function soon(time) {
  if (!time) return "";
  const at = new Date(time * 1000), minutes = Math.round((at - Date.now()) / 60000);
  if (minutes < 1) return "now";
  if (minutes < 60) return `in ${minutes} min`;
  const clock = at.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  const day = (date) => new Date(date).setHours(0, 0, 0, 0);
  const ahead = Math.round((day(at) - day(Date.now())) / 86400000);
  if (ahead < 2) return `${ahead ? "tomorrow" : "today"} at ${clock}`;
  return `${at.toLocaleDateString([], ahead < 7 ? { weekday: "long" } : { day: "numeric", month: "short" })} at ${clock}`;
}

const kindOf = (schedule) => {
  if (!schedule) return "never";
  if (schedule.after) return "after";
  if (schedule.every) return "every";
  if (schedule.day) return "month";
  if (!schedule.days || schedule.days.length === 7) return "day";
  return same(schedule.days, [0, 1, 2, 3, 4]) ? "work" : "days";
};

/** Fields for a schedule. `root.value` is what the server takes. `self`: the routine it is for. */
export function scheduleFields(schedule, onchange = () => {}, self = "") {
  const changed = () => { arrange(); onchange(root.value); };
  const others = routines.filter((one) => one.id !== self);
  const first = select(others.map((one) => [one.id, one.title]), schedule?.after || others[0]?.id, changed);
  first.setAttribute("aria-label", "The routine before");
  const news = select([["changes", "when it finds something new"], ["always", "each time"]], schedule?.when || "changes", changed);
  news.setAttribute("aria-label", "Whether each time");
  const kind = select([["day", "Every day"], ["work", "On weekdays"], ["days", "On certain days"], ["month", "Every month"], ["every", "Every few hours"], ...(others.length ? [["after", "After another routine"]] : []), ["never", "Only when I start it"]], kindOf(schedule), changed);
  const time = h("input", { type: "time", value: schedule?.time || "08:00", required: true, onchange: changed, "aria-label": "Time" });
  const chosen = new Set(kindOf(schedule) === "days" ? schedule.days : [0]);
  const days = h("div", { className: "days", role: "group", "aria-label": "Days" }, DAYS.map((name, day) => h("label", {},
    h("input", { type: "checkbox", checked: chosen.has(day), onchange: (event) => {
      if (event.target.checked) chosen.add(day); else if (chosen.size > 1) chosen.delete(day); else event.target.checked = true;
      changed();
    } }), h("span", {}, name))));
  const date = select(Array.from({ length: 31 }, (_, i) => [i + 1, `on the ${ordinal(i + 1)}`]), schedule?.day || 1, changed);
  date.setAttribute("aria-label", "Day of the month");
  const often = select([[15, "15 minutes"], [30, "30 minutes"], [60, "hour"], [120, "2 hours"], [240, "4 hours"], [360, "6 hours"], [720, "12 hours"]], schedule?.every || 60, changed);
  if (schedule?.every && often.value !== String(schedule.every)) {
    often.append(h("option", { value: schedule.every, selected: true }, scheduleWords(schedule).replace(/^Every /, "")));
  }
  often.setAttribute("aria-label", "Interval");
  kind.setAttribute("aria-label", "How often");
  const at = h("span", { className: "hint" }, "at"), each = h("span", { className: "hint" }, "every");
  const root = h("div", { className: "schedule" }, kind, first, news, each, often, date, at, time, days);
  const arrange = () => {
    const k = kind.value;
    time.hidden = at.hidden = k === "never" || k === "every" || k === "after";
    first.hidden = news.hidden = k !== "after";
    days.hidden = k !== "days";
    date.hidden = k !== "month";
    often.hidden = each.hidden = k !== "every";
  };
  arrange();
  Object.defineProperty(root, "value", { get: () => {
    switch (kind.value) {
      case "never": return null;
      case "after": return { after: first.value, when: news.value };
      case "every": return { every: Number(often.value) };
      case "month": return { time: time.value || "08:00", day: Number(date.value) };
      case "work": return { time: time.value || "08:00", days: [0, 1, 2, 3, 4] };
      case "days": return { time: time.value || "08:00", days: [...chosen].sort() };
      default: return { time: time.value || "08:00", days: [0, 1, 2, 3, 4, 5, 6] };
    }
  } });
  return root;
}
