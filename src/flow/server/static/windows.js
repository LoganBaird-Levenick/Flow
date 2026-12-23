// Live pictures of browsers, over VNC.
import { attempt, button, h, toast } from "./dom.js";
import { t } from "./words.js";

let available = true;
let library = null;

export function liveViewIs(value) { available = value; }

export class LiveView {
  constructor(browser) {
    this.browser = browser;
    this.isLocked = true;
    this.retry = 700;
    this.level = 7;
    this.screen = h("div", { className: "screen" });
    this.note = h("p", { className: "screen-note" }, t("Connecting…"));
    this.root = h("div", { className: "live-view" }, this.screen, this.note);
    this.connect();
  }

  say(text) {
    this.note.textContent = text;
    this.note.hidden = !text;
  }

  async connect() {
    if (!available) return this.say(t("The live view needs noVNC, which is part of the Docker image. See docs/development.md."));
    library ??= import("/static/vendor/novnc/core/rfb.js");
    const { default: RFB } = await library;
    if (this.closed) return;
    this.screen.replaceChildren();
    const url = `${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/api/browsers/${this.browser}/vnc`;
    const rfb = this.rfb = new RFB(this.screen, url, { wsProtocols: ["binary"] });
    rfb.scaleViewport = true;
    rfb.viewOnly = this.isLocked;
    rfb.background = "transparent";
    rfb.qualityLevel = this.level;
    rfb.compressionLevel = 2;
    rfb.addEventListener("connect", () => { this.say(""); this.retry = 700; });
    rfb.addEventListener("disconnect", () => {
      if (this.closed) return;
      this.say(t("This browser is not available right now. Trying again…"));
      this.timer = setTimeout(() => this.connect(), this.retry);
      this.retry = Math.min(this.retry * 1.7, 10000);
    });
    rfb.addEventListener("clipboard", (event) => {
      if (!this.isLocked) navigator.clipboard?.writeText(event.detail.text).catch(() => {});
    });
  }

  /** While an agent works, its browser is for watching only. */
  set locked(value) {
    this.isLocked = value;
    this.root.classList.toggle("unlocked", !value);
    if (this.rfb) this.rfb.viewOnly = value;
  }

  /** From 0 to 9. Small pictures do not need much. */
  set quality(value) {
    this.level = value;
    if (this.rfb && this.rfb.qualityLevel !== value) this.rfb.qualityLevel = value;
  }

  close() {
    this.closed = true;
    clearTimeout(this.timer);
    this.rfb?.disconnect();
    this.root.remove();
  }

  paste = attempt(async () => {
    if (!navigator.clipboard?.readText) return toast(new Error(t("This browser does not allow reading the clipboard here.")));
    const text = await navigator.clipboard.readText();
    if (!this.rfb || !text) return;
    this.rfb.clipboardPasteFrom(text);
    this.rfb.focus();
    const CONTROL = 0xffe3, V = 0x76;
    await new Promise((done) => setTimeout(done, 80));
    this.rfb.sendKey(CONTROL, "ControlLeft", true);
    this.rfb.sendKey(V, "KeyV");
    this.rfb.sendKey(CONTROL, "ControlLeft", false);
  });

  pasteButton() {
    return button("clipboard-paste", t("Paste your clipboard into this browser"), { bare: true, onclick: () => this.paste() });
  }
}

/** The number of columns that makes boxes of a given shape as large as possible. */
export function columns(count, width, height, shape, extra, gap) {
  let best = 1, size = 0;
  for (let n = 1; n <= count; n++) {
    const rows = Math.ceil(count / n);
    const fit = Math.min((width - gap * (n - 1)) / n, ((height - gap * (rows - 1)) / rows - extra) * shape);
    if (fit > size + 1) { best = n; size = fit; }
  }
  return { best, size };
}
