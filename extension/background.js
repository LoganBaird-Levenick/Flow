// A click on the icon opens the page. Logins that you want to keep fresh are looked after here.
import { changed, plan, renew } from "./fresh.js";

chrome.action.onClicked.addListener(() => chrome.runtime.openOptionsPage());
chrome.runtime.onInstalled.addListener(({ reason }) => { if (reason === "install") chrome.runtime.openOptionsPage(); plan(); });
chrome.runtime.onStartup.addListener(plan);
chrome.alarms.onAlarm.addListener(renew);
chrome.cookies.onChanged.addListener(changed);
