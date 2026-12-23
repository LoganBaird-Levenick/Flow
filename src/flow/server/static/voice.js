// Speak instead of typing: a microphone next to a text box, and the settings for it.
import { blank, dialog, field, select } from "./controls.js";
import { api, attempt, button, bytes, h, icon, toast, who } from "./dom.js";
import { locale, said, t } from "./words.js";

const RATE = 16000; // what the server listens to
const LONGEST_S = 300;
const spoken = (code) => { try { return new Intl.DisplayNames([locale], { type: "language" }).of(code); } catch { return code; } };
const LANGUAGES = ["ar", "bg", "ca", "zh", "hr", "cs", "da", "nl", "en", "et", "fi", "fr", "de", "el", "he", "hi", "hu", "id", "it", "ja", "ko", "lv", "lt", "no", "fa", "pl", "pt", "ro", "ru", "sr", "sk", "sl", "es", "sv", "th", "tr", "uk", "ur", "vi"];

// -- recording ----------------------------------------------------------------------------

/** Start listening to the microphone. Returns { level(), stop(), cancel() }; stop() gives the sound. */
async function record() {
  if (!navigator.mediaDevices) throw new Error(t("The browser gives the microphone only to pages at an https address, or on the computer itself."));
  let stream;
  try { stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, noiseSuppression: true, echoCancellation: true } }); } catch (error) {
    throw new Error(error.name === "NotFoundError" ? t("This device has no microphone.") : t("Your browser does not let this page use the microphone. You can change that next to the address."));
  }
  const context = new AudioContext(), analyser = context.createAnalyser();
  context.createMediaStreamSource(stream).connect(analyser);
  const loudness = new Uint8Array(analyser.fftSize), recorder = new MediaRecorder(stream), pieces = [];
  recorder.ondataavailable = (event) => pieces.push(event.data);
  recorder.start(1000);
  const end = () => new Promise((done) => {
    recorder.onstop = () => { for (const track of stream.getTracks()) track.stop(); context.close(); done(); };
    recorder.stop();
  });
  return {
    level() { analyser.getByteTimeDomainData(loudness); return Math.min(1, Math.max(...loudness.map((value) => Math.abs(value - 128))) / 80); },
    async stop() { await end(); return toWav(new Blob(pieces, { type: recorder.mimeType })); },
    cancel: end,
  };
}

/** Whatever the browser records, as plain samples that the server can read. */
async function toWav(recording) {
  const context = new OfflineAudioContext(1, 1, RATE); // it brings the sound to its own rate
  const sound = await context.decodeAudioData(await recording.arrayBuffer());
  const samples = sound.getChannelData(0), view = new DataView(new ArrayBuffer(44 + samples.length * 2));
  const word = (at, text) => [...text].forEach((letter, index) => view.setUint8(at + index, letter.charCodeAt(0)));
  word(0, "RIFF"); view.setUint32(4, 36 + samples.length * 2, true); word(8, "WAVEfmt ");
  view.setUint32(16, 16, true); view.setUint16(20, 1, true); view.setUint16(22, 1, true);
  view.setUint32(24, RATE, true); view.setUint32(28, RATE * 2, true); view.setUint16(32, 2, true); view.setUint16(34, 16, true);
  word(36, "data"); view.setUint32(40, samples.length * 2, true);
  samples.forEach((value, index) => view.setInt16(44 + index * 2, Math.max(-1, Math.min(1, value)) * 32767, true));
  return new Blob([view], { type: "audio/wav" });
}

// -- the button ---------------------------------------------------------------------------

/** A microphone for a text box. What is said is put where the cursor is, to be read before it is sent. */
export function microphone(area) {
  const level = h("i"), clock = h("span", { role: "timer" }), pill = h("span", { className: "hearing", hidden: true });
  const start = button("mic", t("Speak"), { bare: true });
  let live = null, timer = 0, busy = false;

  const show = (state) => {
    start.replaceChildren(icon(state === "on" ? "square" : state === "busy" ? "loader-circle" : "mic", state === "busy" ? "spin" : ""));
    const label = state === "on" ? t("Stop and write it down") : t("Speak");
    start.setAttribute("aria-label", label);
    start.title = label;
    start.disabled = state === "busy";
    start.classList.toggle("on", state === "on");
    pill.hidden = !state;
    if (state === "on") pill.replaceChildren(level, clock, button("x", t("Do not use it"), { bare: true, onclick: () => finish(false) }));
    if (state === "busy") pill.replaceChildren(t("Writing it down…"));
  };

  const finish = attempt(async (use) => {
    if (!live) return;
    const recording = live;
    live = null;
    clearInterval(timer);
    if (!use) { show(""); return void recording.cancel(); }
    show("busy");
    try {
      const { text } = await api("POST", "voice/text", await recording.stop());
      if (text) insert(text); else toast(t("No words were heard. Is it the right microphone?"), "circle-exclamation-point");
    } finally { show(""); area.focus(); }
  });

  const insert = (text) => {
    const { selectionStart: from, selectionEnd: to, value } = area;
    const before = value.slice(0, from), gap = before && !/\s$/.test(before) ? " " : "";
    area.setRangeText(gap + text, from, to, "end");
    area.dispatchEvent(new Event("input", { bubbles: true }));
  };

  start.addEventListener("click", attempt(async () => {
    if (live) return finish(true);
    if (busy) return;
    busy = true;
    try {
      const now = await api("GET", "voice");
      if (!now.ready) return void setUp(now);
      live = await record();
    } finally { busy = false; }
    const began = Date.now();
    clock.textContent = "0:00";
    timer = setInterval(() => {
      const passed = Math.floor((Date.now() - began) / 1000);
      clock.textContent = `${Math.floor(passed / 60)}:${String(passed % 60).padStart(2, "0")}`;
      level.style.setProperty("--level", live ? live.level() : 0);
      if (passed >= LONGEST_S) finish(true);
    }, 100);
    show("on");
  }));
  area.addEventListener("keydown", (event) => { if (event.key === "Escape" && live) { event.stopPropagation(); finish(false); } });
  return [start, pill];
}

