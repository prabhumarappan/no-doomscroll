// The daily edition on Cloudflare: the Mac uploads finished editions, and your devices read them here.
// Every file is stored ready to send, because the free plan allows 10 ms of work per request.

import { mark } from "./address.js";

const DAYS = 30;                              // how long an edition stays
const LARGEST = 24 * 1024 * 1024;             // Cloudflare's free storage takes 25 MiB per file
const TYPES = { xhtml: "application/xhtml+xml", css: "text/css", png: "image/png", jpg: "image/jpeg" };
const SAFE = {
  "X-Content-Type-Options": "nosniff",
  "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'",
  "Cache-Control": "private, no-transform",
  "Strict-Transport-Security": "max-age=31536000",
  "Referrer-Policy": "no-referrer",
  "X-Robots-Tag": "noindex",
};
const FILE = String.raw`((?:images/)?\w[\w-]*\.(?:xhtml|css|png|jpg))`;
const DATE = String.raw`(\d{4}-\d\d-\d\d)`;

const CSS = `body{font-family:Georgia,serif;line-height:1.55;max-width:42em;margin:0 auto;padding:1em}
@media (prefers-color-scheme:dark){body{background:#161616;color:#ddd}a{color:#9bf}}`;   // as in edition.py
const FORM_CSS = `:root{color-scheme:light dark}input,textarea{width:100%;box-sizing:border-box;font-size:1em;padding:.5em}input[type=number]{width:6em;display:block}
ul.saved{list-style:none;padding:0}.saved li{margin:0 0 1.2em;overflow-wrap:anywhere}.saved p{margin:.1em 0;font-size:.9em;opacity:.8}.saved form{display:inline}
.saved button{font-size:.9em;padding:.3em .8em;margin:.3em 0}textarea{min-height:60vh;font-family:ui-monospace,monospace;line-height:1.5}button{font-size:1em;padding:.5em 1em;margin:.5em 0}`;
const WAITING = 200;                          // most saved articles waiting at once, so a leaked key can't fill the storage

const reply = (body, type = "text/html; charset=utf-8", status = 200, extra = {}) =>
  new Response(body, { status, headers: { ...SAFE, "Content-Type": type, ...extra } });

const page = (title, inner, status = 200, extra = {}) =>
  reply(`<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">` +
    `<meta name="viewport" content="width=device-width, initial-scale=1"><title>${title}</title>` +
    `<style>${CSS}</style></head><body>${inner}</body></html>`, undefined, status, extra);

const missing = () => page("Not found", "<h1>Not found</h1>", 404);

/** Compare hashes in full, so the time taken says nothing about how close a guess was. */
async function same(sent, secret) {
  if (!secret) return false;
  const hash = async (text) => new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text)));
  const [a, b] = await Promise.all([hash(sent), hash(secret)]);
  return a.reduce((difference, byte, i) => difference | (byte ^ b[i]), 0) === 0;
}

async function mayRead(request, env) {
  const [kind, value] = (request.headers.get("Authorization") || "").split(" ");
  let sent = "";
  try {
    sent = atob(value || "");
  } catch { /* not a password header */ }
  return await same(sent, env.READER_PASSWORD && `reader:${env.READER_PASSWORD}`) && kind.toLowerCase() === "basic";
}

function title(day) {
  const d = new Date(`${day}T00:00:00Z`);
  const name = (options) => d.toLocaleDateString("en-GB", { ...options, timeZone: "UTC" });
  return `${name({ weekday: "long" })}, ${d.getUTCDate()} ${name({ month: "long" })} ${d.getUTCFullYear()}`;
}

/** Finished editions, newest first. Each has its own listing, written last by the upload. */
async function editions(env) {
  const { keys } = await env.EDITIONS.list({ prefix: "edition:" });
  return keys.map((k) => ({ day: k.name.slice(8), ...k.metadata })).reverse();
}

