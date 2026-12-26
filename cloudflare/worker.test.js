import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";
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
