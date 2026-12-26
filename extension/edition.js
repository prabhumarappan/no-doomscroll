// Everything that talks to the daily edition. For another address, change it here and in manifest.json.
export const EDITION = "https://daily.prabhum.workers.dev";

export const SAYS = {
  saved: "Saved for tomorrow",
  waiting: "Already waiting for tomorrow",
  undone: "Taken back",
  taken: "Too late to undo: it's already in an edition",
  full: "Too many saved articles are waiting",
  invalid: "This page can't be saved",
  unconnected: "Connect the extension first",
  refused: "The key wasn't accepted",
  offline: "Couldn't reach your edition. Check your connection",
  failed: "Something went wrong. Try again",
};

export function canSave(address) {
  const url = URL.canParse(address ?? "") ? new URL(address) : null;
  return Boolean(url) && ["http:", "https:"].includes(url.protocol) && url.origin !== EDITION;
}

/** Always resolves to an object whose state is one of the names above, or "connected". */
async function ask(method, path, body, key) {
  key ??= (await chrome.storage.local.get("key")).key;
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
  return answer?.state in SAYS || answer?.state === "connected" ? answer : { state: "failed" };
}

export const save = async (address) => canSave(address) ? ask("POST", "/api/save", { url: address }) : { state: "invalid" };
export const undo = (id) => ask("DELETE", `/api/save/${id}`);

/** Keep the key only if the edition accepts it. */
export async function connect(key) {
  const answer = /^[\w-]{20,100}$/.test(key) ? await ask("GET", "/api/save", undefined, key) : { state: "refused" };
  if (answer.state === "connected") await chrome.storage.local.set({ key });
  return answer;
}