const escaped = (text) => text.replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`)
  .replaceAll("&#38;", "&amp;").replaceAll("&#60;", "&lt;").replaceAll("&#62;", "&gt;").replaceAll("&#34;", "&quot;");

// The same settings and checks as in edition.py: what each is when missing, its lowest and its highest.
const SETTINGS = {
  "articles": [10, 1, 30, "Most new articles in an edition"],
  "max article minutes": [15, 0, 999, "Longest new article, in minutes (0 for any length)"],
  "max total minutes": [45, 0, 999, "Whole edition, in minutes (0 for no limit)"],
};
const settingLine = (name) => new RegExp(`^[ \\t]*${name}[ \\t]*:(.*)$`, "im");

function settings(text) {
  return Object.fromEntries(Object.entries(SETTINGS).map(([name, [usual, low, high]]) => {
    const value = (text.match(settingLine(name))?.[1] ?? String(usual)).trim();
    if (!/^[0-9]{1,3}$/.test(value) || +value < low || +value > high)
      throw new RangeError(`${name} must be a whole number from ${low} to ${high}, not "${value}"`);
    return [name, +value];
  }));
}

function setSetting(text, name, value) {
  const line = `${name}: ${value.trim()}`, pattern = settingLine(name);
  settings(line);
  return pattern.test(text) ? text.replace(pattern, () => line) : `${line}\n${text}`;
}

function checkSources(text) {
  settings(text);
  let found = 0;
  for (const line of text.split("\n").map((l) => l.trim())) {
    if (!line || line.startsWith("#") || Object.keys(SETTINGS).some((name) => settingLine(name).test(line))) continue;
    const parts = line.split("|").map((p) => p.trim());
    if (!/^https?:\/\/[^\/\s]+/i.test(parts[1] ?? parts[0])) throw new RangeError(`no web address in this line: ${line}`);
    if (parts.slice(2).some((p) => /^only:\s*$/i.test(p))) throw new RangeError(`no label after "only:" in this line: ${line}`);
    found++;
  }
  if (!found) throw new RangeError("there are no sources in this list");
}

/** A first check only: the job looks up the address too, and won't fetch anything that isn't public. */
function checkAddress(text) {
  let url;
  try {
    url = new URL(text.trim());
  } catch {
    throw new RangeError("That is not a web address.");
  }
  const host = url.hostname;
  if (!/^https?:$/.test(url.protocol) || url.username || url.password || !/\.[a-z][a-z0-9-]*$/i.test(host) ||
      /\.(local|localhost|internal|lan|home\.arpa)$/i.test(host)) throw new RangeError("That is not a public web address.");
  if (url.href.length > 900) throw new RangeError("That address is too long.");
  return url.href;
}

// Form pages may tell this site itself where a form was sent from, so posts from other sites can be refused.
const formPage = (name, inner, status = 200, extra = {}) =>
  page(name, `<style>${FORM_CSS}</style>${inner}`, status, { "Referrer-Policy": "same-origin", ...extra });
const back = '<p><a href="/">Back</a></p>';

const saveForm = (url = "", note = "", status = 200) => formPage("Save for tomorrow",
  `<h1>Save for tomorrow</h1><p role="status">${escaped(note)}</p><form method="post" action="/save"><input name="url" type="url" ` +
  `required placeholder="https://" value="${escaped(url)}"><button>Save</button></form><p><a href="/saved">See saved articles</a></p>${back}`, status);

function sourcesForm(text, note = "", status = 200) {
  let now = {};
  try {
    now = settings(text);
  } catch (e) {
    note ||= e.message;
  }
  const numbers = Object.entries(SETTINGS).map(([name, [usual, low, high, label]]) =>
    `<p><label>${label}<input name="${name}" type="number" min="${low}" max="${high}" required ` +
    `value="${now[name] ?? usual}"></label></p>`).join("");
  return formPage("Sources", `<h1>Sources</h1><p>${escaped(note)}</p><form method="post" action="/sources">${numbers}` +
    `<button>Save numbers</button></form><form method="post" action="/sources"><textarea name="text" rows="16">\n` +
    `${escaped(text)}</textarea><button>Save sources</button></form>${back}`, status);
}

const connectPage = (key) => formPage("Connect the browser extension",
  `<h1>Connect the browser extension</h1><p>Copy this key and paste it into the extension. It can save articles, take ` +
  `them off your list and put them back, and check whether a page is on it. It can't show your list or open anything here.</p><p><input id="key" readonly aria-label="Save key" value="${escaped(key)}">` +
  `<button id="copy">Copy</button> <span id="note" role="status"></span></p>${back}<script src="/copy.js"></script>`,
  200, { "Cache-Control": "no-store" });
const COPY = `const key = document.getElementById("key"), note = document.getElementById("note");
document.getElementById("copy").onclick = async () => {
  key.select();
  try {
    await navigator.clipboard.writeText(key.value);
    note.textContent = "Copied. Now open the extension and paste it.";
  } catch {
    note.textContent = "Copy the selected text yourself.";
  }
};`;

const notMoved = () => page("Not ready", "<h1>Not ready</h1><p>The sources are still kept on the computer.</p>", 404);

// ---------- saved articles ----------
// A save is an "inbox:" entry until the morning job takes it into its queue. Taking one off the list is a "removal:"
// entry, which the job applies to the queue. The job writes "saved", a summary of the queue, after each run.
// Listings can lag by a minute, but reading one entry by its name doesn't, so whatever changes the list does that.

