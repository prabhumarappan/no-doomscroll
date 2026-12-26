const EDITION = "https://daily.prabhum.workers.dev";

// The save page only gets the address filled in. Saving still takes a press of its button, behind the sign-in.
function saveLater(address, tab) {
  const url = URL.canParse(address ?? "") ? new URL(address) : null;
  if (!url || !["http:", "https:"].includes(url.protocol) || url.origin === EDITION) return refuse(tab);
  chrome.tabs.create({
    url: `${EDITION}/save?url=${encodeURIComponent(address)}`,
    ...(tab?.id >= 0 && { index: tab.index + 1, openerTabId: tab.id, windowId: tab.windowId }),
  });
}

function refuse(tab) {
  const where = tab?.id >= 0 ? { tabId: tab.id } : {};
  chrome.action.setBadgeBackgroundColor({ ...where, color: "#b3261e" });
  chrome.action.setBadgeText({ ...where, text: "no" });
  setTimeout(() => chrome.action.setBadgeText({ ...where, text: "" }).catch(() => {}), 2000);
}

chrome.runtime.onInstalled.addListener(() => chrome.contextMenus.create(
  { id: "save-link", title: "Save link for tomorrow", contexts: ["link"] }));
chrome.contextMenus.onClicked.addListener((info, tab) => saveLater(info.linkUrl, tab));
chrome.action.onClicked.addListener((tab) => saveLater(tab.url, tab));
