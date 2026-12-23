// A finished task as a film: what the browser showed at each step, and what the agent did there.
import { blank, dialog, select } from "./controls.js";
import { api, attempt, button, h, icon, recall, remember, seconds } from "./dom.js";
import { markdown } from "./markdown.js";
import { describe } from "./tasks.js";

const SPEEDS = [[0.5, "Slower"], [1, "Normal"], [2, "Faster"], [4, "Fast"]];
const SHOWN_MS = 1800, LONGEST_MS = 6000;
const SIGNS = { user: "user-round", you: "circle-question-mark", sign_in: "key-round", source: "text-quote", trouble: "circle-exclamation-point", answer: "circle-check", report: "users" };
const clock = (value) => (value < 60 ? `${Math.round(value)} s` : `${Math.floor(value / 60)}:${String(Math.round(value % 60)).padStart(2, "0")} min`);

export const playFilm = attempt(async (id, title) => {
  const scenes = await api("GET", `sessions/${id}/film`);
  dialog(title || "What happened", (close, box) => {
    if (!scenes.length) return blank("film", "Nothing to see yet", "The film begins with the first step of the task.");
    let at = 0, timer = 0, playing = false;
    const image = h("img", { alt: "" }), words = h("div", { className: "film-words" }), none = h("p", { className: "hint" }, "No page was open yet.");
    const stage = h("div", { className: "film-stage" }, image, none);
    const line = h("div", { className: "film-line" });
    const slider = h("input", { type: "range", min: 0, max: scenes.length - 1, value: 0, step: 1, "aria-label": "Step", oninput: () => { pause(); show(Number(slider.value)); } });
    const play = button("play", "Play", { bare: true, autofocus: true, onclick: () => (playing ? pause() : start()) });
    const speed = select(SPEEDS, recall("flow-film", 1), (value) => remember("flow-film", Number(value)));
    speed.setAttribute("aria-label", "Speed");
    const count = h("span", { className: "hint" });

    /** The last picture up to a scene: many steps leave the page as it is. */
    const pictureAt = (index) => { for (let n = index; n >= 0; n--) if (scenes[n].image) return scenes[n].image; return ""; };
    const show = (index) => {
      at = index;
      const scene = scenes[at], picture = pictureAt(at), step = scene.kind === "step";
      if (picture) { if (!image.src.endsWith(picture)) image.src = `/api/${picture}`; }
      image.hidden = !picture;
      none.hidden = Boolean(picture);
      stage.classList.toggle("past", !scene.image);
      const text = step ? String(describe(scene.code)) : scene.text;
      const long = ["answer", "report", "you"].includes(scene.kind);
      line.replaceChildren(
        ...[scene.part ? h("span", { className: "number", title: scene.title }, scene.part) : null,
          step ? null : icon(SIGNS[scene.kind] || "circle-check"),
          long ? h("div", { className: "film-text" }, markdown(text)) : h("p", { className: `film-text${step && describe(scene.code).isCode ? " code" : ""}` }, scene.kind === "user" ? `You: ${text}` : text)].filter(Boolean));
      line.dataset.kind = scene.kind;
      slider.value = at;
      slider.setAttribute("aria-valuetext", `${at + 1} of ${scenes.length}: ${text}`);
      count.textContent = `${at + 1} of ${scenes.length}, after ${clock(scene.at)}`;
      words.replaceChildren(...(step ? [h("details", {}, h("summary", {}, "Code of this step"), h("pre", { className: "printed" }, scene.code))] : []));
      const next = scenes.slice(at + 1).find((one) => one.image);
      if (next) new Image().src = `/api/${next.image}`; // so that it is there when its turn comes
    };
    const set = (on) => { playing = on; const name = on ? "Pause" : "Play"; play.replaceChildren(icon(on ? "pause" : "play")); play.title = name; play.setAttribute("aria-label", name); };
    const pause = () => { clearTimeout(timer); set(false); };
    const tick = () => {
      const { text, kind } = scenes[at];
      const time = kind === "step" ? SHOWN_MS : Math.min(LONGEST_MS, SHOWN_MS + text.length * 25);
      timer = setTimeout(() => { if (at >= scenes.length - 1) return pause(); show(at + 1); tick(); }, time / Number(speed.value));
    };
    const start = () => { if (at >= scenes.length - 1) show(0); set(true); tick(); };
    const jump = (by) => { pause(); show(Math.max(0, Math.min(scenes.length - 1, at + by))); };

    box.addEventListener("close", pause);
    box.addEventListener("keydown", (event) => { if (event.key === " " && !event.target.closest("button, select, summary")) { event.preventDefault(); play.click(); } });
    show(0);
    if (!matchMedia("(prefers-reduced-motion: reduce)").matches) start();
    return [stage, line, h("div", { className: "film-bar" }, button("step-back", "One step back", { bare: true, onclick: () => jump(-1) }), play, button("step-forward", "One step on", { bare: true, onclick: () => jump(1) }), slider, count, speed), words,
      h("p", { className: "hint" }, `The task took ${seconds(scenes.at(-1).at)}. Waiting is left out here.`)];
  }, { className: "large film" });
});