const stamp = (at) => at.replace(/\W/g, "");
const CLOCK = new Intl.DateTimeFormat("en-CA", { timeZone: "America/New_York", year: "numeric", month: "2-digit",
  day: "2-digit", hour: "2-digit", hourCycle: "h23" });
/** New York's date and hour. */
function clock(at) {
  const part = Object.fromEntries(CLOCK.formatToParts(new Date(at)).map((p) => [p.type, p.value]));
  return { date: `${part.year}-${part.month}-${part.day}`, hour: +part.hour };
}
const addDays = (day, n) => new Date(Date.parse(day) + n * 86400000).toISOString().slice(0, 10);
/** The next edition's day: today's until it is made or its morning has passed. */
function nextDay(made) {
  const { date, hour } = clock(Date.now());
  return hour < 6 && !(made >= date) ? date : addDays(date, 1);
}
const dueOf = (at, next) => {
  const due = addDays(clock(at).date, 1);
  return due > next ? due : next;
};

/** What waits, what was delivered and what failed. "extra" are removals the listing may not have yet. */
async function savedArticles(env, extra = []) {
  const [text, inbox, removals] = await Promise.all([env.EDITIONS.get("saved"),
    env.EDITIONS.list({ prefix: "inbox:" }), env.EDITIONS.list({ prefix: "removal:" })]);
  const known = { waiting: [], failed: [], delivered: [], done: [], ...JSON.parse(text || "{}") };
  const done = new Set(known.done), next = nextDay(known.day), removed = new Map(), waiting = new Map();
  for (const [h, at] of [...removals.keys.map((k) => [k.name.slice(8), stamp(k.metadata.at)]), ...extra])
    if (!done.has(`${h}_${at}`) && !(removed.get(h) > at)) removed.set(h, at);
  for (const item of known.waiting) {
    const h = await mark(item.url);
    if (!removed.has(h)) waiting.set(h, { ...item, h, due: item.due > next ? item.due : next });
  }
  for (const { name, metadata: m } of inbox.keys) {
    const id = name.slice(6), h = await mark(m.url);
    if (done.has(id) || removed.get(h) >= stamp(m.asked ?? m.at)) continue;
    const there = waiting.get(h);
    if (there) (there.ids ??= []).push(id);
    else waiting.set(h, { url: m.url, title: m.title, at: m.at, h, ids: [id], due: dueOf(m.at, next) });
  }
  const failed = [];
  for (const item of known.failed) {
    const h = await mark(item.url);
    if (!removed.has(h) && !waiting.has(h)) failed.push({ ...item, h });
  }
  return { next, failed, delivered: known.delivered, waiting: [...waiting.values()].sort((a, b) => a.due < b.due ? -1 : a.due > b.due ? 1 : 0) };
}

/** One line of text, short enough for the 1024 bytes Cloudflare allows beside an entry. */
function fitting(details) {
  let title = [...String(details.title ?? "").replace(/[\s\p{Cc}]+/gu, " ").trim()].slice(0, 200);
  const size = () => new TextEncoder().encode(JSON.stringify({ ...details, title: title.join("") })).length;
  while (title.length && size() > 1000) title = title.slice(0, Math.floor(title.length * 0.8));
  return { ...details, title: title.join("").toWellFormed() || undefined };
}
async function intoInbox(env, details) {
  const id = `${stamp(details.asked ?? details.at)}-${crypto.randomUUID().slice(0, 8)}`;
  await env.EDITIONS.put(`inbox:${id}`, "", { metadata: fitting(details) });
  return id;
}

/** Put one article in the inbox, unless it is waiting already. */
async function saveArticle(env, address, title) {
  const url = checkAddress(address), h = await mark(url), { waiting, next } = await savedArticles(env);
  const there = waiting.find((item) => item.h === h);
  if (there && !(await env.EDITIONS.getWithMetadata(`removal:${h}`)).metadata) {
    // The listing may still show an entry that was just deleted, so look at the entries themselves.
    const entries = await Promise.all((there.ids ?? []).map((id) => env.EDITIONS.getWithMetadata(`inbox:${id}`)));
    if (!there.at || entries.some((e) => e.metadata)) return { state: "waiting", day: there.due };
  }
  if (waiting.length >= WAITING) return { state: "full" };
  const at = new Date().toISOString();
  return { state: "saved", id: await intoInbox(env, { url, at, title }), day: dueOf(at, next) };
}

