// Logins that you want to keep fresh are looked after here. A click on the icon opens popup.html.
import { changed, plan, renew } from "./fresh.js";

chrome.runtime.onInstalled.addListener(({ reason }) => { if (reason === "install") chrome.runtime.openOptionsPage(); plan(); });
chrome.runtime.onStartup.addListener(plan);
chrome.alarms.onAlarm.addListener(renew);
chrome.cookies.onChanged.addListener(changed);
