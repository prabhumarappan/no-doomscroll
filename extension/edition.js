// Everything that talks to the daily edition. For another address, change it here and in manifest.json.
import { mark } from "./address.js";

export const EDITION = "https://daily.prabhum.workers.dev";

export const SAYS = {
  saved: "Saved for tomorrow",
  waiting: "Already on your list",
  undone: "Taken back",
  removed: "Removed",
  taken: "Too late to undo: the morning job has it",
  gone: "It wasn't on your list any more",
  full: "Too many saved articles are waiting",
  invalid: "This page can't be saved",
  unconnected: "Connect the extension first",
  refused: "The key wasn't accepted",
  offline: "Couldn't reach your edition. Check your connection",
  failed: "Something went wrong. Try again",
};
const OTHER = ["connected", "list", "restored"];
const EVERY = 15 * 60000;                     // how often the list is fetched again while browsing
const LAG = 2 * 60000;                        // Cloudflare's lists can be behind by a minute; what was done here counts until then
const store = chrome.storage.local;

export function canSave(address) {
  const url = URL.canParse(address ?? "") ? new URL(address) : null;
  return Boolean(url) && ["http:", "https:"].includes(url.protocol) && url.origin !== EDITION;
}

/** Always resolves to an object whose state is one of the names above. */
async function ask(method, path, body, key) {
  key ??= (await store.get("key")).key;
  if (!key) return { state: "unconnected" };
  let response;
  try {
    response = await fetch(EDITION + path, {
      method, body: body && JSON.stringify(body), headers: { Authorization: `Bearer ${key}` },
      credentials: "omit", cache: "no-store", signal: AbortSignal.timeout(15000),
    });
  } catch {
    return { state: "offline" };
  }
  const answer = await response.json().catch(() => null);
  return answer?.state in SAYS || OTHER.includes(answer?.state) ? answer : { state: "failed" };
}

// ---------- which pages are on the list ----------
// "saved" is the list as last fetched: a fingerprint of each address, and the day it is due. "recent" is what was
// done here since, which a list fetched too soon may not show. Addresses are compared here and never sent.

async function note(address, change) {
  const { recent = {} } = await store.get("recent");
  recent[await mark(address)] = { ...change, at: Date.now() };
  await store.set({ recent });
}

/** { day, id } when the page is on the list, else null. */
export async function onList(address) {
  if (!canSave(address)) return null;
  const { saved = {}, recent = {} } = await store.get(["saved", "recent"]), h = await mark(address);
  if (recent[h]) return recent[h].day ? recent[h] : null;
  return Object.hasOwn(saved, h) ? { day: saved[h] } : null;
}

export async function refresh(now = false) {
  const { asked = 0, key } = await store.get(["asked", "key"]);
  if (!key || (!now && Date.now() - asked < EVERY)) return null;
  const started = Date.now();
  await store.set({ asked: started });
  const answer = await ask("GET", "/api/saved");
  if (answer.state === "list") {
    const { recent = {} } = await store.get("recent");
    const kept = Object.fromEntries(Object.entries(recent).filter(([, r]) => started - r.at < LAG));
    await store.set({ saved: answer.saved, recent: kept });
  }
  return answer.state;
}

// ---------- changing it ----------

export async function save(address, title) {
  if (!canSave(address)) return { state: "invalid" };
  const answer = await ask("POST", "/api/save", { url: address, title: title?.slice(0, 300) });
  if (["saved", "waiting"].includes(answer.state)) await note(address, { day: answer.day ?? "soon", id: answer.id });
  return answer;
}
export async function undoSave(address, id) {
  const answer = await ask("DELETE", `/api/save/${id}`);
  if (answer.state === "undone") await note(address, { day: null });
  return answer;
}
export async function remove(address) {
  const id = (await onList(address))?.id;
  const answer = await ask("DELETE", `/api/saved/${await mark(address)}${id ? `?id=${id}` : ""}`);
  if (["removed", "gone"].includes(answer.state)) await note(address, { day: null });
  return answer;
}
export async function undoRemove(address) {
  const answer = await ask("DELETE", `/api/removed/${await mark(address)}`);
  if (answer.state === "restored") await note(address, { day: answer.day, id: answer.id });
  return answer;
}

/** Keep the key only if the edition accepts it. */
export async function connect(key) {
  const answer = /^[\w-]{20,100}$/.test(key) ? await ask("GET", "/api/save", undefined, key) : { state: "refused" };
  if (answer.state === "connected") {
    await store.set({ key });
    await refresh(true);
  }
  return answer;
}

/** "tomorrow", or "Monday 28 December". */
export function dayName(day) {
  const d = new Date(`${day}T12:00`), today = new Date();
  if (isNaN(d)) return "a coming edition";
  const away = Math.round((d - today.setHours(12, 0, 0, 0)) / 86400000);
  return away === 0 ? "today" : away === 1 ? "tomorrow"
    : `${d.toLocaleDateString("en-GB", { weekday: "long" })} ${d.getDate()} ${d.toLocaleDateString("en-GB", { month: "long" })}`;
}