/** Take an article off the list. "id" is its inbox entry when it is too new to be listed. */
async function removeArticle(env, h, id) {
  const { waiting, failed } = await savedArticles(env);
  let item = [...waiting, ...failed].find((i) => i.h === h);
  if (!item && id) {
    const { metadata } = await env.EDITIONS.getWithMetadata(`inbox:${id}`);
    if (metadata && await mark(metadata.url) === h) item = metadata;
  }
  if (!item) return null;
  const at = new Date().toISOString(), first = item.at ?? `${addDays(item.due ?? at.slice(0, 10), -1)}T17:00:00.000Z`;
  await env.EDITIONS.put(`removal:${h}`, JSON.stringify({ at: first, title: item.title }), { metadata: { url: item.url, at } });
  await Promise.all([...new Set([...(item.ids ?? []), ...(id ? [id] : [])])].map((i) => env.EDITIONS.delete(`inbox:${i}`)));
  return at;
}

/** Undo that: the article goes back into the inbox with its first date, which also works if the job has been by. */
async function putBack(env, h) {
  const { value, metadata } = await env.EDITIONS.getWithMetadata(`removal:${h}`);
  if (!metadata) return { state: "taken" };
  const { at, title } = JSON.parse(value), asked = new Date().toISOString();
  const id = await intoInbox(env, { url: metadata.url, at, asked, title });
  await env.EDITIONS.delete(`removal:${h}`);
  return { state: "restored", id, day: dueOf(at, nextDay(JSON.parse(await env.EDITIONS.get("saved") || "{}").day)) };
}

const DAY_NAMES = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
function dayName(day) {
  const d = new Date(day);
  return `${DAY_NAMES[d.getUTCDay()]} ${d.getUTCDate()} ${MONTHS[d.getUTCMonth()]}`;
}

// The browser that took something off the list remembers it for two minutes, until every listing knows.
const justRemoved = (request) => [...(request.headers.get("Cookie") || "").matchAll(/([0-9a-f]{24})_(\d{8}T\d{9}Z)/g)]
  .map((m) => [m[1], m[2]]).slice(-20);

