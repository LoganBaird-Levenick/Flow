// The only page of the extension: connect, choose, bring over.
import { originsOf, post } from "./flow.js";
import { keep, recall, stop } from "./fresh.js";
import { bookmarksOf, count, readCode, sitesOf } from "./sites.js";
import { lang, plural, t, translatePage } from "./words.js";

translatePage();

const $ = (id) => document.getElementById(id);
const EVERYWHERE = { origins: ["https://*/*", "http://*/*"] };

let flow = null; // {address, token}
let bookmarks = { bar: [], other: [] };
let settings = {};
let sites = [];
const chosen = new Set();

/** Send something to Flow. Has to follow a click, because of the permission. */
async function send(body, to = flow, sites = []) {
  // Giving back the permission for all sites takes these away as well. Chrome does not ask twice.
  const { protocol, hostname } = new URL(to.address);
  if (!await chrome.permissions.request({ origins: [`${protocol}//${hostname}/*`, ...sites.flatMap(originsOf)] })) throw new Error(t("Without this permission, the extension cannot reach Flow."));
  return post(to, body);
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
    if (!code) throw new Error(t("This is not a connection code. It begins with http and has a # in it."));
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
  for (const site of Object.keys((await recall()).kept)) await stop(site);
  await chrome.storage.local.remove("flow");
  await chrome.permissions.remove(EVERYWHERE);
  forget();
  flow = null;
  show();
  showKept();
});

// -- logins -------------------------------------------------------------------------------

$("show-sites").addEventListener("click", async () => {
  if (!await chrome.permissions.request(EVERYWHERE)) {
    $("why").textContent = t("Without the permission, the extension cannot see where you are signed in.");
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
    note.textContent = login ? t("Probably signed in") : "";
    label.append(box, site, note);
    const item = document.createElement("li");
    item.append(label);
    return item;
  }));
  if (!found.length) $("list").textContent = sites.length ? t("No site matches.") : t("This browser has no cookies.");
  tell();
}

const tell = () => { $("selected").textContent = chosen.size ? t`${chosen.size} selected` : t("None selected"); };
$("search").addEventListener("input", list);

/** Forget the cookies that were read for the list. */
function forget() {
  sites = [];
  chosen.clear();
  $("search").value = "";
  $("sites").hidden = true;
  $("show-sites").hidden = $("why").hidden = false;
}

/** The logins that the background looks after. */
async function showKept() {
  const { kept, trouble } = await recall();
  const names = Object.keys(kept).sort();
  $("kept").hidden = !names.length;
  $("kept-problem").hidden = !trouble;
  $("kept-problem").textContent = trouble;
  $("kept-list").replaceChildren(...names.map((site) => {
    const item = document.createElement("li"), when = document.createElement("small");
    when.textContent = t`Last sent ${new Date(kept[site].when).toLocaleString(lang, { dateStyle: "short", timeStyle: "short" })}`;
    const end = Object.assign(document.createElement("button"), { type: "button", className: "quiet", textContent: t("Stop"), ariaLabel: t`Stop for ${site}` });
    end.addEventListener("click", async () => { await stop(site); showKept(); });
    item.append(site, when, end);
    return item;
  }));
}

// -- bookmarks and settings ---------------------------------------------------------------

async function look() {
  bookmarks = bookmarksOf(await chrome.bookmarks.getTree());
  const number = count(bookmarks.bar) + count(bookmarks.other);
  $("bookmark-count").textContent = number ? plural(number, "1 bookmark, with its folder", "{0} bookmarks, with their folders") : t("There are none");
  if (!number) $("take-bookmarks").checked = !($("take-bookmarks").disabled = true);

  const languages = await chrome.i18n.getAcceptLanguages();
  const { defaultZoomFactor } = await chrome.tabs.getZoomSettings().catch(() => ({}));
  settings = {
    languages, timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
    theme: matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light",
    zoom: Math.round((defaultZoomFactor || 1) * 100),
  };
  const names = new Intl.DisplayNames([lang], { type: "language" });
  $("settings-text").textContent = [languages.slice(0, 4).map((code) => names.of(code)).join(", "), settings.timezone, t`${settings.zoom}% zoom`, settings.theme === "dark" ? t("dark theme") : t("light theme")].filter(Boolean).join(" · ");
}

// -- bringing over ------------------------------------------------------------------------

$("choose").addEventListener("submit", async (event) => {
  event.preventDefault();
  const body = {}, result = $("result");
  const picked = sites.filter(({ site }) => chosen.has(site));
  const cookies = picked.flatMap((site) => site.cookies);
  const staying = $("keep").checked ? picked.map(({ site }) => site) : [];
  if (cookies.length) body.cookies = cookies;
  if (staying.length) Object.assign(body, { kept: [...new Set([...Object.keys((await recall()).kept), ...staying])], renewed: staying });
  if ($("take-bookmarks").checked) body.bookmarks = bookmarks;
  if ($("take-settings").checked) body.settings = settings;
  result.className = "";
  if (!Object.keys(body).length) return void (result.textContent = t("Choose something first."));
  $("bring").disabled = true;
  result.textContent = t("Bringing it over…");
  try {
    const number = chosen.size, parts = [];
    // What stays is asked for after everything else is given back, while the click still counts.
    await chrome.permissions.remove(EVERYWHERE);
    const done = await send(body, flow, [...Object.keys((await recall()).kept), ...staying]);
    if (staying.length) await keep(picked);
    if (done.cookies) parts.push(plural(number, "signed in to 1 site", "signed in to {0} sites"));
    if (done.cookies?.refused) parts.push(plural(done.cookies.refused, "1 cookie was not accepted", "{0} cookies were not accepted"));
    if (done.bookmarks) parts.push(done.bookmarks.added ? plural(done.bookmarks.added, "1 new bookmark", "{0} new bookmarks") : t("no new bookmarks"));
    if (done.settings) parts.push(t("settings applied"));
    result.className = "good";
    result.textContent = t`Done: ${parts.join(", ")}.`;
    forget();
    showKept();
  } catch (error) {
    result.className = "problem";
    result.textContent = error.message;
  } finally { $("bring").disabled = false; }
});

flow = (await chrome.storage.local.get("flow")).flow || null;
$("connect-button").disabled = false; // not before: what comes late from there would undo a connection
show();
showKept();
await look();
