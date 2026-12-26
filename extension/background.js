// Right-clicking a link saves it at once. The toolbar button and the shortcut open popup.html.
import { SAYS, save } from "./edition.js";

chrome.runtime.onInstalled.addListener(() => chrome.contextMenus.create(
  { id: "save-link", title: "Save link for tomorrow", contexts: ["link"] }));

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  const { state } = await save(info.linkUrl);
  const good = state === "saved" || state === "waiting", where = tab?.id >= 0 ? { tabId: tab.id } : {};
  const show = (text, title) => Promise.all([
    chrome.action.setBadgeText({ ...where, text }), chrome.action.setTitle({ ...where, title })]).catch(() => {});
  chrome.action.setBadgeTextColor({ ...where, color: "#fff" });
  chrome.action.setBadgeBackgroundColor({ ...where, color: good ? "#2e7d32" : "#b3261e" });
  await show(good ? "✓" : "!", SAYS[state]);
  setTimeout(show, good ? 3000 : 10000, "", "Save for tomorrow");
});