async function savedPage(request, env) {
  const [{ waiting, failed, delivered }, online] = await Promise.all([savedArticles(env, justRemoved(request)), editions(env)]);
  const days = new Set(online.map((e) => e.day)), today = clock(Date.now()).date;
  const site = (url) => escaped(url.replace(/^https?:\/\/(www\.)?/i, "").replace(/[\/?#].*$/, ""));
  const link = ({ url, title }) => /^https?:/i.test(url) ? `<a href="${escaped(url)}" rel="noreferrer">${escaped(title || url)}</a>` : escaped(title || url);
  const when = (day) => day === today ? "Today" : day === addDays(today, 1) ? "Tomorrow" : dayName(day);
  const about = (item, ...more) => `<p>${[site(item.url), item.minutes && `${+item.minutes} min`, ...more].filter(Boolean).join(" · ")}</p>`;
  const remove = (item) => `<form method="post" action="/saved"><input type="hidden" name="article" value="${item.h}">` +
    `<button aria-label="Remove ${escaped(item.title || item.url)}">Remove</button></form>`;
  const list = (items, show, empty) => items.length ? `<ul class="saved">${items.map((i) => `<li>${show(i)}</li>`).join("")}</ul>` : `<p>${empty}</p>`;
  return formPage("Saved articles", `<h1>Saved articles</h1><h2>Waiting</h2>` +
    list(waiting, (i) => link(i) + about(i, when(i.due)) +
      (i.trouble ? `<p>Couldn't be added yet: ${escaped(i.trouble)}. It will be tried again.</p>` : "") + remove(i),
      `Nothing is waiting. <a href="/save">Save an article</a> and it will be in the next edition.`) +
    (failed.length ? `<h2>Couldn't be delivered</h2>` + list(failed, (i) => link(i) + about(i) +
      `<p>Tried three times: ${escaped(i.trouble || "the page couldn't be read")}.</p>` +
      `<a href="/save?url=${encodeURIComponent(i.url)}">Try again</a> ${remove(i)}`) : "") +
    `<h2>Already delivered</h2>` + list(delivered, (i) => link(i) + about(i, days.has(i.edition)
      ? `<a href="/read/${i.edition}/front.xhtml">${dayName(i.edition)}</a>` : dayName(i.edition)),
      "Articles you saved are listed here once they have been in an edition.") +
    `<p>A new save can take a minute to show here.</p>${back}`);
}

/**
 * Saving from the browser extension. Its key opens only this. There are no CORS headers on purpose: the extension
 * has the browser's permission for this address, and other websites must not get in. What waits is given only as
 * fingerprints of the addresses, so the key can't be used to read the list.
 */
async function api(request, env, path, url) {
  const say = (status, answer) => reply(JSON.stringify(answer), "application/json", status, { "Cache-Control": "no-store" });
  if (!await same(request.headers.get("Authorization") || "", env.SAVE_KEY && `Bearer ${env.SAVE_KEY}`))
    return say(401, { state: "refused" });
  const ask = `${request.method} ${path}`;
  if (ask === "GET /api/save") return say(200, { state: "connected" });
  if (ask === "GET /api/saved")
    return say(200, { state: "list", saved: Object.fromEntries((await savedArticles(env)).waiting.map((i) => [i.h, i.due])) });
  if (ask === "POST /api/save") {
    if (Number(request.headers.get("Content-Length")) > 4000) return say(413, { state: "invalid" });
    const text = await request.text();
    if (text.length > 4000) return say(413, { state: "invalid" });
    try {
      const sent = JSON.parse(text), answer = await saveArticle(env, String(sent?.url ?? ""), sent?.title);
      return say(answer.state === "full" ? 429 : 200, answer);
    } catch (e) {
      if (!(e instanceof RangeError || e instanceof SyntaxError)) throw e;
      return say(400, { state: "invalid" });
    }
  }
  let m;
  if ((m = ask.match(/^DELETE \/api\/saved\/([0-9a-f]{24})$/))) {
    const id = url.searchParams.get("id");
    const at = await removeArticle(env, m[1], /^[\w-]{1,60}$/.test(id ?? "") ? id : null);
    return at ? say(200, { state: "removed" }) : say(404, { state: "gone" });
  }
  if ((m = ask.match(/^DELETE \/api\/removed\/([0-9a-f]{24})$/))) {
    const answer = await putBack(env, m[1]);
    return say(answer.state === "taken" ? 404 : 200, answer);
  }
  if (!(m = ask.match(/^DELETE \/api\/save\/([\w-]{1,60})$/))) return say(404, { state: "unknown" });
  const { metadata } = await env.EDITIONS.getWithMetadata(`inbox:${m[1]}`);
  if (!metadata) return say(404, { state: "taken" });
  await env.EDITIONS.delete(`inbox:${m[1]}`);
  return say(200, { state: "undone" });
}

/** Saving articles and changing sources. A link can only fill in a form; the button does the rest. */
async function forms(request, env, url) {
  const { pathname: path, origin } = url;
  if (request.method === "GET" || request.method === "HEAD") {
    if (path === "/save") return saveForm(url.searchParams.get("url") ?? "");
    if (path === "/saved") return savedPage(request, env);
    const text = await env.EDITIONS.get("sources");
    return text === null ? notMoved() : sourcesForm(text);
  }
  if (request.method !== "POST") return reply("Not possible", "text/plain", 405);
  const from = request.headers.get("Origin");
  if (from && from !== origin) return reply("Refused", "text/plain", 403);
  if (Number(request.headers.get("Content-Length")) > 200000) return reply("Too large", "text/plain", 413);
  const form = new URLSearchParams(await request.text());
  if (path === "/saved") {
    const h = form.get("article") ?? "", at = /^[0-9a-f]{24}$/.test(h) ? await removeArticle(env, h) : null;
    const gone = [...justRemoved(request), ...(at ? [[h, stamp(at)]] : [])].slice(-20).map((r) => r.join("_")).join(".");
    return reply(null, "text/plain", 303, { Location: "/saved",
      "Set-Cookie": `removed=${gone}; Path=/saved; Max-Age=120; HttpOnly; Secure; SameSite=Strict` });
  }
  if (path === "/save") {
    try {
      const { state } = await saveArticle(env, form.get("url") ?? "");
      if (state === "full") return saveForm(form.get("url"), "Too many saved articles are waiting already.", 429);
      return saveForm("", state === "saved" ? "Saved for tomorrow." : "Already waiting for tomorrow.");
    } catch (e) {
      if (!(e instanceof RangeError)) throw e;
      return saveForm(form.get("url") ?? "", e.message, 400);
    }
  }
  const old = await env.EDITIONS.get("sources");
  if (old === null) return notMoved();
  let text = form.has("text") ? form.get("text").replaceAll("\r\n", "\n") : old;
  try {
    if (!form.has("text"))
      for (const name of Object.keys(SETTINGS).reverse()) if (form.has(name)) text = setSetting(text, name, form.get(name));
    checkSources(text);
  } catch (e) {
    if (!(e instanceof RangeError)) throw e;
    return sourcesForm(text, e.message, 400);
  }
  await env.EDITIONS.put("sources", text);
  return sourcesForm(text, "Saved. It counts from the next edition.");
}

// ---------- the morning timer ----------
// GitHub's own schedule can be hours late, so this starts the job on time. That schedule stays as the backup: a job that
// finds today's edition already made does nothing.

const JOB = "https://api.github.com/repos/prabhumarappan/no-doomscroll/actions/workflows/edition.yml/dispatches";
const newYork = new Intl.DateTimeFormat("en-CA", { timeZone: "America/New_York", hourCycle: "h23",
  year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit" });

function newYorkTime(when) {
  const part = Object.fromEntries(newYork.formatToParts(when).map(({ type, value }) => [type, value]));
  return { day: `${part.year}-${part.month}-${part.day}`, hour: +part.hour };
}

/** Tells a new key from the one a problem was noted for, without keeping the key. */
async function keyMark(key) {
  const hash = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(`job key ${key}`));
  return [...new Uint8Array(hash).slice(0, 6)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

/** Start the job on GitHub, and note for the home page how that went. The key goes to GitHub and nowhere else. */
async function startJob(env, task) {
  const key = env.GITHUB_JOB_KEY?.trim();
  if (!key) return { trouble: "missing" };
  const result = { key: await keyMark(key), at: new Date().toISOString() };
  try {
    const r = await fetch(JOB, {
      method: "POST", redirect: "manual", signal: AbortSignal.timeout(20000),
      headers: { Authorization: `Bearer ${key}`, Accept: "application/vnd.github+json", "Content-Type": "application/json",
        "User-Agent": "daily-edition", "X-GitHub-Api-Version": "2022-11-28" },
      body: JSON.stringify({ ref: "main", inputs: { task } }),
    });
    await r.body?.cancel();
    result.status = r.status;
    if (!r.ok) result.trouble = [401, 403, 404].includes(r.status) ? "refused" : "failed";
    const ends = r.headers.get("github-authentication-token-expiration")?.match(/^\d{4}-\d\d-\d\d/);
    if (ends) result.ends = ends[0];
  } catch {
    result.trouble = "failed";
  }
  await env.EDITIONS.put("timer", JSON.stringify(result));
  return result;
}

/** What the reader should know about the timer, if anything. */
async function timerNote(env) {
  const late = "Until then, editions may come hours late.", key = env.GITHUB_JOB_KEY?.trim();
  if (!key) return `The morning timer has no GitHub key yet. ${late}`;
  const last = JSON.parse(await env.EDITIONS.get("timer") ?? "{}");
  if (last.key !== await keyMark(key)) return "";       // a new key, not tried yet
  if (last.trouble === "refused") return `GitHub refused the morning timer's key. It needs a new one. ${late}`;
  if (last.trouble) return "The morning timer couldn't start the last edition on GitHub. It tries again tomorrow.";
  const days = last.ends ? Math.ceil((Date.parse(last.ends) - Date.now()) / 86400000) : Infinity;
  if (days <= 0) return `The morning timer's GitHub key has expired. It needs a new one. ${late}`;
  return days <= 14 ? `The morning timer's GitHub key expires on ${title(last.ends)}. It needs a new one before then.` : "";
}

async function home(env) {
  const note = await timerNote(env).catch(() => "");    // never keeps the editions from being read
  const list = (await editions(env)).map(({ day }) => `<a href="/read/${day}/front.xhtml">${title(day)}</a>`);
  return page("Daily Edition", "<h1>Daily Edition</h1>" + (note && `<p><strong>${note}</strong></p>`) + (list.length
    ? `<h2>${list[0]}</h2><h3>Earlier</h3>` + list.slice(1).map((a) => `<p>${a}</p>`).join("")
    : "<p>The first edition hasn't arrived yet.</p>") +
    '<hr><p><a href="/save">Save an article for tomorrow</a> · <a href="/saved">Saved articles</a> · <a href="/sources">Sources</a></p>' +
    (env.SAVE_KEY ? '<p><a href="/connect">Connect the browser extension</a></p>' : "") + (env.FEED_TOKEN
    ? `<p><a href="/feed/${env.FEED_TOKEN}/feed.xml">Read in an RSS app</a> (copy this link into the app, and keep it private)</p>`
    : ""));
}

async function catalog(env) {
  const list = await editions(env);
  const entries = list.map(({ day, updated }) =>
    `<entry><title>${title(day)}</title><id>edition:${day}</id><updated>${updated}</updated>` +
    `<author><name>Daily Edition</name></author><link rel="http://opds-spec.org/acquisition" ` +
    `type="application/epub+zip" href="/download/${day}.epub"/></entry>`);
  return reply(`<?xml version="1.0" encoding="utf-8"?><feed xmlns="http://www.w3.org/2005/Atom">` +
    `<id>edition:catalog</id><title>Daily Edition</title><updated>${list[0]?.updated ?? "2026-01-01T00:00:00Z"}</updated>` +
    `<link rel="self" href="/opds" type="application/atom+xml;profile=opds-catalog;kind=acquisition"/>` +
    `${entries.join("")}</feed>`, "application/atom+xml;profile=opds-catalog;kind=acquisition");
}

async function stored(env, day, name) {
  const version = await env.EDITIONS.get(`edition:${day}`);
  return version && env.EDITIONS.get(`file:${day}/${version}/${name}`, "arrayBuffer");
}

/** The feed for RSS apps, which often can't send a password: the secret is in the address, and opens only this. */
async function feed(request, env, path) {
  const [, token, rest] = path.match(/^\/feed\/([^/]*)\/?(.*)$/);
  if (!await same(token, env.FEED_TOKEN)) return missing();
  if (!["GET", "HEAD"].includes(request.method)) return reply("Read only", "text/plain", 405);
  if (rest === "feed.xml") {
    const body = await env.EDITIONS.get("feed");     // written without the key, which only this Worker needs
    return body ? reply(body.replaceAll("FEED-KEY-GOES-HERE", env.FEED_TOKEN), "application/atom+xml; charset=utf-8") : missing();
  }
  const m = rest.match(new RegExp(`^${DATE}/(images/\\w[\\w-]*\\.(png|jpg))$`));
  const picture = m && await stored(env, m[1], m[2]);
  return picture ? reply(picture, TYPES[m[3]]) : missing();
}

/** What the morning job keeps here between runs: its queue, the sources, and saved articles it hasn't taken yet. */
async function kept(request, env, path) {
  const ask = `${request.method} ${path.slice(8)}`, kv = env.EDITIONS;
  let m;
  if (ask === "GET state") {
    const { value, metadata } = await kv.getWithMetadata("state", "arrayBuffer");
    return value ? reply(value, "application/octet-stream", 200, { ETag: metadata.tag }) : reply("Nothing yet", "text/plain", 404);
  }
  if ((m = ask.match(new RegExp(`^GET state/${DATE}$`)))) {
    const copy = await kv.get(`state:${m[1]}`, "arrayBuffer");
    return copy ? reply(copy, "application/octet-stream") : reply("Not found", "text/plain", 404);
  }
  if ((m = ask.match(new RegExp(`^PUT state/${DATE}$`)))) {
    const expected = request.headers.get("If-Match");
    if (!expected) return reply("Say which queue this replaces", "text/plain", 428);
    const { value, metadata } = await kv.getWithMetadata("state", "stream");
    await value?.cancel?.();
    if ((metadata?.tag ?? "none") !== expected) return reply("The queue has changed since", "text/plain", 412);
    const body = await request.arrayBuffer();
    if (!body.byteLength || body.byteLength > LARGEST) return reply("Wrong size", "text/plain", 413);
    await kv.put(`state:${m[1]}`, body, { expirationTtl: 10 * 86400 });
    await kv.put("state", body, { metadata: { tag: `"${crypto.randomUUID()}"` } });
    return reply("Stored", "text/plain");
  }
  if (ask === "GET sources") {
    const text = await kv.get("sources");
    return text === null ? reply("Nothing yet", "text/plain", 404) : reply(text, "text/plain; charset=utf-8");
  }
  if (ask === "PUT sources") {
    await kv.put("sources", await request.text());
    return reply("Stored", "text/plain");
  }
  if (ask === "GET inbox") {
    const { keys } = await kv.list({ prefix: "inbox:" });
    return reply(JSON.stringify(keys.map((k) => ({ id: k.name.slice(6), ...k.metadata }))), "application/json");
  }
  if (ask === "GET removals") {
    const { keys } = await kv.list({ prefix: "removal:" });
    return reply(JSON.stringify(keys.map((k) => ({ id: `${k.name.slice(8)}_${stamp(k.metadata.at)}`, ...k.metadata }))), "application/json");
  }
  if ((m = ask.match(/^DELETE removals\/([0-9a-f]{24})_(\w+)$/))) {
    const { metadata } = await kv.getWithMetadata(`removal:${m[1]}`);
    if (metadata && stamp(metadata.at) === m[2]) await kv.delete(`removal:${m[1]}`);    // not a newer one
    return reply("Taken", "text/plain");
  }
  if (ask === "PUT saved") {
    await kv.put("saved", await request.text());
    return reply("Stored", "text/plain");
  }
  if ((m = ask.match(/^DELETE inbox\/([\w-]+)$/))) {
    await kv.delete(`inbox:${m[1]}`);
    return reply("Taken", "text/plain");
  }
  if (ask === "POST rehearsal") {                 // tries the timer's key; the job it starts changes nothing
    const { trouble = null, status = null, ends = null } = await startJob(env, "rehearse");
    return reply(JSON.stringify({ trouble, status, ends }), "application/json", trouble ? 502 : 200);
  }
  if (ask === "GET editions") return reply(JSON.stringify((await editions(env)).map((e) => e.day)), "application/json");
  if ((m = ask.match(new RegExp(`^GET ${DATE}/edition\\.epub$`)))) {
    const book = await stored(env, m[1], "edition.epub");
    return book ? reply(book, "application/epub+zip") : reply("Not found", "text/plain", 404);
  }
  return null;
}

/** Take one file from the Mac. "done" comes last and makes the edition visible. */
async function upload(request, env, path) {
  const m = path.match(new RegExp(`^/upload/${DATE}/([0-9a-f]{12})/(?:${FILE}|(edition\\.epub)|(done))$`));
  if (!m && path !== "/upload/feed.xml") return reply("Not found", "text/plain", 404);
  if (request.method !== "PUT") return reply("Use PUT", "text/plain", 405);
  const [, day, version, file, book, done] = m || [];
  if (done) {
    const arrived = await env.EDITIONS.get(`file:${day}/${version}/edition.epub`, "stream");
    if (!arrived) return reply("The book has not arrived", "text/plain", 409);
    await arrived.cancel?.();
    const updated = new Date().toISOString().slice(0, 19) + "Z";
    await env.EDITIONS.put(`edition:${day}`, version, { expirationTtl: DAYS * 86400, metadata: { updated } });
    return reply("Published", "text/plain");
  }
  if (Number(request.headers.get("Content-Length")) > LARGEST) return reply("Too large", "text/plain", 413);
  const body = await request.arrayBuffer();
  if (body.byteLength > LARGEST) return reply("Too large", "text/plain", 413);
  if (m) await env.EDITIONS.put(`file:${day}/${version}/${file || book}`, body, { expirationTtl: (DAYS + 1) * 86400 });
  else await env.EDITIONS.put("feed", body, { expirationTtl: DAYS * 86400 });
  return reply("Stored", "text/plain");
}

export default {
  /** At 4:17 and again at 4:42 in New York, if today's edition isn't here. */
  async scheduled({ scheduledTime }, env) {
    const { day, hour } = newYorkTime(scheduledTime);
    if (hour === 4 && !await env.EDITIONS.get(`edition:${day}`)) await startJob(env, "make");
  },
  async fetch(request, env) {
    const url = new URL(request.url), path = url.pathname;
    if (url.protocol === "http:" && !["localhost", "127.0.0.1"].includes(url.hostname)) {
      url.protocol = "https:";
      return Response.redirect(url.href, 301);
    }
    if (path.startsWith("/upload/")) {
      const sent = request.headers.get("Authorization") || "";
      return await same(sent, env.UPLOAD_TOKEN && `Bearer ${env.UPLOAD_TOKEN}`)
        ? await kept(request, env, path) ?? upload(request, env, path) : reply("Refused", "text/plain", 401);
    }
    if (path.startsWith("/api/")) return api(request, env, path, url);
    if (path.startsWith("/feed/")) return feed(request, env, path);
    if (!await mayRead(request, env))
      return page("Password needed", "<h1>Password needed</h1>", 401,
        { "WWW-Authenticate": 'Basic realm="Daily Edition", charset="UTF-8"' });
    if (["/save", "/saved", "/sources"].includes(path)) return forms(request, env, url);
    if (!["GET", "HEAD"].includes(request.method)) return reply("Read only", "text/plain", 405);
    if (path === "/") return home(env);
    if (path === "/connect") return env.SAVE_KEY ? connectPage(env.SAVE_KEY) : missing();
    if (path === "/copy.js") return reply(COPY, "text/javascript; charset=utf-8");
    if (path.replace(/\/$/, "") === "/opds") return catalog(env);
    let m = path.match(new RegExp(`^/download/${DATE}\\.epub$`));
    if (m) {
      const book = await stored(env, m[1], "edition.epub");
      return book ? reply(book, "application/epub+zip", 200,
        { "Content-Disposition": `attachment; filename="${m[1]}.epub"` }) : missing();
    }
    m = path.match(new RegExp(`^/read/${DATE}/${FILE}$`));
    const file = m && await stored(env, m[1], m[2]);
    return file ? reply(file, TYPES[m[2].split(".").pop()]) : missing();
  },
};
