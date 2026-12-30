import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";
import { readFile } from "node:fs/promises";
import { clean, mark } from "./address.js";
import worker from "./worker.js";

const basic = (who) => ({ Authorization: "Basic " + Buffer.from(who).toString("base64") });
const READER = basic("reader:right words"), MAC = { Authorization: "Bearer mac-token" };
const V = "0123456789ab", DAY = "2026-12-25";
let env, writes;

class KV {
  data = new Map();
  async put(key, value, options = {}) {
    if (typeof value !== "string") value = new Uint8Array(value).slice();
    this.data.set(key, { value, ...options });
    writes.push(key);
  }
  async get(key, type) {
    const found = this.data.get(key)?.value;
    if (found === undefined) return null;
    if (type === "json") return JSON.parse(found);
    if (type === "arrayBuffer") return typeof found === "string" ? new TextEncoder().encode(found).buffer : found.buffer;
    return typeof found === "string" ? found : new TextDecoder().decode(found);
  }
  async getWithMetadata(key, type) {
    return { value: await this.get(key, type), metadata: this.data.get(key)?.metadata ?? null };
  }
  async delete(key) {
    this.data.delete(key);
  }
  async list({ prefix }) {
    const keys = [...this.data].filter(([k]) => k.startsWith(prefix)).sort()
      .map(([name, v]) => ({ name, metadata: v.metadata }));
    return { keys, list_complete: true };
  }
}

const ask = (path, headers = {}, options = {}) =>
  worker.fetch(new Request("https://daily.test.workers.dev" + path, { headers, ...options }), env);
const put = (name, body, headers = MAC) => ask(`/upload/${DAY}/${V}/${name}`, headers, { method: "PUT", body });

async function publish() {
  await put("edition.epub", "the book");
  await put("front.xhtml", "<p>front</p>");
  await put("images/a1.png", "picture");
  return put("done", "");
}

beforeEach(() => {
  writes = [];
  env = { EDITIONS: new KV(), READER_PASSWORD: "right words", UPLOAD_TOKEN: "mac-token" };
});

test("every reading page needs the password", async () => {
  await publish();
  const pages = ["/", "/opds", `/download/${DAY}.epub`, `/read/${DAY}/front.xhtml`, "/nothing"];
  const wrong = [{}, basic("reader:wrong"), basic("other:right words"), basic("reader:"), MAC,
    { Authorization: "Basic ???" }, { Authorization: "Basic" }];
  for (const page of pages) {
    for (const headers of wrong) {
      const r = await ask(page, headers);
      assert.equal(r.status, 401);
      assert.match(r.headers.get("WWW-Authenticate"), /^Basic /);
    }
    assert.equal((await ask(page, READER)).status, page === "/nothing" ? 404 : 200);
  }
});

test("nothing opens when a secret has not been set", async () => {
  await publish();
  delete env.READER_PASSWORD;
  delete env.UPLOAD_TOKEN;
  for (const who of ["reader:undefined", "reader:"]) assert.equal((await ask("/", basic(who))).status, 401);
  for (const token of ["undefined", ""])
    assert.equal((await put("front.xhtml", "x", { Authorization: `Bearer ${token}` })).status, 401);
});

test("the reading password cannot upload", async () => {
  for (const headers of [{}, READER, { Authorization: "Bearer wrong" }])
    assert.equal((await put("front.xhtml", "x", headers)).status, 401);
  assert.deepEqual(writes, []);
});

test("an edition shows only once its upload is finished", async () => {
  await put("edition.epub", "the book");
  await put("front.xhtml", "<p>front</p>");
  assert.doesNotMatch(await (await ask("/", READER)).text(), /25 December/);
  assert.doesNotMatch(await (await ask("/opds", READER)).text(), /<entry>/);
  assert.equal((await ask(`/download/${DAY}.epub`, READER)).status, 404);
  assert.equal((await ask(`/read/${DAY}/front.xhtml`, READER)).status, 404);
  assert.equal((await put("done", "")).status, 200);
  assert.match(await (await ask("/", READER)).text(), /Friday, 25 December 2026/);
  assert.match(await (await ask("/opds", READER)).text(), /href="\/download\/2026-12-25\.epub"/);
  const book = await ask(`/download/${DAY}.epub`, READER);
  assert.equal(await book.text(), "the book");
  assert.equal(book.headers.get("Content-Type"), "application/epub+zip");
  assert.match(book.headers.get("Content-Disposition"), /2026-12-25\.epub/);
});

test("a finished edition is not published without its book", async () => {
  await put("front.xhtml", "x");
  assert.equal((await put("done", "")).status, 409);
});