// -- setting it up ------------------------------------------------------------------------

function languagePicker(value, onchange) {
  const names = LANGUAGES.map((code) => [code, spoken(code)]).sort((a, b) => a[1].localeCompare(b[1]));
  return select([["", t("Find out each time")], ...names], value, onchange);
}

/** Call `draw` with the state for as long as something is being fetched. */
async function follow(box, draw) {
  for (;;) {
    const now = await api("GET", "voice");
    if (!box.isConnected) return;
    draw(now);
    if (!now.download.running) return;
    await new Promise((done) => setTimeout(done, 800));
  }
}

function progress({ download }) {
  const bar = h("i");
  bar.style.width = `${(download.done / download.total) * 100}%`;
  return h("div", { className: "meter-bar", role: "progressbar", "aria-label": t("Downloading speech recognition"), "aria-valuenow": download.done, "aria-valuemax": download.total }, bar);
}

function setUp(now) {
  if (now.problem) throw new Error(now.problem);
  if (!who.first) throw new Error(t("Flow cannot listen yet. The person who has set it up can switch that on, under Settings → Models."));
  const model = now.models.find(({ id }) => id === now.suggested);
  const own = navigator.language.split("-")[0];
  const language = languagePicker(now.language || (LANGUAGES.includes(own) ? own : ""));
  dialog(t("Speak instead of typing"), (close, box) => {
    const body = h("div", { className: "setup" });
    const draw = (state) => {
      if (state.ready) { close(); toast(t("Flow can listen now. Press the microphone and speak."), "mic"); return; }
      const { running, trouble, done } = state.download;
      body.replaceChildren(...[
        h("p", {}, t`What you say is understood on this computer and never leaves it. For that, Flow fetches a model once, of ${bytes(model.size)}. While you speak it takes about ${bytes(model.memory)} of memory.`),
        running ? null : field(t("You speak"), language, t("Flow is several times as quick if it knows. Other languages then come out wrong.")),
        trouble ? h("p", { className: "problem" }, said(trouble)) : null,
        running ? h("div", {}, progress(state), h("p", { className: "hint" }, t`${bytes(done)} of ${bytes(model.size)}. You can close this; it goes on.`)) : null,
        h("footer", {}, h("button", { type: "button", className: "outline", onclick: close }, running ? t("Close") : t("Not now")),
          running ? null : h("button", { type: "button", className: "primary", autofocus: true, onclick: attempt(async () => {
            await api("PUT", "voice", { language: language.value });
            await api("POST", "voice/download", { model: model.id });
            await follow(box, draw);
          }) }, t("Download"))),
      ].filter(Boolean));
    };
    draw(now);
    if (now.download.running) follow(box, draw).catch(toast);
    return body;
  }, { className: "narrow" });
}

/** The part of the settings that is about it. */
export function voiceSettings() {
  const box = h("section", { className: "block", id: "voice" });
  const again = () => follow(box, draw).catch((error) => box.replaceChildren(h("p", { className: "problem" }, error.message)));
  const act = (method, path, body) => attempt(async () => { await api(method, path, body); await again(); });
  const draw = (now) => {
    const { download } = now;
    const row = (model) => {
      const coming = download.running && download.model === model.id, used = now.model === model.id;
      return h("div", { className: "item wraps" }, icon("mic"),
        h("span", {}, h("strong", {}, model.name), h("small", {}, coming ? t`${bytes(download.done)} of ${bytes(download.total)}` : t`${said(model.about)}. ${bytes(model.size)}, about ${bytes(model.memory)} of memory`), coming ? progress(now) : null),
        used ? h("span", { className: "state done" }, t("In use")) : model.here ? h("button", { type: "button", className: "outline", onclick: act("PUT", "voice", { model: model.id }) }, t("Use")) : null,
        coming ? h("button", { type: "button", className: "danger outline", onclick: act("DELETE", "voice/download") }, t("Stop"))
          : model.here ? button("trash", t`Remove ${model.name}`, { bare: true, onclick: act("DELETE", `voice/models/${model.id}`) })
            : h("button", { type: "button", className: "outline", disabled: download.running, onclick: act("POST", "voice/download", { model: model.id }) }, t("Download")));
    };
    const language = languagePicker(now.language, attempt((value) => api("PUT", "voice", { language: value })));
    box.replaceChildren(...[h("h2", {}, t("Speak instead of typing")),
      h("p", {}, t("With the microphone next to the text box, or a voice message to your bot in Telegram. What you say is understood on this computer.")),
      download.trouble ? h("p", { className: "problem" }, said(download.trouble)) : null,
      now.problem ? h("div", { className: "panel" }, blank("mic", t("Not on this computer"), said(now.problem))) : h("div", { className: "panel" }, now.models.map(row)),
      now.ready ? h("div", { className: "panel pad" }, field(t("You speak"), language, t("Flow is several times as quick if it knows. Other languages then come out wrong."))) : null,
    ].filter(Boolean));
  };
  again();
  return box;
}
