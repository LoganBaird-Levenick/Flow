// What opens with a click on the icon: hand the page that is open to Flow, with a task.
import { post } from "./flow.js";
import { t, translatePage } from "./words.js";

translatePage();

const $ = (id) => document.getElementById(id);
const LONGEST = 200_000; // characters, which is more than almost every page has

const { flow } = await chrome.storage.local.get("flow");
// The click on the icon lets the extension look at this one tab, and at no other.
const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
let text = "";

function settings() {
  chrome.runtime.openOptionsPage();
  window.close();
}

function cannot(why, connect) {
  $("why").textContent = why;
  $("connect").hidden = !connect;
  $("cannot").hidden = false;
}

/** What the user has selected there, or else all that can be read. */
async function read() {
  const [{ result }] = await chrome.scripting.executeScript({
    target: { tabId: tab.id }, func: () => ({ picked: String(getSelection()).trim(), all: document.body?.innerText.trim() || "" }),
  });
  text = (result.picked || result.all).slice(0, LONGEST);
  $("with-text").hidden = !text;
  if (!result.picked) return;
  $("text").checked = true;
  $("text-label").textContent = t("Include the text that you selected");
  $("text-hint").textContent = `“${text.replace(/\s+/g, " ").slice(0, 80)}${text.length > 80 ? "…" : ""}”`;
}

$("more").addEventListener("click", settings);
$("connect").addEventListener("click", settings);
$("ideas").addEventListener("click", ({ target }) => {
  if (!target.matches("button")) return;
  $("task").value = target.textContent;
  $("task").focus();
});
$("task").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) { event.preventDefault(); $("hand").requestSubmit(); }
});

$("hand").addEventListener("submit", async (event) => {
  event.preventDefault();
  $("problem").hidden = true;
  $("go").disabled = true;
  try {
    const { page } = await post(flow, { page: { url: tab.url, title: tab.title, task: $("task").value.trim(), text: $("text").checked ? text : "" } });
    // Flow shows the task once more. It starts there, with the user's click and not with this key.
    await chrome.tabs.create({ url: `${flow.address}/#/from/${page}`, index: tab.index + 1 });
    window.close();
  } catch (error) {
    $("problem").textContent = error.message;
    $("problem").hidden = false;
    $("go").disabled = false;
  }
});

if (!flow) cannot(t("With this, you hand the page that you are on to Flow, for a task such as “Compare this with other shops”."), true);
else if (!/^https?:/.test(tab?.url || "")) cannot(t("This page belongs to your browser. Open a site, and hand it to Flow from there."));
else {
  $("title").textContent = tab.title;
  $("host").textContent = new URL(tab.url).host;
  $("hand").hidden = false;
  $("task").focus();
  await read().catch(() => {}); // some pages are closed to all extensions
}