test("a remade edition replaces the old one in one step", async () => {
  await publish();
  await ask(`/upload/${DAY}/ffffffffffff/edition.epub`, MAC, { method: "PUT", body: "new book" });
  assert.equal(await (await ask(`/download/${DAY}.epub`, READER)).text(), "the book");
  await ask(`/upload/${DAY}/ffffffffffff/done`, MAC, { method: "PUT", body: "" });
  assert.equal(await (await ask(`/download/${DAY}.epub`, READER)).text(), "new book");
});

test("only expected names and sizes are stored", async () => {
  for (const name of ["x.js", "x.svg", "images/x.html", "a/b.xhtml", ".xhtml", "content.opf", ""])
    assert.notEqual((await put(name, "x")).status, 200, name);
  for (const path of [`/upload/2026-1-1/${V}/a.xhtml`, `/upload/${DAY}/short/a.xhtml`])
    assert.equal((await ask(path, MAC, { method: "PUT", body: "x" })).status, 404);
  assert.equal((await put("a.xhtml", new Uint8Array(24 * 1024 * 1024 + 1))).status, 413);
  assert.deepEqual(writes, []);
});

test("everything stored expires, the listing first", async () => {
  await publish();
  const lasts = (k) => env.EDITIONS.data.get(k).expirationTtl;
  const listing = writes.pop();
  assert.equal(lasts(listing), 30 * 86400);
  assert.ok(writes.every((k) => lasts(k) > 30 * 86400));
});

test("pages carry the protective headers and right types", async () => {
  await publish();
  for (const [path, type] of [["/", "text/html"], [`/read/${DAY}/front.xhtml`, "application/xhtml+xml"],
    [`/read/${DAY}/images/a1.png`, "image/png"], ["/opds", "application/atom+xml"]]) {
    const r = await ask(path, READER);
    assert.ok(r.headers.get("Content-Type").startsWith(type));
    assert.equal(r.headers.get("X-Content-Type-Options"), "nosniff");
    assert.match(r.headers.get("Content-Security-Policy"), /default-src 'self'/);
    assert.match(r.headers.get("Cache-Control"), /private/);
  }
});

test("plain http is sent to https before a password is asked for", async () => {
  const r = await worker.fetch(new Request("http://daily.test.workers.dev/opds"), env);
  assert.equal(r.status, 301);
  assert.equal(r.headers.get("Location"), "https://daily.test.workers.dev/opds");
});

test("other methods and broken addresses are refused quietly", async () => {
  await publish();
  assert.equal((await ask("/", READER, { method: "POST", body: "x" })).status, 405);
  assert.equal((await ask("/opds", READER, { method: "HEAD" })).status, 200);
  for (const p of ["/read/2026-12-25/%2e%2e/x", "/read/2026-12-25/%", "/download/2026-12-99.epub"])
    assert.equal((await ask(p, READER)).status, 404);
});

const KEY = "k".repeat(43), FEED = `/feed/${KEY}/feed.xml`, PICTURE = `/feed/${KEY}/${DAY}/images/a1.png`;
const putFeed = (body, headers = MAC) => ask("/upload/feed.xml", headers, { method: "PUT", body });

test("the private link opens the feed and its pictures without a password, and nothing else", async () => {
  env.FEED_TOKEN = KEY;
  await publish();
  assert.equal((await ask(FEED)).status, 404);
  assert.equal((await putFeed("<feed/>")).status, 200);
  const feed = await ask(FEED), picture = await ask(PICTURE);
  assert.equal(await feed.text(), "<feed/>");
  assert.match(feed.headers.get("Content-Type"), /^application\/atom\+xml/);
  assert.equal(await picture.text(), "picture");
  for (const r of [feed, picture]) {
    assert.equal(r.headers.get("Referrer-Policy"), "no-referrer");
    assert.equal(r.headers.get("X-Robots-Tag"), "noindex");
    assert.match(r.headers.get("Cache-Control"), /private/);
  }
  for (const rest of ["", "/", "/opds", `/${DAY}/front.xhtml`, `/${DAY}/edition.epub`, `/${DAY}/images/none.png`])
    assert.equal((await ask(`/feed/${KEY}${rest}`)).status, 404);
  assert.equal((await ask(`/read/${DAY}/front.xhtml`)).status, 401);
  assert.equal((await ask(FEED, {}, { method: "POST", body: "x" })).status, 405);
});

test("a wrong private link looks the same whatever it asks for, and reads nothing", async () => {
  env.FEED_TOKEN = KEY;
  await publish();
  await putFeed("<feed/>");
  let reads = 0;
  const get = env.EDITIONS.get.bind(env.EDITIONS);
  env.EDITIONS.get = (...a) => (reads++, get(...a));
  const wrong = [];
  for (const path of [FEED, PICTURE]) wrong.push(await ask(path.replace(KEY, "x".repeat(43))));
  delete env.FEED_TOKEN;
  for (const path of [FEED, FEED.replace(KEY, "undefined")]) wrong.push(await ask(path));
  assert.deepEqual(wrong.map((r) => r.status), [404, 404, 404, 404]);
  assert.equal(new Set(await Promise.all(wrong.map((r) => r.text()))).size, 1);
  assert.equal(reads, 0);
});

