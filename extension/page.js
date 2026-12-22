// The only page of the extension: connect, choose, bring over.
import { bookmarksOf, count, readCode, sitesOf } from "./sites.js";

const $ = (id) => document.getElementById(id);
const EVERYWHERE = { origins: ["https://*/*", "http://*/*"] };

let flow = null; // {address, token}
let bookmarks = { bar: [], other: [] };
let settings = {};
let sites = [];
const chosen = new Set();

/** Send something to Flow. The key opens nothing there but this. Has to follow a click. */
async function send(body, to = flow) {
  // Giving back the permission for all sites takes this one away as well. Chrome does not ask twice.
  const { protocol, hostname } = new URL(to.address);
  if (!await chrome.permissions.request({ origins: [`${protocol}//${hostname}/*`] })) throw new Error("Without this permission, the extension cannot reach Flow.");
  let response;
  try {
    response = await fetch(`${to.address}/api/import`, {
      method: "POST", credentials: "omit", body: JSON.stringify(body),
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${to.token}` },
    });
  } catch {
    throw new Error(`Flow does not answer at ${to.address}. Is it running?`);
  }
  if (response.status === 401 || response.status === 403) throw new Error("Flow does not accept this code. Copy it again.");
  const answer = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(answer.error || `Flow answered with an error (${response.status}).`);
  return answer;
}

// -- connecting ---------------------------------------------------------------------------

function show() {
  $("connect").hidden = Boolean(flow);
  $("connected").hidden = $("choose").hidden = !flow;
  if (flow) $("address").textContent = flow.address.replace(/^https?:\/\//, "");
}

$("connect").addEventListener("submit", async (event) => {
  event.preventDefault();
  const problem = $("connect-problem");
  problem.hidden = true;
  $("connect-button").disabled = true;
  try {
    const code = readCode($("code").value);
    if (!code) throw new Error("This is not a connection code. It begins with http and has a # in it.");
    await send({}, code);
    flow = code;
    await chrome.storage.local.set({ flow });
    $("code").value = "";
    show();
  } catch (error) {
    problem.textContent = error.message;
    problem.hidden = false;
  } finally { $("connect-button").disabled = false; }
});

$("disconnect").addEventListener("click", async () => {
  await chrome.storage.local.remove("flow");
  await giveBack();
  flow = null;
  show();
});

// -- logins -------------------------------------------------------------------------------

$("show-sites").addEventListener("click", async () => {
  if (!await chrome.permissions.request(EVERYWHERE)) {
    $("why").textContent = "Without the permission, the extension cannot see where you are signed in.";
    return;
  }
  sites = sitesOf(await chrome.cookies.getAll({ partitionKey: {} }));
  chosen.clear();
  $("show-sites").hidden = $("why").hidden = true;
  $("sites").hidden = false;
  list();
});

function list() {
  const words = $("search").value.trim().toLowerCase();
  const found = sites.filter(({ site }) => site.includes(words));
  $("list").replaceChildren(...found.map(({ site, login }) => {
    const box = Object.assign(document.createElement("input"), { type: "checkbox", checked: chosen.has(site) });
    box.addEventListener("change", () => { if (box.checked) chosen.add(site); else chosen.delete(site); tell(); });
    const label = document.createElement("label"), note = document.createElement("small");
    note.textContent = login ? "Probably signed in" : "";
    label.append(box, site, note);
    const item = document.createElement("li");
    item.append(label);
    return item;
  }));
  if (!found.length) $("list").textContent = sites.length ? "No site matches." : "This browser has no cookies.";
  tell();
}

const tell = () => { $("selected").textContent = chosen.size ? `${chosen.size} selected` : "None selected"; };
$("search").addEventListener("input", list);

/** Forget the cookies, and give the permission for all sites back. */
async function giveBack() {
  sites = [];
  chosen.clear();
  $("search").value = "";
  $("sites").hidden = true;
  $("show-sites").hidden = $("why").hidden = false;
  await chrome.permissions.remove(EVERYWHERE);
}

// -- bookmarks and settings ---------------------------------------------------------------

async function look() {
  bookmarks = bookmarksOf(await chrome.bookmarks.getTree());
  const number = count(bookmarks.bar) + count(bookmarks.other);
  $("bookmark-count").textContent = number ? `${number} bookmark${number === 1 ? "" : "s"}, with their folders` : "There are none";
  if (!number) $("take-bookmarks").checked = !($("take-bookmarks").disabled = true);

  const languages = await chrome.i18n.getAcceptLanguages();
  const { defaultZoomFactor } = await chrome.tabs.getZoomSettings().catch(() => ({}));
  settings = {
    languages, timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
    theme: matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light",
    zoom: Math.round((defaultZoomFactor || 1) * 100),
  };
  const names = new Intl.DisplayNames([languages[0] || "en"], { type: "language" });
  $("settings-text").textContent = [languages.slice(0, 4).map((code) => names.of(code)).join(", "), settings.timezone, `${settings.zoom}% zoom`, `${settings.theme} theme`].filter(Boolean).join(" · ");
}

// -- bringing over ------------------------------------------------------------------------

$("choose").addEventListener("submit", async (event) => {
  event.preventDefault();
  const body = {}, result = $("result");
  const cookies = sites.filter(({ site }) => chosen.has(site)).flatMap((site) => site.cookies);
  if (cookies.length) body.cookies = cookies;
  if ($("take-bookmarks").checked) body.bookmarks = bookmarks;
  if ($("take-settings").checked) body.settings = settings;
  result.className = "";
  if (!Object.keys(body).length) return void (result.textContent = "Choose something first.");
  $("bring").disabled = true;
  result.textContent = "Bringing it over…";
  try {
    const number = chosen.size, done = await send(body), parts = [];
    if (done.cookies) parts.push(`Signed in to ${number} site${number === 1 ? "" : "s"}${done.cookies.refused ? ` (${done.cookies.refused} cookies were not accepted)` : ""}`);
    if (done.bookmarks) parts.push(done.bookmarks.added ? `${done.bookmarks.added} new bookmark${done.bookmarks.added === 1 ? "" : "s"}` : "no new bookmarks");
    if (done.settings) parts.push("settings applied");
    result.className = "good";
    result.textContent = `Done. ${parts.join(", ")}.`;
    await giveBack();
  } catch (error) {
    result.className = "problem";
    result.textContent = error.message;
  } finally { $("bring").disabled = false; }
});

flow = (await chrome.storage.local.get("flow")).flow || null;
show();
await look();
