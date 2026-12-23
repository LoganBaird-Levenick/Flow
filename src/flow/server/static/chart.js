// Values over time as lines. Drawn as SVG, without a library.
import { h, icon } from "./dom.js";
import { words } from "./tables.js";
import { locale, t } from "./words.js";

const NS = "http://www.w3.org/2000/svg";
const HEIGHT = 236, TOP = 14, BOTTOM = 26;

const s = (tag, props, ...children) => {
  const node = document.createElementNS(NS, tag);
  for (const [name, value] of Object.entries(props)) node.setAttribute(name, value);
  node.append(...children);
  return node;
};

/** 0, 5, 10 rather than 0, 4.7, 9.4. */
function ticks(low, high, most) {
  const rough = (high - low) / most || Math.abs(high) || 1, power = 10 ** Math.floor(Math.log10(rough));
  const step = [1, 2, 2.5, 5, 10].map((n) => n * power).find((n) => n >= rough);
  const found = [];
  for (let at = Math.floor(low / step) * step; at < high + step; at += step) found.push(Number(at.toPrecision(12)));
  return found;
}

const DAY = 86400;
/** Moments at midnight, or at full hours for a short time. */
function moments(from, to, most) {
  const span = to - from, date = new Date(from * 1000), found = [];
  const hours = [1, 2, 3, 6, 12].find((n) => span / 3600 / n <= most);
  const days = hours ? 0 : [1, 2, 7, 14, 30, 61, 91, 182, 365].find((n) => span / DAY / n <= most) || 730;
  date.setMinutes(0, 0, 0);
  if (!hours) date.setHours(0);
  if (hours) date.setHours(Math.ceil(date.getHours() / hours) * hours);
  while (date / 1000 <= to) {
    if (date / 1000 >= from) found.push(date / 1000);
    if (hours) date.setHours(date.getHours() + hours); else date.setDate(date.getDate() + days);
  }
  return found.map((at) => [at, new Date(at * 1000).toLocaleString(locale, hours && span < 2 * DAY ? { hour: "numeric", minute: "2-digit" } : span > 400 * DAY ? { month: "short", year: "numeric" } : { day: "numeric", month: "short" })]);
}

/** €420 or 72 m². */
export function amount(value, unit) {
  const text = value.toLocaleString(locale, { maximumFractionDigits: Math.abs(value) < 1 ? 4 : 2, minimumFractionDigits: /^[€$£¥]$/.test(unit) && value % 1 ? 2 : 0 });
  return /^[€$£¥₹₩₺₽₴₪฿]$/.test(unit) ? `${text.startsWith("-") ? "-" : ""}${unit}${text.replace("-", "")}` : unit === "%" ? `${text}%` : unit ? `${text} ${unit}` : text;
}

const at = (points, time) => { // the value that was known at a moment
  let found = null;
  for (const point of points) { if (point[0] > time) break; found = point; }
  return found && found[1];
};
const moment = (time) => new Date(time * 1000).toLocaleString(locale, { day: "numeric", month: "short", year: "numeric", hour: "numeric", minute: "2-digit" });

