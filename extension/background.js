// Right-clicking a link saves it at once. The toolbar button and the shortcut open popup.html.
// The button turns green with a tick on pages that are on the list.
import { SAYS, onList, refresh, save } from "./edition.js";

const icons = (name) => Object.fromEntries([16, 48, 128].map((n) => [n, `icons/${name}${n}.png`]));

async function paint(tab) {
  const there = await onList(tab.url);
  await Promise.all([
    chrome.action.setIcon({ tabId: tab.id, path: icons(there ? "saved-" : "") }),
    chrome.action.setTitle({ tabId: tab.id, title: there ? "Saved: click to see or remove" : "Save for tomorrow" }),
  ]).catch(() => {});                         // the tab may be gone by now
}
const paintAll = async () => Promise.all((await chrome.tabs.query({ active: true })).map(paint));

chrome.tabs.onActivated.addListener(async ({ tabId }) => {
  const tab = await chrome.tabs.get(tabId).catch(() => null);
  if (tab) await paint(tab);
  await refresh();
});
chrome.tabs.onUpdated.addListener(async (_id, change, tab) => {
  if (!change.url && !change.status) return;
  await paint(tab);
  if (tab.active) await refresh();
});
chrome.storage.onChanged.addListener((changes) => {
  if (changes.saved || changes.recent) paintAll();
});
chrome.runtime.onStartup.addListener(async () => {
  await paintAll();
  await refresh();
});

chrome.runtime.onInstalled.addListener(async () => {
  chrome.contextMenus.create({ id: "save-link", title: "Save link for tomorrow", contexts: ["link"] });
  await refresh(true);
  await paintAll();
});

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  const { state } = await save(info.linkUrl);
  const good = state === "saved" || state === "waiting", where = tab?.id >= 0 ? { tabId: tab.id } : {};
  chrome.action.setBadgeTextColor({ ...where, color: "#fff" });
  chrome.action.setBadgeBackgroundColor({ ...where, color: good ? "#2e7d32" : "#b3261e" });
  await Promise.all([chrome.action.setBadgeText({ ...where, text: good ? "✓" : "!" }),
    chrome.action.setTitle({ ...where, title: SAYS[state] })]).catch(() => {});
  setTimeout(async () => {
    await chrome.action.setBadgeText({ ...where, text: "" }).catch(() => {});
    const now = tab?.id >= 0 && await chrome.tabs.get(tab.id).catch(() => null);
    if (now) await paint(now);
  }, good ? 3000 : 10000);
});