test("only the Mac can replace the feed", async () => {
  env.FEED_TOKEN = KEY;
  for (const headers of [{}, READER]) assert.equal((await putFeed("<bad/>", headers)).status, 401);
  assert.equal(writes.length, 0);
  await putFeed("<one/>");
  await putFeed("<two/>");
  assert.equal(await (await ask(FEED)).text(), "<two/>");
});

test("the signed-in page offers the link for RSS apps once there is one", async () => {
  assert.doesNotMatch(await (await ask("/", READER)).text(), /RSS/);
  env.FEED_TOKEN = KEY;
  assert.ok((await (await ask("/", READER)).text()).includes(`href="${FEED}"`));
  assert.ok(!(await (await ask("/")).text()).includes(KEY));
});

const SITE = "https://daily.test.workers.dev";
const post = (path, form, headers = {}) => ask(path, { ...READER, Origin: SITE, ...headers },
  { method: "POST", body: new URLSearchParams(form) });
const mac = (path, method = "GET", body, headers = {}) => ask(path, { ...MAC, ...headers }, { method, body });
const SOURCES = "articles: 10\nmax total minutes: 45\n\n# mine\nA | https://a.test/feed\nB | https://b.test/blog | only: Engineering\n";
const inbox = async () => (await mac("/upload/inbox")).json();

test("only the job can reach the queue, the sources and the inbox", async () => {
  for (const [path, method] of [["state", "GET"], ["state/2026-12-25", "PUT"], ["sources", "GET"], ["sources", "PUT"],
    ["inbox", "GET"], ["editions", "GET"], [`${DAY}/edition.epub`, "GET"]])
    for (const headers of [{}, READER])
      assert.equal((await ask(`/upload/${path}`, headers, { method, body: method === "PUT" ? "x" : undefined })).status, 401);
  assert.equal(writes.length, 0);
});

test("the queue is replaced only by a run that started from the latest one", async () => {
  assert.equal((await mac("/upload/state")).status, 404);
  assert.equal((await mac(`/upload/state/${DAY}`, "PUT", "one")).status, 428);
  assert.equal((await mac(`/upload/state/${DAY}`, "PUT", "one", { "If-Match": "none" })).status, 200);
  assert.equal((await mac(`/upload/state/${DAY}`, "PUT", "other", { "If-Match": "none" })).status, 412);
  const first = await mac("/upload/state"), tag = first.headers.get("ETag");
  assert.equal(await first.text(), "one");
  assert.equal((await mac("/upload/state/2026-12-26", "PUT", "two", { "If-Match": tag })).status, 200);
  assert.equal((await mac("/upload/state/2026-12-26", "PUT", "three", { "If-Match": tag })).status, 412);
  assert.equal(await (await mac("/upload/state")).text(), "two");
  assert.equal(await (await mac(`/upload/state/${DAY}`)).text(), "one");           // the dated copies
  assert.equal(env.EDITIONS.data.get("state").expirationTtl, undefined);
  assert.ok(env.EDITIONS.data.get(`state:${DAY}`).expirationTtl);
});

test("the job can fetch finished editions back", async () => {
  await publish();
  assert.deepEqual(await (await mac("/upload/editions")).json(), [DAY]);
  assert.equal(await (await mac(`/upload/${DAY}/edition.epub`)).text(), "the book");
  assert.equal((await mac("/upload/2026-12-01/edition.epub")).status, 404);
});

test("a saved article waits in the inbox until the job has taken it", async () => {
  const r = await post("/save", { url: "https://a.test/post?x=1&y=2" });
  assert.equal(r.status, 200);
  assert.match(await r.text(), /Saved for tomorrow/);
  const [item] = await inbox();
  assert.equal(item.url, "https://a.test/post?x=1&y=2");
  assert.ok(Math.abs(new Date(item.at) - Date.now()) < 60000);
  await post("/save", { url: "https://a.test/second" });
  assert.equal((await mac(`/upload/inbox/${item.id}`, "DELETE")).status, 200);
  assert.deepEqual((await inbox()).map((i) => i.url), ["https://a.test/second"]);
});

test("a link can fill in the save form but not save, and what it holds is shown as text", async () => {
  const r = await ask("/save?url=" + encodeURIComponent('https://a.test/"><script>x</script>'), READER);
  const text = await r.text();
  assert.equal(r.status, 200);
  assert.ok(!text.includes("<script>") && text.includes("https://a.test/&quot;&gt;&lt;script&gt;"));
  assert.equal(writes.length, 0);
  assert.equal(r.headers.get("Referrer-Policy"), "same-origin");      // or browsers would hide where a form came from
});

