// Small helpers shared by all modules.
import { ICONS } from "./icons.js";
import { locale, said, t } from "./words.js";

/** Create an element. Strings become text nodes, never HTML. */
export function h(tag, props = {}, ...children) {
  const element = document.createElement(tag);
  for (const [name, value] of Object.entries(props || {})) {
    if (value === undefined || value === null || value === false) continue;
    if (name.startsWith("on")) element.addEventListener(name.slice(2), value);
    else if (name in element && name !== "list") element[name] = value;
    else element.setAttribute(name, value === true ? "" : value);
  }
  element.append(...children.flat().filter((child) => child !== null && child !== undefined && child !== false));
  return element;
}

const SVG = "http://www.w3.org/2000/svg";

/** An icon of the Lucide set. It is decoration: whatever it says is in the text next to it. */
export function icon(name, className = "") {
  const svg = document.createElementNS(SVG, "svg");
  svg.setAttribute("class", `icon ${className}`.trim());
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  for (const [tag, attributes] of ICONS[name] || []) {
    const shape = document.createElementNS(SVG, tag);
    for (const [key, value] of Object.entries(attributes)) shape.setAttribute(key, value);
    svg.append(shape);
  }
  return svg;
}

/** Fill in the icons that index.html asks for. */
export function placeIcons(root = document) {
  for (const place of root.querySelectorAll("[data-icon]")) place.replaceWith(icon(place.dataset.icon, place.className));
}

/** A button with an icon and a text, or with an icon alone and a name for it. */
export function button(name, text, props = {}) {
  const { bare, ...rest } = props;
  return h("button", { type: "button", ...rest, ...(bare ? { "aria-label": text, title: text, className: `bare ${rest.className || ""}` } : {}) },
    name ? icon(name) : null, bare ? null : h("span", {}, text));
}

export const $ = (id) => document.getElementById(id);

export const who = { id: "", first: true }; // whose part of Flow this page shows, see people.js

export async function api(method, path, body) {
  const options = { method, headers: who.id ? { "Flow-Person": who.id } : {} };
  if (body instanceof Blob) options.body = body;
  else if (body !== undefined) {
    options.body = JSON.stringify(body);
    options.headers["Content-Type"] = "application/json";
  }
  const response = await fetch(`/api/${path}`, options);
  if (response.status === 401) location.reload();
  if (response.ok && response.headers.get("Content-Type") === "application/octet-stream") return response.blob();
  const text = await response.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = { error: text }; }
  if (data?.moved) location.assign("/"); // another tab has taken this device to another place
  if (!response.ok) throw new Error(said(data?.error) || t`The request failed (${response.status}).`);
  return data;
}

export function toast(message, name = message instanceof Error ? "circle-exclamation-point" : "circle-check") {
  const node = h("div", { className: "toast" }, icon(name), h("span", {}, String(message.message || message)));
  $("toasts").append(node);
  setTimeout(() => node.remove(), 6000);
}

/** Run an async action and show its error, if any. */
export const attempt = (action) => async (...args) => {
  try { return await action(...args); } catch (error) { toast(error); }
};

/** Let a textarea grow with its content. */
export function autosize(area) {
  const fit = () => { area.style.height = "auto"; area.style.height = `${area.scrollHeight + 2}px`; };
  area.addEventListener("input", fit);
  return fit;
}

/** 3400000000 as "3.4 GB". */
export function bytes(value) {
  const step = Math.min(3, Math.floor(Math.log10(Math.max(1, value)) / 3));
  return `${(value / 1000 ** step).toFixed(step > 1 && value < 10 * 1000 ** step ? 1 : 0)} ${[t("bytes"), "kB", "MB", "GB"][step]}`;
}

/** What models cost, in dollars. */
export const dollars = (amount) => (amount >= 0.01 || !amount
  ? new Intl.NumberFormat(locale, { style: "currency", currency: "USD" }).format(amount) : `$${amount.toPrecision(2)}`);
export const short = (number) => new Intl.NumberFormat(locale, { notation: "compact", maximumFractionDigits: 1 }).format(number);

export function seconds(value) {
  if (value < 10) return `${value.toFixed(1)} s`;
  return value < 100 ? `${Math.round(value)} s` : t`${Math.floor(value / 60)} min ${Math.round(value % 60)} s`;
}

/** Rebuild an element's content only if what it depends on has changed. */
export function keep(node, key, make) {
  key = JSON.stringify(key);
  if (node.key === key) return;
  node.key = key;
  node.replaceChildren(...[make()].flat().filter(Boolean));
}

/** Read what was saved in this browser. */
export const recall = (name, fallback) => { try { return JSON.parse(localStorage.getItem(name)) ?? fallback; } catch { return fallback; } };
export const remember = (name, value) => { try { localStorage.setItem(name, JSON.stringify(value)); } catch { /* private mode */ } };

export const copy = attempt(async (text) => {
  await navigator.clipboard.writeText(text);
  toast(t("Copied"));
});

/** Let files be dropped on an element. */
export function dropZone(area, take) {
  for (const type of ["dragenter", "dragover"]) area.addEventListener(type, (event) => { event.preventDefault(); area.classList.add("drop"); });
  for (const type of ["dragleave", "drop"]) area.addEventListener(type, (event) => { event.preventDefault(); area.classList.remove("drop"); });
  area.addEventListener("drop", (event) => take(event.dataTransfer.files));
}
