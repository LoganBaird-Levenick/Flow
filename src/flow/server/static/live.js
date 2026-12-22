// The live view of the sandbox's screen, over VNC.
import { $, attempt, h, toast } from "./dom.js";

let RFB = null;
let rfb = null;
let locked = false;
let retry = 1000;

function note(text) {
  $("screen-note").textContent = text || "";
  $("screen-note").hidden = !text;
}

export async function startLiveView(available) {
  if (!available) {
    note("The live view needs noVNC, which is part of the Docker image. See docs/development.md.");
    return;
  }
  ({ default: RFB } = await import("/static/vendor/novnc/core/rfb.js"));
  connect();
}

function connect() {
  note("Connecting to the browser…");
  const screen = $("screen");
  screen.replaceChildren();
  const url = `${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/api/vnc`;
  rfb = new RFB(screen, url, { wsProtocols: ["binary"] });
  rfb.scaleViewport = true;
  rfb.viewOnly = locked;
  rfb.background = "transparent";
  rfb.qualityLevel = 8;
  rfb.compressionLevel = 2;
  rfb.addEventListener("connect", () => { note(""); retry = 1000; });
  rfb.addEventListener("disconnect", () => {
    note("The browser is not available right now. Trying again…");
    setTimeout(connect, retry);
    retry = Math.min(retry * 1.6, 10000);
  });
  rfb.addEventListener("clipboard", (event) => {
    if (!locked) navigator.clipboard?.writeText(event.detail.text).catch(() => {});
  });
}

/** While the agent works, the view is for watching only. */
export function setLocked(value) {
  locked = value;
  $("screen").classList.toggle("locked", value);
  if (rfb) rfb.viewOnly = value;
}

export const paste = attempt(async () => {
  const text = await navigator.clipboard.readText();
  if (!rfb || !text) return;
  rfb.clipboardPasteFrom(text);
  rfb.focus();
  const CONTROL = 0xffe3, V = 0x76;
  await new Promise((done) => setTimeout(done, 80));
  rfb.sendKey(CONTROL, "ControlLeft", true);
  rfb.sendKey(V, "KeyV");
  rfb.sendKey(CONTROL, "ControlLeft", false);
});

export function pasteButton() {
  return h("button", {
    className: "quiet",
    title: "Paste your clipboard into the browser",
    onclick: () => (navigator.clipboard?.readText ? paste() : toast("This browser does not allow reading the clipboard here.")),
  }, "Paste clipboard");
}