test("another website cannot save or change sources", async () => {
  for (const Origin of ["https://evil.test", "null", "http://daily.test.workers.dev"])
    for (const [path, form] of [["/save", { url: "https://a.test/p" }], ["/sources", { text: SOURCES }]])
      assert.equal((await post(path, form, { Origin })).status, 403);
  assert.equal((await ask("/save", { Origin: SITE }, { method: "POST", body: "url=https://a.test/p" })).status, 401);
  assert.equal(writes.length, 0);
});

test("only public web addresses can be saved", async () => {
  for (const url of ["", "nonsense", "ftp://a.test/x", "javascript:alert(1)", "http://localhost/x", "http://192.168.1.1/x",
    "http://[::1]/x", "http://printer/x", "http://nas.local/x", "https://user:pw@a.test/x", "https://a.test/" + "x".repeat(2000)])
    assert.equal((await post("/save", { url })).status, 400, url);
  assert.equal(writes.length, 0);
});

test("sources and numbers can be changed, and mistakes are refused without losing the text", async () => {
  await mac("/upload/sources", "PUT", SOURCES);
  const now = async () => (await mac("/upload/sources")).text();
  assert.match(await (await ask("/sources", READER)).text(), /name="max total minutes"[^>]*value="45"/);
  assert.equal((await post("/sources", { "max total minutes": "60", articles: "8" })).status, 200);
  assert.equal(await now(), SOURCES.replace("45", "60").replace("articles: 10", "articles: 8"));
  await post("/sources", { "max article minutes": "20" });
  assert.ok((await now()).startsWith("max article minutes: 20\narticles: 8\n"));
  const good = "C | https://c.test/feed\r\n";
  await post("/sources", { text: good });
  assert.equal(await now(), "C | https://c.test/feed\n");
  for (const text of ["D | nowhere", "D | https://d.test | only: ", "articles: 0\n" + good, "max total minutes: soon\n" + good, "# none"]) {
    const r = await post("/sources", { text });
    assert.equal(r.status, 400, text);
    assert.ok((await r.text()).includes(text.split("\n")[0].trim()));
  }
  assert.equal((await post("/sources", { articles: "31" })).status, 400);
  assert.equal(await now(), "C | https://c.test/feed\n");
});

test("before the move, the sources page says there is nothing to change yet", async () => {
  assert.equal((await ask("/sources", READER)).status, 404);
  assert.equal((await post("/sources", { articles: "5" })).status, 404);
});

test("the feed's stand-in for the key is filled in when it is read", async () => {
  env.FEED_TOKEN = KEY;
  await putFeed('<img src="https://x/feed/FEED-KEY-GOES-HERE/2026-12-25/images/a.png"/>');
  assert.equal(await (await ask(FEED)).text(), `<img src="https://x/feed/${KEY}/2026-12-25/images/a.png"/>`);
});

const SAVER = { Authorization: "Bearer save-key" }, ARTICLE = "https://a.test/post,1?x=1&y=two";
const api = (body, headers = SAVER) => ask("/api/save", headers, { method: "POST", body: typeof body === "string" ? body : JSON.stringify(body) });
const undo = (id, headers = SAVER) => ask(`/api/save/${id}`, headers, { method: "DELETE" });

test("the extension saves an article once, and can take it back until the job has it", async () => {
  env.SAVE_KEY = "save-key";
  const saved = await (await api({ url: ARTICLE })).json();
  assert.equal(saved.state, "saved");
  assert.deepEqual((await inbox()).map((i) => [i.id, i.url]), [[saved.id, ARTICLE]]);
  assert.equal((await (await api({ url: ARTICLE })).json()).state, "waiting");
  assert.equal((await inbox()).length, 1);
  assert.equal((await (await undo(saved.id)).json()).state, "undone");
  assert.deepEqual(await inbox(), []);
  const late = await undo(saved.id);
  assert.deepEqual([late.status, (await late.json()).state], [404, "taken"]);
});

test("the save key opens nothing but saving, and nothing else opens saving", async () => {
  await publish();
  for (const headers of [SAVER, {}, READER, MAC, { Authorization: "Bearer wrong" }, { Authorization: "Bearer undefined" }]) {
    if (headers !== SAVER) env.SAVE_KEY = "save-key"; else delete env.SAVE_KEY;
    for (const answer of [await api({ url: ARTICLE }, headers), await undo("x", headers), await ask("/api/save", headers)]) {
      assert.equal(answer.status, 401);
      assert.equal(answer.headers.get("WWW-Authenticate"), null);     // or browsers would ask for a password
    }
  }
  for (const path of ["/", "/opds", "/save", "/sources", "/connect", `/download/${DAY}.epub`, "/upload/inbox", "/upload/state", "/feed/save-key/feed.xml"])
    assert.ok([401, 404].includes((await ask(path, SAVER)).status), path);
  assert.deepEqual(await inbox(), []);
  assert.equal((await (await ask("/api/save", SAVER)).json()).state, "connected");
});

