// Logins that stay fresh: when you sign in again here, Flow gets the new session as well.
import { originsOf, post } from "./flow.js";
import { sitesOf } from "./sites.js";

const EVERY_MIN = 30, SOON_MIN = 1;

/** What storage knows: {flow, kept: {site: {when, mark}}, trouble}. */
export const recall = () => chrome.storage.local.get({ flow: null, kept: {}, trouble: "" });

/** Changes when the session does, and says nothing about it. */
async function markOf(cookies) {
  const text = cookies.filter((cookie) => cookie.httpOnly).map((cookie) => [cookie.domain, cookie.path, cookie.name, cookie.value].join("\n")).sort().join("\n");
  const bytes = new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text)));
  return btoa(String.fromCharCode(...bytes));
}

export async function keep(sites) {
  const { kept } = await recall();
  for (const { site, cookies } of sites) kept[site] = { when: Date.now(), mark: await markOf(cookies) };
  await chrome.storage.local.set({ kept, trouble: "" });
  await plan();
}

export async function stop(site) {
  const { flow, kept } = await recall();
  delete kept[site];
  await chrome.storage.local.set({ kept });
  await chrome.permissions.remove({ origins: originsOf(site) });
  await plan();
  if (flow) await post(flow, { kept: Object.keys(kept) }).catch(() => {}); // it only shows them
}

/** Look regularly as long as there is something to look for. */
export async function plan() {
  const { kept } = await recall();
  if (!Object.keys(kept).length) return chrome.alarms.clearAll();
  if (!await chrome.alarms.get("fresh")) await chrome.alarms.create("fresh", { periodInMinutes: EVERY_MIN });
}

/** A login has changed. Sites set several cookies in a row, so wait until that is over. */
export async function changed({ cookie, removed }) {
  if (removed || !cookie.httpOnly) return;
  const { kept } = await recall();
  const host = cookie.domain.replace(/^\./, "");
  if (Object.keys(kept).some((site) => host === site || host.endsWith(`.${site}`))) await chrome.alarms.create("soon", { delayInMinutes: SOON_MIN });
}

/** Send the sessions that are new since the last time. */
export async function renew() {
  const { flow, kept } = await recall();
  if (!flow) return;
  const fresh = [];
  for (const [site, { mark }] of Object.entries(kept)) {
    if (!await chrome.permissions.contains({ origins: originsOf(site) })) continue; // taken away in Chrome's settings
    const found = sitesOf(await chrome.cookies.getAll({ domain: site, partitionKey: {} })).find((one) => one.site === site);
    // Whoever signs out here is not signed out in Flow: that is a decision for there.
    if (found?.login && await markOf(found.cookies) !== mark) fresh.push(found);
  }
  if (!fresh.length) return;
  try {
    await post(flow, { cookies: fresh.flatMap(({ cookies }) => cookies), kept: Object.keys(kept), renewed: fresh.map(({ site }) => site) });
    await keep(fresh);
  } catch (error) { await chrome.storage.local.set({ trouble: error.message }); } // the next time will do
}