/** A chart for one field: {field, unit, lines: [{name, points: [[time, value], …]}], more}. */
export function lineChart({ field, unit, lines, more }) {
  const single = lines.length === 1;
  const plot = h("div", { className: "plot" });
  const tip = h("div", { className: "tip", hidden: true });
  const all = lines.flatMap((line) => line.points);
  const times = [...new Set(all.map(([time]) => time))].sort((a, b) => a - b);
  const what = field ? words(field) : t("Number of entries");
  let place = () => {};

  const draw = (width) => {
    const values = all.map(([, value]) => value), grid = ticks(Math.min(...values), Math.max(...values), 4);
    const low = grid[0], high = grid.at(-1), from = times[0], to = times.at(-1);
    const left = 12 + 7.2 * Math.max(...grid.map((value) => amount(value, unit).length));
    // The latest values at the ends of the lines, if they do not run into each other.
    const ends = lines.map((line) => line.points.at(-1)), y = (value) => TOP + (HEIGHT - TOP - BOTTOM) * (1 - (value - low) / (high - low || 1));
    const heights = ends.map(([, value]) => y(value)).sort((a, b) => a - b);
    const labelled = heights.every((value, i) => !i || value - heights[i - 1] > 15);
    const right = labelled ? 14 + 7.6 * Math.max(...ends.map(([, value]) => amount(value, unit).length)) : 14;
    const x = (time) => left + (width - left - right) * (time - from) / (to - from || 1);
    const line = s("line", { class: "cross", y1: TOP, y2: HEIGHT - BOTTOM, visibility: "hidden" });
    const dots = lines.map((_, i) => s("circle", { class: `dot s${i + 1}`, r: 4.5, visibility: "hidden" }));
    const svg = s("svg", { viewBox: `0 0 ${width} ${HEIGHT}`, width, height: HEIGHT, role: "img", tabindex: 0, "aria-label": t`${what}, from ${moment(from)} to ${moment(to)}. The values are in the table below. With the arrow keys you go from one to the next.` },
      ...grid.map((value) => s("g", {}, s("line", { class: "grid", x1: left, x2: width - right, y1: y(value), y2: y(value) }), s("text", { x: left - 8, y: y(value) + 4, "text-anchor": "end" }, amount(value, unit)))),
      ...moments(from, to, Math.max(2, Math.floor((width - left - right) / 84))).map(([time, text]) => s("text", { x: x(time), y: HEIGHT - 7, "text-anchor": x(time) < left + 20 ? "start" : "middle" }, text)),
      line,
      ...lines.map(({ points }, i) => s("path", { class: `line s${i + 1}`, d: points.map(([time, value], n) => `${n ? "L" : "M"}${x(time).toFixed(1)} ${y(value).toFixed(1)}`).join("") })),
      ...lines.map((_, i) => s("circle", { class: `dot s${i + 1}`, r: 4, cx: x(ends[i][0]), cy: y(ends[i][1]) })),
      ...(labelled ? ends.map(([time, value]) => s("text", { class: "end", x: x(time) + 9, y: y(value) + 4 }, amount(value, unit))) : []),
      ...dots);
    place = (index) => {
      const hidden = index === null, time = times[index];
      tip.hidden = hidden;
      line.setAttribute("visibility", hidden ? "hidden" : "visible");
      for (const dot of dots) dot.setAttribute("visibility", "hidden");
      if (hidden) return;
      line.setAttribute("x1", x(time));
      line.setAttribute("x2", x(time));
      const rows = lines.map((one, i) => {
        const value = time > one.points.at(-1)[0] ? null : at(one.points, time);
        if (value === null) return null;
        dots[i].setAttribute("cx", x(time));
        dots[i].setAttribute("cy", y(value));
        dots[i].setAttribute("visibility", "visible");
        return h("div", {}, h("i", { className: `key s${i + 1}` }), h("strong", {}, amount(value, unit)), single ? null : h("span", {}, one.name));
      });
      tip.replaceChildren(h("small", {}, moment(time)), ...rows.filter(Boolean));
      const side = x(time) > width / 2;
      tip.style.left = side ? "" : `${x(time) + 12}px`;
      tip.style.right = side ? `${width - x(time) + 12}px` : "";
    };
    let now = times.length - 1;
    const near = (event) => {
      const wanted = from + (event.clientX - svg.getBoundingClientRect().left - left) / (width - left - right) * (to - from);
      now = times.reduce((best, time, i) => (Math.abs(time - wanted) < Math.abs(times[best] - wanted) ? i : best), 0);
      place(now);
    };
    svg.addEventListener("pointermove", near);
    svg.addEventListener("pointerdown", near);
    svg.addEventListener("pointerleave", () => place(null));
    svg.addEventListener("focus", () => place(now));
    svg.addEventListener("blur", () => place(null));
    svg.addEventListener("keydown", (event) => {
      const move = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
      if (!move) return;
      event.preventDefault();
      now = Math.max(0, Math.min(times.length - 1, now + move));
      place(now);
    });
    plot.replaceChildren(svg, tip);
  };

  let drawn = 0;
  new ResizeObserver(([{ contentRect: { width } }]) => { if (Math.abs(width - drawn) > 1 && width > 0) draw(drawn = width); }).observe(plot);
  return h("figure", { className: "chart" },
    single ? null : h("ul", { className: "legend" }, lines.map((one, i) => h("li", {}, h("i", { className: `key s${i + 1}` }), one.name)), more ? h("li", { className: "hint" }, t`and ${more} more, in the files`) : null),
    plot,
    h("details", {}, h("summary", { className: "hint" }, t("As a table"), icon("chevron-right", "small")), h("div", { className: "scroll md" }, h("table", {},
      h("thead", {}, h("tr", {}, h("th", {}, t("Time")), lines.map((one) => h("th", {}, single ? what : one.name)))),
      h("tbody", {}, times.toReversed().slice(0, 200).map((time) => h("tr", {}, h("td", {}, moment(time)), lines.map((one) => {
        const value = time > one.points.at(-1)[0] ? null : at(one.points, time);
        return h("td", {}, value === null ? "" : amount(value, unit));
      }))))))));
}