test("the extension's route refuses what isn't one public address, and other websites", async () => {
  env.SAVE_KEY = "save-key";
  for (const body of ["", "null", "[]", "{", { url: 5 }, {}, { url: "http://localhost/x" }, { url: "javascript:alert(1)" }]) {
    const answer = await api(body);
    assert.deepEqual([answer.status, (await answer.json()).state], [400, "invalid"], JSON.stringify(body));
  }
  assert.equal((await api({ url: ARTICLE, more: "x".repeat(9000) })).status, 413);
  const foreign = await ask("/api/save", { Origin: "https://evil.test", "Access-Control-Request-Method": "POST" }, { method: "OPTIONS" });
  assert.ok(!foreign.ok);
  for (const answer of [foreign, await api({ url: ARTICLE }, { ...SAVER, Origin: "https://evil.test" })])
    assert.equal(answer.headers.get("Access-Control-Allow-Origin"), null);
});

test("only so many saves can wait", async () => {
  env.SAVE_KEY = "save-key";
  for (let i = 0; i < 200; i++) await env.EDITIONS.put(`inbox:20261226T000000000Z-${i}`, "", { metadata: { url: `https://a.test/${i}`, at: "2026-12-26T00:00:00Z" } });
  const answer = await api({ url: ARTICLE });
  assert.deepEqual([answer.status, (await answer.json()).state], [429, "full"]);
  assert.equal((await post("/save", { url: ARTICLE })).status, 429);
  assert.equal((await inbox()).length, 200);
});

test("the signed-in page shows the save key once there is one", async () => {
  assert.equal((await ask("/connect", READER)).status, 404);
  assert.ok(!(await (await ask("/", READER)).text()).includes("/connect"));
  env.SAVE_KEY = "save-key";
  const page = await ask("/connect", READER);
  assert.match(await page.text(), /value="save-key"/);
  assert.equal(page.headers.get("Cache-Control"), "no-store");
  assert.ok((await (await ask("/", READER)).text()).includes('href="/connect"'));
  assert.equal((await ask("/connect")).status, 401);
  assert.match((await ask("/copy.js", READER)).headers.get("Content-Type"), /javascript/);
});

// ---------- saved articles ----------

const iso = (daysAhead, clock = "17:00:00.000Z") => new Date(Date.now() + daysAhead * 86400000).toISOString().slice(0, 11) + clock;
const ny = (daysAhead = 0) => new Date(Date.now() + daysAhead * 86400000).toLocaleDateString("en-CA", { timeZone: "America/New_York" });
const tell = (summary) => ask("/upload/saved", MAC, { method: "PUT", body: JSON.stringify({ day: ny(), waiting: [], failed: [], delivered: [], done: [], ...summary }) });
const view = async (headers = {}) => (await ask("/saved", { ...READER, ...headers })).text();
const tick = () => new Promise((r) => setTimeout(r, 3));           // people don't do two things in one millisecond
const removals = async () => (await ask("/upload/removals", MAC)).json();
const list = async () => (await (await ask("/api/saved", SAVER)).json()).saved;
const off = async (url, id) => ask(`/api/saved/${await mark(url)}${id ? `?id=${id}` : ""}`, SAVER, { method: "DELETE" });
const back = async (url) => (await ask(`/api/removed/${await mark(url)}`, SAVER, { method: "DELETE" })).json();
const QUEUED = { url: "https://b.test/later?a=1", title: "Later", minutes: 4, due: ny(3) };

test("the extension and the Worker have the same rules for addresses", async () => {
  assert.equal(await readFile(new URL("address.js", import.meta.url), "utf8"), await readFile(new URL("../extension/address.js", import.meta.url), "utf8"));
  for (const same of ["https://A.test/x?b=1&utm_source=q&a=%20z#part", "https://a.test/x?b=1&a=+z&fbclid=2", "https://a.test:443/x?b=1&a=+z"])
    assert.equal(clean(same), "https://a.test/x?b=1&a=+z");
  assert.notEqual(await mark("https://a.test/x?b=1"), await mark("https://a.test/x?b=2"));
});

test("the saved page needs the password, says so when it is empty, and is linked", async () => {
  assert.equal((await ask("/saved")).status, 401);
  assert.match(await view(), /Nothing is waiting[^]*listed here once/);
  for (const path of ["/", "/save"]) assert.match(await (await ask(path, READER)).text(), /href="\/saved"/);
});

