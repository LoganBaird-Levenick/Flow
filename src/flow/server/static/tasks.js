// What is known about all tasks: words for their state, small pictures, and lists of them.
import { sure } from "./controls.js";
import { api, attempt, button, h } from "./dom.js";

const STATES = {
  queued: ["wait", "Waiting for a browser"], running: ["live", "Working"],
  waiting: ["you", "Needs you"], paused: ["you", "You have the controls"],
};
const OUTCOMES = { done: ["done", "Done"], failed: ["bad", "Did not finish"], stopped: ["off", "Stopped"] };

/** [kind, words] for the state of a task or a helper. */
export function stateOf(session) {
  if (session.pending) return STATES.waiting;
  return STATES[session.status] || OUTCOMES[session.outcome] || ["off", "Not started"];
}

export const stateChip = (session) => {
  const [kind, words] = stateOf(session);
  return h("span", { className: `state ${kind}` }, words);
};

export function elapsed(session) {
  if (!session.started) return "";
  const total = Math.max(0, Math.round((session.finished || Date.now() / 1000) - session.started));
  const minutes = Math.floor(total / 60);
  return minutes >= 60 ? `${Math.floor(minutes / 60)} h ${minutes % 60} min` : `${minutes}:${String(total % 60).padStart(2, "0")}`;
}

/** A clock that app.js keeps going. */
export function clock(session) {
  const node = h("time", { className: "clock" }, elapsed(session));
  if (!session.finished) node.session = session;
  return node;
}

export function ago(time) {
  const minutes = Math.round((Date.now() / 1000 - time) / 60);
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} min ago`;
  if (minutes < 24 * 60) return `${Math.round(minutes / 60)} h ago`;
  return new Date(time * 1000).toLocaleDateString([], { day: "numeric", month: "short", year: minutes > 300 * 1440 ? "numeric" : undefined });
}

export function photo(session, stamp) {
  const image = h("img", { alt: "", src: `/api/sessions/${session}/photo?${Math.round(stamp)}` });
  image.addEventListener("error", () => image.classList.add("none"));
  image.addEventListener("load", () => image.classList.remove("none"));
  return image;
}

/** Up to four pictures of a task's browsers in one frame. An older one is kept if it still fits. */
function mosaic(task, old) {
  const busy = task.status !== "idle", key = task.photos.join() + (busy ? "" : task.finished);
  if (old?.dataset.key === key) return old;
  const pictures = task.photos.map((id) => photo(id, busy ? Date.now() : task.finished));
  const node = h("span", { className: `mosaic n${pictures.length}`, "aria-hidden": "true" }, pictures);
  node.dataset.key = key;
  if (busy) node.dataset.live = "";
  return node;
}

/** Take new pictures where something is going on. */
export function refreshPhotos(container) {
  for (const image of container.querySelectorAll("[data-live] img")) image.src = image.src.replace(/\?.*/, `?${Date.now()}`);
}

/** What a piece of code does, in words where that is possible. Otherwise its first telling line. */
export function describe(code) {
  const lines = (code || "").split("\n").map((line) => line.trim()).filter(Boolean);
  const line = lines.find((l) => !/^(import|from) /.test(l)) || lines[0] || "";
  if (line.startsWith("report(")) return "Reports the result";
  if (line.startsWith("#")) return line.replace(/^#+\s*/, "");
  const call = /^(?:\w+\s*=\s*)?(?:print\()?(?:page\.)?(\w+)\(\s*(?:f?(["'])(.*?)\2)?/.exec(line);
  const text = call?.[3] || "";
  const quoted = /\(\s*["'[]*[\w.]+["'\]]*\s*,\s*f?(["'])(.*?)\1/.exec(line)?.[2];
  switch (call?.[1]) {
    case "goto": {
      const search = /[?&]q=([^&]+)/.exec(text)?.[1];
      if (search) return `Searches for “${decode(search)}”`;
      return text ? `Opens ${text.replace(/^https?:\/\/(www\.)?/, "").replace(/\/$/, "").slice(0, 70)}` : "Opens a page";
    }
    case "click": case "click_at": return "Clicks";
    case "fill": return quoted ? `Types “${quoted}”` : "Fills in a field";
    case "type_text": return text ? `Types “${text}”` : "Types";
    case "press": return `Presses ${text || "a key"}`;
    case "select": return quoted ? `Selects “${quoted}”` : "Selects an option";
    case "upload": return quoted ? `Uploads ${quoted}` : "Uploads a file";
    case "scroll": return "Scrolls";
    case "back": return "Goes back";
    case "wait": return "Waits";
    case "read": return text ? `Looks for “${text}” on the page` : "Reads the page";
    case "links": return "Collects the links";
    case "observe": return "Looks at the page";
    case "screenshot": return "Takes a screenshot";
  }
  return Object.assign(new String(line), { isCode: true });
}

function decode(text) {
  try { return decodeURIComponent(text.replaceAll("+", " ")); } catch { return text; }
}

const ORIGINS = { routine: "Routine", mcp: "From another program" };
const count = (task) => (task.browsers > 1 ? `${task.browsers} browsers` : "1 browser");

/** Show items in a container and keep the nodes of those that did not change. */
export function reconcile(container, items, key, make) {
  const known = container.nodes ??= new Map();
  const wanted = items.map((item) => {
    const id = key(item), version = JSON.stringify(item);
    const old = known.get(id);
    if (old?.version === version) return old.node;
    const node = make(item, old?.node);
    known.set(id, { version, node });
    return node;
  });
  for (const [id, { node }] of known) if (!wanted.includes(node)) known.delete(id);
  if (wanted.length !== container.children.length || wanted.some((node, i) => container.children[i] !== node)) container.replaceChildren(...wanted);
}

export function card(task, old) {
  const said = task.status === "idle" ? task.answer || task.trouble : task.pending?.question;
  const doing = task.rows ? `${task.rows_done} of ${task.rows} rows done` : task.parts_done < task.parts ? `${task.parts_done} of ${task.parts} parts done` : String(describe(task.step));
  const line = plain(said) || (task.status === "idle" ? "" : doing);
  return h("a", { className: "task-card", href: `#/task/${task.id}` },
    mosaic(task, old?.querySelector(".mosaic")),
    h("span", { className: "task-card-text" },
      h("strong", {}, task.title),
      line ? h("span", { className: task.status === "idle" ? "line" : "line now" }, line) : null,
      h("span", { className: "facts" }, stateChip(task), h("span", {}, count(task)), ORIGINS[task.origin] ? h("span", {}, ORIGINS[task.origin]) : null, task.status === "idle" ? h("span", {}, ago(task.updated)) : clock(task))));
}

/** Markdown without its signs, for one-line summaries. */
export const plain = (text) => String(text || "").replace(/\[([^\]]*)(?:\]\([^)]*\)?|$)/g, "$1").replace(/\*+|`+/g, "").replace(/^[#>\-|: ]+|\|/gm, " ").replace(/\s+/g, " ").trim();

export function row(task, removed, old) {
  const remove = attempt(async (event) => {
    event.preventDefault();
    if (!await sure("Delete this task?", task.status === "idle" ? `“${task.title}” and its answer will be gone. Files that it saved stay.` : `“${task.title}” is still running. It will be stopped and deleted.`, "Delete")) return;
    await api("DELETE", `sessions/${task.id}`);
    removed();
  });
  return h("div", { className: "task-row" }, card(task, old),
    button("trash", `Delete ${task.title}`, { bare: true, onclick: remove }));
}
