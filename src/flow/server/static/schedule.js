// When a routine runs: words for it, and the fields to choose it.
import { h } from "./dom.js";
import { select } from "./controls.js";
import { lang, locale, plural, t } from "./words.js";

const DAYS = [1, 2, 3, 4, 5, 6, 7].map((day) => new Date(2024, 0, day).toLocaleDateString(locale, { weekday: "short" })); // the first was a Monday
let routines = []; // those that one can follow
export const routinesAre = (list) => { routines = list; };
/** The routines that start after another. */
export const followers = (id) => routines.filter((one) => one.schedule?.after === id);

export const zone = () => Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";

const same = (a, b) => a.length === b.length && a.every((day) => b.includes(day));
const ordinal = (n) => lang !== "en" ? n : `${n}${[11, 12, 13].includes(n) ? "th" : { 1: "st", 2: "nd", 3: "rd" }[n % 10] || "th"}`;

/** `where` is the time zone it follows. It is named if it is not the one of the user. */
export function scheduleWords(schedule, where = zone()) {
  const words = plainWords(schedule);
  return schedule?.time && where !== zone() ? t`${words}, ${where} time` : words;
}

function plainWords(schedule) {
  if (!schedule) return t("Only when you start it");
  if (schedule.after) {
    const name = routines.find((one) => one.id === schedule.after)?.title || t("another routine");
    return schedule.when === "always" ? t`After “${name}”` : t`After “${name}”, when it finds something new`;
  }
  if (schedule.every) return everyWords(schedule.every);
  if (schedule.day) return t`Every month on the ${ordinal(schedule.day)} at ${clockWords(schedule.time)}`;
  const { days } = schedule, time = clockWords(schedule.time);
  if (!days || days.length === 7) return t`Every day at ${time}`;
  if (same(days, [0, 1, 2, 3, 4])) return t`Weekdays at ${time}`;
  if (same(days, [5, 6])) return t`Weekends at ${time}`;
  return t`${days.map((day) => DAYS[day]).join(", ")} at ${time}`;
}

function everyWords(minutes) {
  if (minutes % 1440 === 0) return plural(minutes / 1440, "Every 24 hours", "Every {0} days");
  if (minutes % 60 === 0) return plural(minutes / 60, "Every hour", "Every {0} hours");
  return t`Every ${minutes} minutes`;
}

/** 08:00 or 8:00 AM, whichever the user is used to. */
const clockWords = (time) => {
  const [hour, minute] = time.split(":").map(Number);
  return new Date(2000, 0, 1, hour, minute).toLocaleTimeString(locale, { hour: "numeric", minute: "2-digit" });
};

/** When something happens next, close to how people say it. */
export function soon(time) {
  if (!time) return "";
  const at = new Date(time * 1000), minutes = Math.round((at - Date.now()) / 60000);
  if (minutes < 1) return t("now");
  if (minutes < 60) return t`in ${minutes} min`;
  const clock = at.toLocaleTimeString(locale, { hour: "numeric", minute: "2-digit" });
  const day = (date) => new Date(date).setHours(0, 0, 0, 0);
  const ahead = Math.round((day(at) - day(Date.now())) / 86400000);
  if (ahead < 2) return ahead ? t`tomorrow at ${clock}` : t`today at ${clock}`;
  return t`${at.toLocaleDateString(locale, ahead < 7 ? { weekday: "long" } : { day: "numeric", month: "short" })} at ${clock}`;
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
  first.setAttribute("aria-label", t("The routine before"));
  const news = select([["changes", t("when it finds something new")], ["always", t("each time")]], schedule?.when || "changes", changed);
  news.setAttribute("aria-label", t("Whether each time"));
  const kind = select([["day", t("Every day")], ["work", t("On weekdays")], ["days", t("On certain days")], ["month", t("Every month")], ["every", t("Every few hours")], ...(others.length ? [["after", t("After another routine")]] : []), ["never", t("Only when I start it")]], kindOf(schedule), changed);
  const time = h("input", { type: "time", value: schedule?.time || "08:00", required: true, onchange: changed, "aria-label": t("Time") });
  const chosen = new Set(kindOf(schedule) === "days" ? schedule.days : [0]);
  const days = h("div", { className: "days", role: "group", "aria-label": t("Days") }, DAYS.map((name, day) => h("label", {},
    h("input", { type: "checkbox", checked: chosen.has(day), onchange: (event) => {
      if (event.target.checked) chosen.add(day); else if (chosen.size > 1) chosen.delete(day); else event.target.checked = true;
      changed();
    } }), h("span", {}, name))));
  const date = select(Array.from({ length: 31 }, (_, i) => [i + 1, t`on the ${ordinal(i + 1)}`]), schedule?.day || 1, changed);
  date.setAttribute("aria-label", t("Day of the month"));
  const often = select([15, 30, 60, 120, 240, 360, 720].map((minutes) => [minutes, everyWords(minutes)]), schedule?.every || 60, changed);
  if (schedule?.every && often.value !== String(schedule.every)) {
    often.append(h("option", { value: schedule.every, selected: true }, everyWords(schedule.every)));
  }
  often.setAttribute("aria-label", t("Interval"));
  kind.setAttribute("aria-label", t("How often"));
  const at = h("span", { className: "hint" }, t("at"));
  const root = h("div", { className: "schedule" }, kind, first, news, often, date, at, time, days);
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