test("the saved page lists the queue and the inbox together, soonest first, then the rest", async () => {
  await publish();
  await tell({ waiting: [QUEUED, { url: "https://c.test/x", due: "2020-01-01", trouble: "the site had a problem" }],
    failed: [{ url: "https://f.test/x?a=1&b=2", trouble: "the site couldn't be reached" }],
    delivered: [{ url: "https://d.test/1", title: "Old one", minutes: 2, edition: DAY }, { url: "https://d.test/2", title: "Older", edition: "2026-10-01" }] });
  await post("/save", { url: "https://e.test/new?utm_source=x" });
  await post("/save", { url: QUEUED.url });                          // waiting already, on its own day
  const text = await view(), order = ["c.test/x", "e.test/new", "Later", "Couldn't be delivered", "Already delivered", "Old one", "Older"];
  assert.deepEqual(order.map((o) => text.indexOf(o)), order.map((o) => text.indexOf(o)).sort((a, b) => a - b));
  assert.ok(order.every((o) => text.includes(o)));
  assert.match(text, /b\.test · 4 min · \w+day \d+ \w+</);
  assert.match(text, /c\.test · Tomorrow/);
  assert.match(text, /the site had a problem\. It will be tried again/);
  assert.match(text, /href="\/save\?url=https%3A%2F%2Ff\.test%2Fx%3Fa%3D1%26b%3D2">Try again/);
  assert.ok(text.includes(`<a href="/read/${DAY}/front.xhtml">Friday 25 December</a>`) && text.includes("Thursday 1 October</p>"));
  assert.equal((await inbox()).length, 1);
});

test("titles and addresses are only ever shown as text", async () => {
  env.SAVE_KEY = "save-key";
  const nasty = `</a><script>alert(1)</script>"'&`;
  await api({ url: "https://a.test/?q=\"><script>x</script>", title: nasty });
  await tell({ waiting: [{ ...QUEUED, title: nasty }], failed: [{ url: "javascript:alert(1)", title: nasty, trouble: nasty }], delivered: [{ ...QUEUED, title: nasty, edition: DAY }] });
  const text = await view();
  assert.ok(!/<script/i.test(text) && !/href="javascript/i.test(text) && !text.includes(nasty));
  assert.equal(text.split("&lt;script&gt;alert(1)").length - 1, 8);
});

test("a long title never makes a save fail", async () => {
  env.SAVE_KEY = "save-key";
  const url = "https://a.test/" + "x".repeat(880);
  for (const title of ["é\n\u0000 ".repeat(90), "😀".repeat(300), "\ud800", 5, null, { a: 1 }, undefined]) {
    env.EDITIONS = new KV();
    assert.equal((await (await api({ url, title })).json()).state, "saved");
    assert.ok(new TextEncoder().encode(JSON.stringify([...env.EDITIONS.data.values()][0].metadata)).length <= 1024);
  }
});

test("removing from the page takes an inbox save out at once and asks the job about the queue", async () => {
  await tell({ waiting: [QUEUED] });
  await post("/save", { url: ARTICLE });
  const gone = await post("/saved", { article: await mark(ARTICLE) });
  assert.deepEqual([gone.status, gone.headers.get("Location")], [303, "/saved"]);
  assert.deepEqual(await inbox(), []);
  await post("/saved", { article: await mark(QUEUED.url) });
  assert.match(await view(), /Nothing is waiting/);
  assert.deepEqual((await removals()).map((r) => r.url).sort(), [ARTICLE, QUEUED.url]);
  await tick();
  await post("/save", { url: QUEUED.url });                          // changed their mind
  assert.match(await view(), /b\.test · Tomorrow/);
  for (const article of ["", "x", "0".repeat(24)]) assert.equal((await post("/saved", { article })).status, 303);
  assert.equal((await removals()).length, 2);
});

test("what was removed stays away while Cloudflare's lists are behind", async () => {
  await post("/save", { url: ARTICLE });
  const old = await env.EDITIONS.list({ prefix: "inbox:" }), real = env.EDITIONS.list.bind(env.EDITIONS);
  env.EDITIONS.list = async (o) => o.prefix === "inbox:" ? old : o.prefix === "removal:" ? { keys: [] } : real(o);
  const cookie = (await post("/saved", { article: await mark(ARTICLE) })).headers.get("Set-Cookie");
  assert.match(cookie, /HttpOnly; Secure; SameSite=Strict/);
  assert.match(await view({ Cookie: cookie.split(";")[0] }), /Nothing is waiting/);
  await tick();
  await post("/save", { url: ARTICLE });                             // must not be taken for the old one
  env.EDITIONS.list = real;
  assert.equal((await inbox()).length, 1);
  assert.match(await view({ Cookie: cookie.split(";")[0] }), /a\.test · Tomorrow/);
});

test("a removal the job has seen is dropped, but not a newer one for the same article", async () => {
  await tell({ waiting: [QUEUED] });
  await post("/saved", { article: await mark(QUEUED.url) });
  const [first] = await removals();
  await tick();
  await post("/save", { url: QUEUED.url });
  await post("/saved", { article: await mark(QUEUED.url) });
  const [second] = await removals();
  assert.notEqual(first.id, second.id);
  await ask(`/upload/removals/${first.id}`, MAC, { method: "DELETE" });
  assert.equal((await removals()).length, 1);
  await ask(`/upload/removals/${second.id}`, MAC, { method: "DELETE" });
  assert.deepEqual(await removals(), []);
});

test("what the job has taken no longer counts, even if it is still listed", async () => {
  await post("/save", { url: ARTICLE });
  await tell({ done: [(await inbox())[0].id], delivered: [{ url: ARTICLE, title: "Done", edition: ny() }] });
  assert.match(await view(), /Nothing is waiting[^]*Done/);
});

test("the extension can tell what is on the list, and only by fingerprint", async () => {
  env.SAVE_KEY = "save-key";
  await tell({ waiting: [QUEUED], failed: [{ url: "https://f.test/x" }] });
  await api({ url: ARTICLE, title: "A title" });
  const answer = await (await ask("/api/saved", SAVER)).text();
  assert.deepEqual(JSON.parse(answer).saved, { [await mark(QUEUED.url)]: QUEUED.due, [await mark(ARTICLE)]: ny(1) });
  assert.ok(!/test|title|Later/i.test(answer));
  for (const path of ["/saved", "/upload/saved", "/upload/removals"]) assert.equal((await ask(path, SAVER)).status, 401);
  assert.equal((await post("/saved", { article: await mark(ARTICLE) }, SAVER)).status, 401);
  for (const headers of [{}, READER, MAC]) assert.equal((await ask("/api/saved", headers)).status, 401);
});

test("the extension removes and puts back, on the same day as before", async () => {
  env.SAVE_KEY = "save-key";
  await tell({ waiting: [QUEUED] });
  const { id } = await (await api({ url: ARTICLE, title: "Kept title" })).json();
  for (const [url, day] of [[QUEUED.url, QUEUED.due], [ARTICLE, ny(1)]]) {
    assert.equal((await (await off(url)).json()).state, "removed");
    assert.ok(!(await mark(url) in await list()));
    await tick();
    assert.deepEqual((({ state, day }) => ({ state, day }))(await back(url)), { state: "restored", day });
    assert.equal((await list())[await mark(url)], day);
  }
  assert.ok((await inbox()).some((i) => i.title === "Kept title" && i.id !== id));
  assert.equal((await back(ARTICLE)).state, "taken");
  await tell({});                                                    // the job had already applied the removal: still its day
  assert.equal((await list())[await mark(QUEUED.url)], QUEUED.due);
  assert.equal((await off("https://nowhere.test/")).status, 404);
});

test("a save too new to be listed can still be removed", async () => {
  env.SAVE_KEY = "save-key";
  const { id } = await (await api({ url: ARTICLE })).json(), real = env.EDITIONS.list.bind(env.EDITIONS);
  env.EDITIONS.list = async () => ({ keys: [] });
  assert.equal((await off(ARTICLE)).status, 404);
  assert.equal((await off("https://other.test/", id)).status, 404);
  assert.equal((await off(ARTICLE, id)).status, 200);
  env.EDITIONS.list = real;
  assert.deepEqual(await list(), {});
});

test("another website cannot remove an article", async () => {
  await post("/save", { url: ARTICLE });
  assert.equal((await post("/saved", { article: await mark(ARTICLE) }, { ...READER, Origin: "https://evil.test" })).status, 403);
  assert.equal((await inbox()).length, 1);
});

// ---------- the morning timer ----------

const clockTick = (time) => worker.scheduled({ scheduledTime: Date.parse(time) }, env);

/** Stands in for GitHub. Returns the requests it gets. */
function github(t, answer = () => new Response(null, { status: 204 })) {
  const calls = [];
  t.mock.method(globalThis, "fetch", async (url, options) => {
    calls.push({ url, ...options, body: JSON.parse(options.body) });
    return answer();
  });
  return calls;
}
const front = async () => (await ask("/", READER)).text();

test("the timer starts the job on main once, at 4:17 in New York", async (t) => {
  const calls = github(t);
  env.GITHUB_JOB_KEY = "secret-key\n";
  for (const time of ["08:17", "08:42"]) await clockTick(`2026-12-31T${time}:00Z`);
  assert.equal(calls.length, 0);
  await clockTick("2026-12-31T09:17:00Z");
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, "https://api.github.com/repos/prabhumarappan/no-doomscroll/actions/workflows/edition.yml/dispatches");
  assert.deepEqual(calls[0].body, { ref: "main", inputs: { task: "make" } });
  assert.equal(calls[0].headers.Authorization, "Bearer secret-key");
  assert.ok(calls[0].headers["User-Agent"]);
  assert.doesNotMatch(await front(), /timer/);
});

test("every day of two years has one first try at 4:17 and one second try at 4:42, clock changes included", async (t) => {
  const calls = github(t);
  env.GITHUB_JOB_KEY = "secret-key";
  const clock = new Intl.DateTimeFormat("en-GB", { timeZone: "America/New_York", dateStyle: "short", timeStyle: "short" });
  const seen = [];
  for (let day = Date.parse("2026-01-01T00:00Z"); day < Date.parse("2028-01-01T00:00Z"); day += 86400000)
    for (const minutes of [497, 522, 557, 582]) {                   // 8:17, 8:42, 9:17 and 9:42
      const before = calls.length;
      await worker.scheduled({ scheduledTime: day + minutes * 60000 }, env);
      if (calls.length > before) seen.push(clock.format(day + minutes * 60000));
    }
  assert.equal(seen.length, 2 * 730);
  assert.equal(new Set(seen).size, seen.length);
  assert.ok(seen.every((time, n) => time.endsWith(n % 2 ? "04:42" : "04:17")));
  for (const day of ["08/03/2026", "01/11/2026", "14/03/2027", "07/11/2027"]) assert.ok(seen.includes(`${day}, 04:17`));
});

test("neither try starts the job when today's edition is there", async (t) => {
  const calls = github(t);
  env.GITHUB_JOB_KEY = "secret-key";
  await publish();
  await clockTick(`${DAY}T09:17:00Z`);
  await clockTick(`${DAY}T09:42:00Z`);
  assert.equal(calls.length, 0);
  await clockTick("2026-12-26T09:42:00Z");                              // yesterday's doesn't count
  assert.equal(calls.length, 1);
});

test("without a key nothing is sent, the front page says so, and the rest works", async (t) => {
  const calls = github(t);
  await publish();
  await clockTick("2026-12-31T09:17:00Z");
  assert.equal(calls.length, 0);
  assert.match(await front(), /timer has no GitHub key/);
  assert.match(await front(), /25 December 2026/);
  assert.doesNotMatch(await (await ask("/")).text(), /timer/);
});

test("a refused key is noted until a new one is set, and is never shown or kept", async (t) => {
  let status = 401;
  github(t, () => new Response("{}", { status }));
  for (status of [401, 403, 404]) {
    env.GITHUB_JOB_KEY = "secret-key";
    await clockTick("2026-12-31T09:17:00Z");
    assert.match(await front(), /GitHub refused the morning timer/);
  }
  assert.ok(![...env.EDITIONS.data.values()].some(({ value }) => String(value).includes("secret-key")));
  assert.ok(!(await front()).includes("secret-key"));
  env.GITHUB_JOB_KEY = "another-key";
  assert.doesNotMatch(await front(), /timer/);
});

test("trouble at GitHub or on the way there never throws, and goes once a start works", async (t) => {
  let answer = () => new Response("", { status: 503 });
  github(t, () => answer());
  env.GITHUB_JOB_KEY = "secret-key";
  await clockTick("2026-12-31T09:17:00Z");
  assert.match(await front(), /couldn't start the last edition/);
  answer = () => { throw new TypeError("no network"); };
  await clockTick("2026-12-31T09:17:00Z");
  assert.match(await front(), /couldn't start the last edition/);
  answer = () => new Response(null, { status: 204 });
  await clockTick("2026-12-31T09:42:00Z");
  assert.doesNotMatch(await front(), /timer/);
});

test("a key about to expire is noted two weeks ahead", async (t) => {
  let days = 0;
  const date = () => new Date(Date.now() + days * 86400000).toISOString().slice(0, 10);
  github(t, () => new Response(null, { status: 204, headers: { "github-authentication-token-expiration": `${date()} 12:00:00 UTC` } }));
  env.GITHUB_JOB_KEY = "secret-key";
  for (const [ahead, note] of [[60, null], [10, /key expires on/], [-1, /has expired/]]) {
    days = ahead;
    await clockTick("2026-12-31T09:17:00Z");
    if (note) assert.match(await front(), note);
    else assert.doesNotMatch(await front(), /timer/);
  }
});

test("the key can be tried with a rehearsal, by the job's own token only", async (t) => {
  const calls = github(t);
  const go = (headers) => ask("/upload/rehearsal", headers, { method: "POST" });
  for (const headers of [{}, READER]) assert.equal((await go(headers)).status, 401);
  assert.deepEqual([(await go(MAC)).status, calls.length], [502, 0]);
  env.GITHUB_JOB_KEY = "secret-key";
  const r = await go(MAC);
  assert.deepEqual([r.status, await r.json()], [200, { trouble: null, status: 204, ends: null }]);
  assert.deepEqual(calls.map((c) => c.body.inputs.task), ["rehearse"]);
});
