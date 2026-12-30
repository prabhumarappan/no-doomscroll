import base64, datetime as dt, io, json, plistlib, re, stat, subprocess, sys, threading, urllib.error, urllib.parse, urllib.request, zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path

import lxml.html
import pytest
from lxml import etree
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import edition as ed

DAY = dt.date(2026, 12, 25)
NEXT = DAY + dt.timedelta(days=1)
PROSE = "<p>" + "Plain readable words, in a sentence that goes on. " * 12 + "</p>"


def picture(mode="RGB", size=(300, 200)):
    out = io.BytesIO()
    Image.new(mode, size).save(out, "PNG")
    return out.getvalue()


def post(title, extra=""):
    return (f"<html><head><title>{title}</title><script>bad()</script></head><body><nav>Menu</nav><article>"
            f"<h1>{title}</h1>{PROSE * 3}{extra}</article></body></html>").encode()


XKCD = b"""<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"><title>x</title><entry><title>Comic</title>
<link href="https://comic.test/1/"/><updated>2026-12-24T00:00:00Z</updated><summary type="html">
&lt;img src="https://comic.test/a.png" title="the hidden joke" alt="x"/&gt;</summary></entry></feed>"""
RSS = "<rss version='2.0'><channel><title>f</title>" + "".join(
    f"<item><title>Feed post {n}</title><link>https://feed.test/2026/{n}/?utm_source=rss</link>"
    f"<pubDate>Thu, {n:02d} Dec 2026 00:00:00 GMT</pubDate></item>" for n in range(1, 9)) + "</channel></rss>"
INDEX = """<html><body><a href="/blog/core-platform/">Category</a><a href="/blog/back-to-the-monolith">Back</a>
<a href="/blog/back-to-the-monolith?lang=es">Back es</a><a href="/careers/come-work-with-us">Jobs</a></body></html>"""
WEB = {
    "https://comic.test/atom.xml": XKCD, "https://comic.test/a.png": picture("L"),
    "https://feed.test/feed": RSS.encode(), "https://index.test/blog": INDEX.encode(),
    "https://index.test/blog/back-to-the-monolith": post("Monolith & more", '<img src="/pic.png" onerror="x()">'
        '<img src="/gone.png"><pre><code>a &lt; b</code></pre><a href="javascript:alert(1)">link</a>'),
    "https://index.test/pic.png": picture(),
    "https://once.test/wrong,/post.html": post("I am often wrong"),
    **{f"https://feed.test/2026/{n}/": post(f"Feed post {n}") for n in range(1, 9)},
}


def get(url):
    if url not in WEB:
        raise OSError(f"404 {url}")
    return url, WEB[url]


@pytest.fixture(autouse=True)
def place(tmp_path, monkeypatch):
    monkeypatch.setattr(ed, "DATA", tmp_path / "data")
    monkeypatch.setattr(ed, "SOURCES", tmp_path / "sources.txt")
    monkeypatch.setattr(ed, "PAUSE", 0, raising=False)
    monkeypatch.setattr(ed, "MIN_WORDS", 0)              # the made-up posts here are short
    ed.SOURCES.write_text("articles: 5\nComic | https://comic.test/atom.xml | feed\nFeed | https://feed.test/feed\n"
                          "Index | https://index.test/blog\nBroken | https://down.test/feed\n")


def read(path):
    z = zipfile.ZipFile(path)
    return z, {n: z.read(n) for n in z.namelist()}


def test_edition_is_valid_finite_and_mixed():
    path = ed.build(DAY, get)
    assert path.name == "2026-12-25.epub"
    z, files = read(path)
    assert z.infolist()[0].filename == "mimetype" and z.infolist()[0].compress_type == zipfile.ZIP_STORED
    for name, data in files.items():
        if name.endswith((".xhtml", ".opf", ".ncx", ".xml")):
            etree.fromstring(data)
    assert len([n for n in files if "/article" in n]) == 5
    front = files["OEBPS/front.xhtml"].decode()
    assert "Comic" in front and "Monolith &amp; more" in front and "Broken" in front
    assert "core-platform" not in front
    everything = b"".join(v for k, v in files.items() if "/article" in k).decode()
    assert "the hidden joke" in everything and "a &lt; b" in everything
    for bad in ("bad()", "onerror", "javascript:", "gone.png", "Menu"):
        assert bad not in everything
    opf = files["OEBPS/content.opf"].decode()
    for name in files:
        if name.startswith("OEBPS/images/"):
            assert name[6:] in opf


def test_no_repeats_and_same_edition_is_kept():
    first = ed.build(DAY, get)
    before = first.read_bytes()
    assert ed.build(DAY, get).read_bytes() == before
    second = read(ed.build(NEXT, get))[1]["OEBPS/front.xhtml"].decode()
    front = read(first)[1]["OEBPS/front.xhtml"].decode()
    for n in range(1, 9):
        assert not (f"Feed post {n}<" in second and f"Feed post {n}<" in front)


def test_saved_article_arrives_next_day_once():
    assert ed.save("https://once.test/wrong,/post.html?utm_source=x", DAY)
    assert not ed.save("https://once.test/wrong,/post.html", DAY)
    has = lambda p: "I am often wrong" in read(p)[1]["OEBPS/front.xhtml"].decode()
    assert not has(ed.build(DAY, get))
    z, files = read(ed.build(NEXT, get))
    assert b"I am often wrong" in files["OEBPS/article1.xhtml"]
    ed.SOURCES.write_text("Feed | https://feed.test/feed\n")
    later = ed.build(NEXT + dt.timedelta(days=1), get)
    assert later is None or not has(later)


def test_unreadable_saved_article_is_reported_then_dropped():
    ed.save("https://gone.test/a", DAY)
    for i in range(1, 5):
        ed.build(DAY + dt.timedelta(days=i), get)
    assert ed.db().execute("select tries from items where url like '%gone%'").fetchone()[0] == ed.MAX_TRIES


def test_front_page_order_is_newest_first():
    page = b"<a href='/blog/the-newest-post-here'>N</a><a href='/blog/a-much-older-post'>O</a>"
    source = {"name": "Index", "url": "https://order.test/blog", "feed_only": False}
    con = ed.db()
    ed.refresh(con, [source], lambda url: (url, page))
    assert "newest" in next(ed.candidates(con, [source]))["url"]


def test_wrapped_headings_code_and_pictures_survive():
    sections = "".join(
        f'<section><header class="chapterHeader"><p>{n}</p><h2 class="chapterHeading">Part {n}</h2></header>{PROSE * 2}'
        f'<div class="grid"><div class="snippet"><button>Copy</button><pre><code>run {n}</code></pre></div></div>'
        f'<div class="grid"><div class="media"><img src="/pic{n}.png"></div></div>'
        f'<p>Before<sup><a href="#n"><span class="x_visuallyHidden">screen reader only</span></a></sup> after.</p>'
        f'</section>' for n in (1, 2, 3))
    raw = (f'<html><head><meta property="og:title" content="My title | Site"/><meta property="og:site_name" content="Site"/>'
           f'</head><body><header><nav>Menu</nav></header><div class="post"><h1>My title</h1>{sections}</div></body></html>')
    web = lambda url: (url, picture() if url.endswith(".png") else raw.encode())
    item = {"url": "https://wrap.test/a", "title": "", "source": "Saved by you", "body": "", "feed_only": 0, "published": None}
    a = ed.load_article(item, web)
    out = etree.tostring(a["body"], encoding="unicode")
    for n in (1, 2, 3):
        assert f"Part {n}</h2>" in out and f"run {n}</code>" in out
    assert out.count("<img") == 3
    assert a["title"] == "My title" and "My title" not in out
    assert "screen reader only" not in out and "Menu" not in out and "Copy" not in out


def test_code_and_pictures_between_text_blocks_survive_in_order():
    block = lambda inner: f'<div class="col"><div class="blog-text"><div class="text"><span>{inner}</span></div></div></div>'
    parts = "".join(block(PROSE * 3 + f"<p>Text {n}</p>") + f'<div class="col"><div><pre>code {n}</pre></div></div>'
                    f'<div class="col"><div><table><tr><td>cell {n}</td><td>a table with a few more words in it</td></tr></table></div></div>'
                    f'<div class="col"><div><img src="/a{n}.png" alt="A{n}"></div></div>'
                    f'<div class="col"><div><img src="/b{n}.png" alt="B{n}"></div></div>' for n in (1, 2, 3))
    raw = f'<html><head><title>T</title></head><body><div class="grid">{parts}</div></body></html>'.encode()
    web = lambda url: (url, picture() if url.endswith(".png") else raw)
    item = {"url": "https://split.test/a", "title": "", "source": "s", "body": "", "feed_only": 0, "published": None}
    out = etree.tostring(ed.load_article(item, web)["body"], encoding="unicode")
    where = [out.find(x) for n in (1, 2, 3) for x in (f"Text {n}<", f"code {n}<", f"cell {n}<", f'alt="A{n}"', f'alt="B{n}"')]
    assert -1 not in where and where == sorted(where)


def test_no_paragraphs_are_lost_when_text_is_split_into_uneven_blocks():
    words = lambda tag: f"<p>{tag} " + "is a sentence with several plain words in it. " * 5 + "</p>"
    blocks = "".join(f'<div class="col"><div class="t"><span>{"".join(words(f"b{i}x{j}") for j in range(size))}</span></div></div>'
                     f'<div class="col"><h2>Head {i}</h2></div>' for i, size in enumerate((1, 9, 1, 2, 1, 1, 2)))
    raw = (f'<html><head><title>T</title></head><body><nav>{words("menu")}</nav><div><div class="grid">{blocks}</div></div>'
           f'<footer>{words("legal")}</footer></body></html>').encode()
    item = {"url": "https://uneven.test/a", "title": "", "source": "s", "body": "", "feed_only": 0, "published": None}
    out = ed.load_article(item, lambda url: (url, raw))["body"].text_content()
    assert all(f"b{i}x0" in out and f"Head {i}" in out for i in range(7))
    assert "menu" not in out and "legal" not in out


def test_private_addresses_are_refused():
    for url in ("http://127.0.0.1/", "http://192.168.1.1/", "http://[::1]/", "file:///etc/passwd"):
        with pytest.raises(ValueError):
            ed.check_public(url)


def test_edition_missed_during_sleep_is_built_on_waking(monkeypatch):
    built = []
    monkeypatch.setattr(ed, "build", built.append)
    monkeypatch.setattr(ed, "online", lambda: True)
    at = lambda day, h, m=0: dt.datetime.combine(day, dt.time(h, m))
    last = ed.build_if_due(at(DAY, 5, 29), None)
    assert built == [] and last is None
    last = ed.build_if_due(at(DAY, 14, 10), last)          # asleep from 5:29 to 14:10
    assert built == [DAY]
    last = ed.build_if_due(at(DAY, 14, 11), last)
    assert built == [DAY]
    last = ed.build_if_due(at(NEXT, 0, 5), last)           # not before the next morning
    assert built == [DAY]
    ed.build_if_due(at(NEXT, 5, 30), last)
    assert built == [DAY, NEXT]


def test_waking_before_the_network_is_back_waits_and_costs_no_tries(monkeypatch):
    built, up = [], []
    monkeypatch.setattr(ed, "build", built.append)
    monkeypatch.setattr(ed, "online", lambda: bool(up))
    now = dt.datetime.combine(DAY, dt.time(7))
    assert ed.build_if_due(now, None) is None and built == []
    up.append(1)
    ed.build_if_due(now + dt.timedelta(minutes=1), None)   # tried again a minute later, not half an hour
    assert built == [DAY]


def test_password_is_made_once_and_only_you_can_read_it():
    first = ed.password()
    path = ed.DATA / "password.txt"
    assert len(first) >= 12 and ed.password() == first == path.read_text().strip()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.parametrize("client, host, sent, ok", [
    ("127.0.0.1", "localhost:8321", None, True),
    ("127.0.0.1", "127.0.0.1:8321", None, True),
    ("127.0.0.1", "evil.test:8321", None, False),          # a website whose name was pointed at this computer
    ("127.0.0.1", None, None, False),
    ("192.168.1.9", "192.168.1.2:8321", None, False),
    ("192.168.1.9", "localhost", None, False),
    ("192.168.1.9", "192.168.1.2:8321", "reader:secret", True),
    ("192.168.1.9", "192.168.1.2:8321", "reader:wrong", False),
    ("192.168.1.9", "192.168.1.2:8321", "other:secret", False),
    ("192.168.1.9", "192.168.1.2:8321", "reader:sécret", False),
])
def test_who_may_read_without_or_with_the_password(client, host, sent, ok):
    header = sent and "Basic " + base64.b64encode(sent.encode()).decode()
    assert ed.may_enter(client, host, header, "secret") is ok


def test_malformed_password_headers_are_refused():
    for header in ("", "Basic", "Basic ???", "Bearer secret", "Basic " + base64.b64encode(b"\xff\xfe").decode()):
        assert ed.may_enter("192.168.1.9", "x", header, "secret") is False


def test_every_page_asks_other_devices_for_the_password():
    ed.build(DAY, get)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), ed.Handler)
    srv.password = "secret"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    def status(path, data=None, method=None, **headers):
        req = urllib.request.Request(f"http://127.0.0.1:{srv.server_port}{path}", data, {"Host": "mac.local", **headers}, method=method)
        try:
            return opener.open(req).status, None
        except urllib.error.HTTPError as e:
            return e.code, e.headers["WWW-Authenticate"]
    before = ed.SOURCES.read_text()
    pages = ["/", "/opds", "/save", "/sources", "/download/2026-12-25.epub", "/read/2026-12-25/front.xhtml", "/nothing"]
    asked = [status(p) for p in pages] + [status("/opds", method="HEAD"), status("/save", b"url=https://a.test/b"),
                                          status("/sources", b"articles=7")]
    assert {code for code, _ in asked} == {401} and all(how.startswith("Basic ") for _, how in asked)
    assert ed.SOURCES.read_text() == before
    key = {"Authorization": "Basic " + base64.b64encode(b"reader:secret").decode()}
    assert [status(p, **key)[0] for p in pages] == [200] * 6 + [404]
    assert status("/sources", b"articles=7", **key)[0] == 200
    assert status("/sources", b"articles=8", Origin="https://evil.test", **key)[0] == 403
    srv.shutdown()


def articles_in(path):
    """Each article's page, without the link to the next one, by title."""
    out = {}
    for name, data in read(path)[1].items():
        if "/article" in name:
            text = data.decode()
            out[text.split("<h1>")[1].split("</h1>")[0]] = text.rsplit("<hr/>", 1)[0]
    return out


def test_removing_an_article_leaves_the_others_as_they_were():
    path = ed.build(DAY, get)
    before, listed, files = articles_in(path), titles(path), read(path)[1]
    assert ed.remove("https://index.test/blog/back-to-the-monolith?utm_source=x", DAY) == "Monolith & more"
    after, now = articles_in(path), read(path)[1]
    del before["Monolith &amp; more"]
    listed.remove("Monolith & more")
    assert after == before and titles(path) == listed
    pages = sorted(n for n in now if "/article" in n)
    assert pages == [f"OEBPS/article{n}.xhtml" for n in range(1, 5)]
    for n in range(1, 4):
        assert f'href="article{n + 1}.xhtml">Next: {listed[n]}<' in now[f"OEBPS/article{n}.xhtml"].decode()
    assert "That's everything" in now["OEBPS/article4.xhtml"].decode()
    pictures = lambda f: {n for n in f if "/images/" in n}
    assert len(pictures(files)) == 2 and len(pictures(now)) == 1    # only the comic's picture is left
    assert b"Monolith" not in b"".join(now.values()) and "Broken" in front(path)


def test_a_removed_article_stays_away_until_saved_again():
    url = "https://index.test/blog/back-to-the-monolith"
    ed.build(DAY, get)
    ed.remove(url, DAY)
    assert "Monolith" not in "".join(titles(ed.build(DAY, get, force=True)) + titles(ed.build(NEXT, get)))
    assert ed.save(url, NEXT)
    assert "Monolith & more" in titles(ed.build(NEXT + dt.timedelta(days=1), get))


def test_removing_does_not_push_its_source_to_the_back():
    con = ed.db()
    for url, source, edition in (("a", "A", "removed"), ("b", "A", None), ("c", "B", "2026-12-24"), ("d", "B", None)):
        con.execute("insert into items(url, source, edition, first_seen) values(?,?,?,1)", (url, source, edition))
    assert next(ed.candidates(con, [{"name": "B"}, {"name": "A"}]))["source"] == "A"


def test_remove_refuses_what_is_not_there():
    ed.build(DAY, get)
    with pytest.raises(ValueError, match="not in"):
        ed.remove("https://index.test/other", DAY)
    with pytest.raises(ValueError, match="no edition"):
        ed.remove("https://index.test/other", NEXT)


def long_site(name, *minutes):
    """A blog whose posts take the given numbers of minutes to read, newest first."""
    web = {f"https://{name}.test/blog/post-number-{n}": post(f"{name} {n}", "<p>" + "word " * 230 * (m - 1) + "</p>")
           for n, m in enumerate(minutes, 1)}
    web[f"https://{name}.test/blog"] = "".join(f"<a href='{u}'>x</a>" for u in web).encode()
    return web


def built(day, web):
    asked = []
    def grab(url):
        asked.append(url)
        if url not in web:
            raise OSError(f"404 {url}")
        return url, web[url]
    path = ed.build(day, grab)
    return titles(path) if path else [], asked


A, B = "a | https://a.test/blog\n", "b | https://b.test/blog\n"


def test_long_articles_are_passed_over_quietly_and_not_fetched_again():
    web = long_site("a", 20, 5, 25, 5)
    ed.SOURCES.write_text("max article minutes: 15\n" + A)
    names, _ = built(DAY, web)
    assert names == ["a 2", "a 4"] and "Not in this edition" not in front(ed.DATA / "editions/2026-12-25.epub")
    web |= long_site("b", 3)
    ed.SOURCES.write_text("max article minutes: 15\n" + A + B)
    names, asked = built(NEXT, web)
    assert names == ["b 1"] and not [u for u in asked if "a.test/blog/" in u]
    ed.SOURCES.write_text("max article minutes: 22\n" + A)            # a higher limit lets them in
    assert built(NEXT + dt.timedelta(days=1), web)[0] == ["a 1"]


def test_new_articles_stop_at_the_minutes_and_the_rest_wait():
    web = long_site("a", 10, 10, 10, 10, 10, 10) | long_site("b", 8, 8, 2)
    ed.SOURCES.write_text("max total minutes: 30\n" + A + B)
    names, asked = built(DAY, web)
    assert names == ["a 1", "b 1", "a 2"]                  # 28 minutes; b 2 doesn't fit, and a 3 doesn't either
    assert len([u for u in asked if "/post-" in u]) == 5    # one look at each blog's next post, not at everything
    assert built(NEXT, web)[0] == ["a 3", "b 2", "a 4", "b 3"]


def test_saved_articles_are_always_included_and_count_towards_the_minutes():
    web = long_site("a", 5, 5, 5) | long_site("b", 40)
    ed.SOURCES.write_text("max total minutes: 30\nmax article minutes: 15\n" + A)
    ed.save("https://b.test/blog/post-number-1", DAY)
    assert built(NEXT, web)[0] == ["b 1"]


def test_saved_articles_over_the_minutes_still_leave_room_for_a_comic():
    ed.save("https://b.test/blog/post-number-1", DAY)
    ed.SOURCES.write_text("Comic | https://comic.test/atom.xml | feed\n" + A)
    web = long_site("a", 5) | long_site("b", 40) | {u: v for u, v in WEB.items() if "comic" in u}
    assert built(NEXT, web)[0] == ["b 1", "Comic"]


def test_zero_means_no_limit():
    ed.SOURCES.write_text("max article minutes: 0\nmax total minutes: 0\n" + A)
    assert built(DAY, long_site("a", 60, 60))[0] == ["a 1", "a 2"]


def test_limits_have_defaults_and_bad_ones_are_refused():
    assert ed.settings(A) == {"articles": 10, "max article minutes": 15, "max total minutes": 45}
    assert ed.settings("Max Total Minutes: 0\n" + A)["max total minutes"] == 0
    for line in ("max total minutes: soon", "max article minutes: -5", "max article minutes:", "max total minutes: 1000"):
        with pytest.raises(ValueError, match=line.split(":")[0]):
            ed.settings(line + "\n" + A)


def test_a_build_looks_at_a_limited_number_of_posts(monkeypatch):
    monkeypatch.setattr(ed, "MOST_TRIED", 3)
    ed.SOURCES.write_text(A)
    web = long_site("a", 20, 20, 20, 20, 5)
    names, asked = built(DAY, web)
    assert names == [] and len([u for u in asked if "/post-" in u]) == 3
    assert built(NEXT, web)[0] == ["a 5"]                  # the next build carries on from there


def test_front_page_shows_the_total_and_removing_updates_it():
    ed.SOURCES.write_text(A)
    built(DAY, long_site("a", 5, 7))
    path = ed.DATA / "editions/2026-12-25.epub"
    assert "2 articles, about 12 min" in front(path)
    ed.remove("https://a.test/blog/post-number-1", DAY)
    assert "1 article, about 7 min" in front(path)


class Cloud:
    """Stands in for the Worker: keeps what is sent, and fails once it has taken `room` files."""
    def __init__(self, room=10_000):
        self.got, self.room, self.agents = [], room, set()
        cloud = self
        class Take(ed.BaseHTTPRequestHandler):
            def do_PUT(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                cloud.agents.add(self.headers["User-Agent"])
                ok = len(cloud.got) < cloud.room and self.headers["Authorization"] == f"Bearer {ed.upload_token()}"
                if ok:
                    cloud.got.append((self.path, body))
                self.send_response(200 if ok else 500)
                self.end_headers()
            def log_message(self, *a):
                pass
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), Take)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        ed.DATA.mkdir(parents=True, exist_ok=True)
        (ed.DATA / "cloudflare-url.txt").write_text(f"http://127.0.0.1:{self.srv.server_port}/\n")

    def names(self):
        return [path.split("/", 4)[4] for path, _ in self.got]


def test_upload_sends_the_book_and_its_pages_with_the_listing_last():
    path, cloud = ed.build(DAY, get), Cloud()
    assert ed.upload() == ["2026-12-25"]
    names, files = cloud.names(), read(path)[1]
    assert names[0] == "edition.epub" and cloud.got[0][1] == path.read_bytes() and names[-1] == "done"
    pages = {n[6:]: v for n, v in files.items() if n.startswith("OEBPS/") and n.endswith((".xhtml", ".css", ".png", ".jpg"))}
    assert dict(zip(names[1:-1], (body for _, body in cloud.got[1:-1]))) == pages
    assert not any("Python-urllib" in a for a in cloud.agents)      # Cloudflare turns that name away
    count = len(cloud.got)
    assert ed.upload() == [] and len(cloud.got) == count


def test_interrupted_upload_carries_on_where_it_stopped():
    ed.build(DAY, get)
    cloud = Cloud(room=3)
    with pytest.raises(OSError):
        ed.upload()
    assert len(cloud.got) == 3 and "done" not in cloud.names()
    cloud.room = 10_000
    assert ed.upload() == ["2026-12-25"]
    assert len(set(cloud.names())) == len(cloud.names()) and cloud.names()[-1] == "done"


def test_a_remade_edition_is_uploaded_again():
    ed.build(DAY, get)
    cloud = Cloud()
    ed.upload()
    ed.SOURCES.write_text("Feed | https://feed.test/feed\n")
    ed.build(DAY, get, force=True)
    assert ed.upload() == ["2026-12-25"]
    assert len({p.split("/")[3] for p, _ in cloud.got}) == 2


def test_upload_is_retried_every_ten_minutes_and_never_raises(capsys):
    ed.build(DAY, get)
    now = dt.datetime.combine(DAY, dt.time(6))
    assert ed.upload_if_due(now, None) is None             # Cloudflare not set up
    cloud = Cloud(room=0)
    last = ed.upload_if_due(now, None)
    assert last == now
    cloud.room = 10_000
    last = ed.upload_if_due(now + dt.timedelta(minutes=9), last)
    assert cloud.got == []
    last = ed.upload_if_due(now + dt.timedelta(minutes=10), last)
    assert cloud.names()[-1] == "done"
    assert ed.upload_token() not in "".join(capsys.readouterr())
    ed.build(NEXT, get)                                    # a new edition doesn't wait for the ten minutes
    ed.upload_if_due(now + dt.timedelta(minutes=11), last)
    assert cloud.got[-1][0].startswith("/upload/2026-12-26/")


def test_upload_refuses_an_unencrypted_address():
    ed.build(DAY, get)
    (ed.DATA / "cloudflare-url.txt").write_text("http://daily.example.workers.dev")
    with pytest.raises(ValueError, match="https"):
        ed.upload()


def test_cloudflare_secrets_are_long_private_and_kept():
    words = ed.reader_password()
    assert len(words.split("-")) == 3 and ed.reader_password() == words and words == words.lower()
    assert len(ed.upload_token()) >= 32 and ed.upload_token() == ed.upload_token() != words
    for name in ("cloudflare-password.txt", "cloudflare-upload-token.txt"):
        assert stat.S_IMODE((ed.DATA / name).stat().st_mode) == 0o600


def test_install_and_uninstall(tmp_path, monkeypatch):
    calls = []
    class Done:
        returncode, stderr = 0, ""
    monkeypatch.setattr(ed.subprocess, "run", lambda args, **k: calls.append(args) or Done)
    monkeypatch.setattr(ed, "AGENT_FILE", tmp_path / "LaunchAgents" / "local.test.plist")
    ed.install()
    job = plistlib.loads(ed.AGENT_FILE.read_bytes())
    assert job["ProgramArguments"][1:] == [str(ed.ROOT / "edition.py"), "serve", "--lan"]
    assert job["RunAtLoad"] and job["KeepAlive"] and str(ed.DATA) in job["StandardErrorPath"]
    assert calls[-1][:2] == ["launchctl", "bootstrap"]
    ed.uninstall()
    assert not ed.AGENT_FILE.exists() and calls[-1][:2] == ["launchctl", "bootout"]


def count_new(path):
    return len([n for n in read(path)[1] if "/article" in n])


def test_article_number_default_changed_and_invalid():
    sources = ed.SOURCES.read_text().split("\n", 1)[1]
    assert ed.settings(sources)["articles"] == 10
    ed.SOURCES.write_text(sources)
    assert count_new(ed.build(DAY, get)) == 10             # 1 comic + 8 feed posts + 1 from the front page
    ed.SOURCES.write_text("articles: 3\n" + sources)
    assert count_new(ed.build(DAY, get)) == 10             # an edition already made is kept
    assert count_new(ed.build(DAY, get, force=True)) == 3
    ed.save("https://once.test/wrong,/post.html", DAY)
    assert count_new(ed.build(DAY, get, force=True, include_today=True)) == 4       # saved ones are extra
    for bad in ("0", "31", "-1", "2.5", "ten", ""):
        with pytest.raises(ValueError, match="1 to 30"):
            ed.settings(f"articles: {bad}\n{sources}")["articles"]
    assert [ed.settings(f"articles: {n}")["articles"] for n in (1, 30)] == [1, 30]


INTRO = "<p>" + "A long introduction under the title. " * 10 + "</p><nav><a href='/s'>Sharing</a></nav>"


def tagged(title, *labels, related=("Engineering & Product",), header="header"):
    """A post laid out like Shepherd's: its own labels beside the title, other posts' labels on cards further down."""
    tags = lambda names: "".join(f'<div class="tag"><div>{n.replace("&", "&amp;")}</div><div>,</div></div>' for n in names)
    return (f"<html><head><title>{title}</title></head><body><nav><a href='/e'>Engineering &amp; Product</a></nav><article>"
            f"<{header}><div>{tags(labels)}</div><h1>{title}</h1>{INTRO if header == 'header' else ''}</{header}><div>{PROSE * 3}</div>"
            f"<div class='card'>{tags(related)}<div>Another post</div></div></article></body></html>").encode()


ONLY = "Tagged | https://tag.test/blog | only: Engineering & Product\n"


def tag_site(**posts):
    """A blog whose posts are given as slug=labels, and a list of the addresses fetched from it."""
    web = {f"https://tag.test/blog/{slug.replace('_', '-')}": tagged(slug, *labels) for slug, labels in posts.items()}
    web["https://tag.test/blog"] = "".join(f"<a href='{u}'>x</a>" for u in web).encode()
    asked = []

    def grab(url):
        asked.append(url)
        if url not in web:
            raise OSError(f"404 {url}")
        return url, web[url]
    return web, asked, grab


def titles(path):
    return [a.text for a in etree.fromstring(read(path)[1]["OEBPS/nav.xhtml"]).iter("{*}a")]


def front(path):
    return read(path)[1]["OEBPS/front.xhtml"].decode()


def test_only_option_is_read_from_the_source_line():
    a, b = ed.parse_sources(ONLY + "Feed | https://feed.test/feed\n")
    assert a["only"] == "Engineering & Product" and b["only"] is None
    with pytest.raises(ValueError, match="only"):
        ed.parse_sources("Tagged | https://tag.test/blog | only:\n")


@pytest.mark.parametrize("header", ["header", "div"])
def test_label_counts_only_beside_the_posts_own_title(header):
    has = lambda *labels, only="Engineering & Product": ed.has_label(tagged("My post", *labels, header=header), only)
    assert has("Engineering & Product")
    assert has("Company Announcements", "Engineering & Product")
    assert has("Engineering & Product", only="engineering  &  PRODUCT")
    assert not has("Company Announcements")                # though the menu and a related card carry it
    assert not has()
    assert not has("Engineering & Product News")
    assert not has("Engineering")
    assert not has("Press", only="Sharing")                # a menu inside the post's own header


def test_only_labelled_posts_are_used_and_others_are_not_fetched_again():
    ed.SOURCES.write_text("articles: 2\n" + ONLY)
    web, asked, grab = tag_site(company_news_one=["Press"], first_good_post=["Engineering & Product"],
                                company_news_two=["Press"], second_good_post=["Press", "Engineering & Product"])
    path = ed.build(DAY, grab)
    assert titles(path) == ["first_good_post", "second_good_post"]
    assert "Not in this edition" not in front(path)
    assert asked.count("https://tag.test/blog/first-good-post") == 1
    assert ed.db().execute("select sum(tries) from items").fetchone()[0] == 0
    asked.clear()
    assert ed.build(NEXT, grab) is None
    assert not [u for u in asked if "company-news" in u]


def test_a_filtered_post_does_not_cost_the_source_its_turn():
    ed.SOURCES.write_text("articles: 2\n" + ONLY + "Feed | https://feed.test/feed\n")
    web, asked, grab = tag_site(company_news_one=["Press"], company_news_two=["Press"],
                                first_good_post=["Engineering & Product"])
    both = lambda url: grab(url) if "tag.test" in url else get(url)
    assert titles(ed.build(DAY, both)) == ["first_good_post", "Feed post 8"]


def test_changing_or_removing_the_filter_makes_posts_eligible_again():
    web, asked, grab = tag_site(company_news_one=["Press"], first_good_post=["Engineering & Product"])
    ed.SOURCES.write_text(ONLY)
    assert titles(ed.build(DAY, grab)) == ["first_good_post"]
    ed.SOURCES.write_text(ONLY.replace("Engineering & Product", "press"))
    assert titles(ed.build(DAY, grab, force=True)) == ["company_news_one"]
    ed.SOURCES.write_text(ONLY.split("| only")[0] + "\n")
    assert sorted(titles(ed.build(DAY, grab, force=True))) == ["company_news_one", "first_good_post"]


def test_saved_articles_are_never_filtered():
    web, asked, grab = tag_site(company_news_one=["Press"], first_good_post=["Engineering & Product"])
    ed.SOURCES.write_text(ONLY)
    ed.build(DAY, grab)
    ed.save("https://tag.test/blog/company-news-one", DAY)
    assert titles(ed.build(NEXT, grab)) == ["company_news_one"]


def test_a_page_that_cannot_be_fetched_is_a_failed_try_not_a_filtered_post():
    web, asked, grab = tag_site(first_good_post=["Engineering & Product"], broken_post_here=["Engineering & Product"])
    del web["https://tag.test/blog/broken-post-here"]
    ed.SOURCES.write_text(ONLY)
    assert "404" in front(ed.build(DAY, grab))
    assert ed.db().execute("select tries from items where url like '%broken%'").fetchone()[0] == 1


def test_a_label_no_post_carries_is_reported_every_day():
    web, asked, grab = tag_site(company_news_one=["Press"], company_news_two=["Press"])
    ed.SOURCES.write_text("articles: 1\nFeed | https://feed.test/feed\n" + ONLY)
    both = lambda url: grab(url) if "tag.test" in url else get(url)
    ed.build(DAY, both)                                    # the feed fills this one before the blog is looked at
    for day in (NEXT, NEXT + dt.timedelta(days=1)):
        ed.SOURCES.write_text("articles: 2\nFeed | https://feed.test/feed\n" + ONLY)
        assert "Tagged: no post has the label &quot;Engineering &amp; Product&quot;" in front(ed.build(day, both))


def test_a_redesign_that_hides_labels_is_reported_and_loses_nothing():
    feed = "Feed | https://feed.test/feed\n"
    ed.SOURCES.write_text("articles: 2\n" + ONLY + feed)
    web, asked, grab = tag_site(first_good_post=["Engineering & Product"])
    both = lambda url: grab(url) if "tag.test" in url else get(url)
    add = lambda slug, *labels: web.update({
        f"https://tag.test/blog/{slug}": tagged(slug, *labels),
        "https://tag.test/blog": f"<a href='/blog/{slug}'>x</a>".encode() + web["https://tag.test/blog"]})
    ed.build(DAY, both)
    add("just-company-news", "Press")
    assert "label" not in front(ed.build(NEXT, both))      # a quiet day is not a redesign
    old = web["https://tag.test/blog/first-good-post"]
    web["https://tag.test/blog/first-good-post"] = tagged("first_good_post")
    add("new-good-post")
    path = ed.build(NEXT + dt.timedelta(days=1), both)
    assert "Tagged: posts no longer show the label" in front(path)
    web["https://tag.test/blog/first-good-post"] = old
    web["https://tag.test/blog/new-good-post"] = tagged("new-good-post", "Engineering & Product")
    assert "new-good-post" in titles(ed.build(NEXT + dt.timedelta(days=2), both))


def test_a_queue_made_before_labels_existed_still_opens():
    ed.DATA.mkdir(parents=True)
    con = ed.sqlite3.connect(ed.DATA / "edition.db")
    con.execute("""create table items(url text primary key, source text, title text, body text default '',
        feed_only int default 0, published real, first_seen real, pos int default 0, saved_on text,
        tries int default 0, edition text)""")
    con.close()
    web, asked, grab = tag_site(first_good_post=["Engineering & Product"])
    ed.SOURCES.write_text(ONLY)
    assert titles(ed.build(DAY, grab)) == ["first_good_post"]


def test_server():
    ed.build(DAY, get)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), ed.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    grab = lambda p, data=None, h={}: opener.open(urllib.request.Request(base + p, data, h)).read()
    feed = etree.fromstring(grab("/opds"))
    href = feed.xpath("//*[@rel='http://opds-spec.org/acquisition']/@href")[0]
    assert zipfile.ZipFile(io.BytesIO(grab(href))).testzip() is None
    assert b"Friday, 25 December 2026" in grab("/")
    assert b"article1.xhtml" in grab("/read/2026-12-25/front.xhtml")
    assert b"<b>" not in grab("/save?url=%22%3E%3Cb%3E")
    form = urllib.parse.urlencode({"url": "https://once.test/wrong,/post.html"}).encode()
    assert b"Saved for tomorrow." in grab("/save", form, {"Origin": base})
    def status(*a):
        with pytest.raises(urllib.error.HTTPError) as e:
            grab(*a)
        return e.value.code
    assert status("/save", form, {"Origin": "https://evil.test"}) == 403
    assert status("/save", b"url=nonsense") == 400
    assert status("/sources", b"text=no+address+here") == 400
    before = ed.SOURCES.read_text()
    assert b'name="articles"' in grab("/sources") and b'value="5"' in grab("/sources")
    assert b'value="7"' in grab("/sources", b"articles=7")
    assert ed.SOURCES.read_text() == before.replace("articles: 5", "articles: 7")
    assert status("/sources", b"articles=31") == 400 and status("/sources", b"text=articles:+x") == 400
    assert ed.settings(ed.SOURCES.read_text())["articles"] == 7
    grab("/sources", b"articles=7&max+article+minutes=12&max+total+minutes=0")
    assert ed.settings(ed.SOURCES.read_text()) == {"articles": 7, "max article minutes": 12, "max total minutes": 0}
    assert b'value="12"' in grab("/sources")
    assert status("/sources", b"max+total+minutes=x") == 400
    ed.SOURCES.write_text("# mine\nFeed | https://feed.test/feed\n")
    grab("/sources", b"articles=4")
    assert ed.SOURCES.read_text() == "articles: 4\n# mine\nFeed | https://feed.test/feed\n"
    assert status("/read/2026-12-25/../../edition.db") == 404
    srv.shutdown()


def article_with(middle):
    text = "".join(f"<p>Paragraph {n} is long enough, with commas, to look like the real text of an article.</p>" for n in range(12))
    page = f"<html><body><nav><ul><li><a href='/x'>Menu entry</a></li></ul></nav><main><article><h1>T</h1><div><section>{text}{middle}<p>End.</p></section></div></article></main></body></html>"
    item = {"title": "T", "url": "https://a.test/blog/t", "source": "A", "body": "", "feed_only": 0, "published": 1}
    return ed.load_article(item, lambda url: (url, page.encode()))["body"]


def test_a_heading_is_kept_whatever_its_id_says():
    body = article_with('<h3 id="use-tools-and-comments">Use tools and comments</h3><p>Some words follow it here.</p>')
    assert [h.text for h in body.iter("h3")] == ["Use tools and comments"]


def test_a_short_list_with_links_is_kept_as_bullets():
    body = article_with('<ul><li>Tell it <a href="/d">when to delegate</a>.</li><li>Avoid fixed roles.</li></ul>')
    assert [li.text_content() for li in body.xpath(".//ul/li")] == ["Tell it when to delegate.", "Avoid fixed roles."]
    assert body.xpath(".//ul//a/@href") == ["https://a.test/d"] and "Menu entry" not in body.text_content()


def test_a_heading_that_links_to_itself_is_kept():
    body = article_with('<h2 id="why"><a href="#why">Why it matters</a></h2><p>Some words follow it here.</p>')
    assert [h.text_content() for h in body.iter("h2")] == ["Why it matters"]


def test_an_interactive_figure_becomes_its_description():
    body = article_with('<div><iframe src="/blog/t/iframe#x" title="A wheel that shifts letters."></iframe></div>'
                        '<iframe src="https://video.test/1" title="Video player"></iframe>')
    text = body.text_content()
    assert "Interactive figure: A wheel that shifts letters." in text and "Video player" not in text


def test_a_category_link_just_above_the_article_counts():
    long = "<p>" + "Real text of the article. " * 12 + "</p>"
    def page(category, more="", menu=""):
        return (f"<html><head><title>Post</title></head><body><main>{menu}<section><p><a href='/blog/category/{category.lower()}'>{category}</a></p>"
                f"<div><article><h1>Post</h1>{long}</article></div>{more}</section></main></body></html>").encode()
    assert ed.has_label(page("Engineering"), "Engineering")
    assert not ed.has_label(page("Product"), "Engineering")
    link = "<a href='/blog/category/engineering'>Engineering</a>"
    assert not ed.has_label(page("Product", more=f"<p>{link}</p>"), "Engineering")            # below: another post's
    assert not ed.has_label(page("Product", menu=f"<nav>{link}</nav>"), "Engineering")
    assert not ed.has_label(page("Product", menu=f"<div><h2>Other post</h2>{link}</div>"), "Engineering")


def test_topic_links_in_a_column_beside_the_text_count():
    topic = lambda name: f"<a href='/blog/topic/{name.lower().replace(' ', '%20')}'>{name}</a>"
    def page(*topics, more="", menu=""):
        return (f"<html><head><title>Post</title></head><body><main><nav>{menu}</nav><section><h1>Post</h1></section>"
                f"<section><div><div>Topics <span>{''.join(map(topic, topics))}</span></div></div><div><h2>Part</h2>{PROSE}</div></section>"
                f"<section>{more}</section></main></body></html>").encode()
    assert ed.has_label(page("AI", "Best Practices"), "Best Practices")
    assert not ed.has_label(page("AI Research"), "AI")
    assert not ed.has_label(page("Payments", menu=topic("AI")), "AI")
    assert not ed.has_label(page("Payments", more=f"<div><h3>Other post</h3><p>{topic('AI')}</p></div>"), "AI")


def test_only_takes_several_labels_and_uses_a_post_with_two_of_them_once():
    ed.SOURCES.write_text("Tagged | https://tag.test/blog | only: Engineering, best practices\n")
    web, asked, grab = tag_site(post_with_both=["Engineering", "Best Practices"], company_news_one=["Press"],
                                post_with_second=["Press", "Best Practices"], practices_of_others=["Practices"])
    path = ed.build(DAY, grab)
    assert titles(path) == ["post_with_both", "post_with_second"] and "Not in this edition" not in front(path)
    asked.clear()
    assert ed.build(NEXT, grab) is None
    assert not [u for u in asked if "company-news" in u or "of-others" in u]
    assert not ed.has_label(tagged("My post"), "Engineering, ")       # a stray comma is not a label


def test_blurbs_are_passed_over_for_good_but_comics_and_saved_ones_are_not(monkeypatch):
    monkeypatch.setattr(ed, "MIN_WORDS", 500)          # each made-up post starts with 325
    words = lambda n: "<p>" + "wording " * n + "</p>"
    web = {f"https://a.test/blog/post-number-{n}": post(f"a {n}", words(count)) for n, count in ((1, 60), (2, 300), (3, 60))}
    web["https://a.test/blog"] = "".join(f"<a href='{u}'>x</a>" for u in web).encode()
    ed.SOURCES.write_text(A)
    names, _ = built(DAY, web)
    assert names == ["a 2"] and "Not in this edition" not in front(ed.DATA / "editions/2026-12-25.epub")
    assert not [u for u in built(NEXT, web)[1] if "post-number" in u]           # not fetched again
    ed.save("https://a.test/blog/post-number-3", DAY)
    assert built(NEXT, web)[0] == ["a 3"]                                       # asked for, so it goes in


ATOM = "{http://www.w3.org/2005/Atom}"


def feed_key(name="k" * 43):
    ed.DATA.mkdir(parents=True, exist_ok=True)
    (ed.DATA / "cloudflare-feed-token.txt").write_text(name + "\n")
    return name


def test_the_feed_has_every_article_in_reading_order_with_text_and_pictures():
    ed.build(DAY, get)
    path = ed.DATA / "editions/2026-12-25.epub"
    root = etree.fromstring(ed.article_feed("https://d.test", "KEY").encode())
    entries = sorted(root.iter(ATOM + "entry"), key=lambda e: e.findtext(ATOM + "published"), reverse=True)
    articles, _ = ed.read_epub(path)
    assert [e.findtext(ATOM + "title") for e in entries] == [a["title"] for a in articles]      # apps show newest first
    assert [e.findtext(ATOM + "id") for e in entries] == [a["url"] for a in articles]
    assert [e.find(ATOM + "link").get("href") for e in entries] == [a["url"] for a in articles]
    assert [e.findtext(f"{ATOM}author/{ATOM}name") for e in entries] == [a["source"] for a in articles]
    pictures = 0
    for entry, article in zip(entries, articles):
        body = lxml.html.fromstring(entry.findtext(ATOM + "content"))
        assert f"{article['minutes']} min" in body.text_content()
        assert ed.squash("".join(article["body"].itertext())) in ed.squash(body.text_content())
        for src in body.xpath("//img/@src"):
            pictures += 1
            assert re.fullmatch(r"https://d\.test/feed/KEY/2026-12-25/images/[\w-]+\.(png|jpg)", src)
    assert pictures


def test_the_feed_stays_the_same_when_an_edition_is_rewritten_and_drops_what_is_removed():
    ed.build(DAY, get)
    path = ed.DATA / "editions/2026-12-25.epub"
    before = ed.article_feed("https://d.test", "KEY")
    articles, problems = ed.read_epub(path)
    ed.write_epub("2026-12-25", articles, problems, path)
    assert ed.article_feed("https://d.test", "KEY") == before
    ed.remove(articles[0]["url"], DAY)
    assert f"<id>{articles[0]['url']}</id>" not in ed.article_feed("https://d.test", "KEY")


def test_the_feed_is_copied_only_when_it_is_set_up_and_has_changed():
    ed.build(DAY, get)
    cloud = Cloud()
    ed.upload()
    assert not [p for p, _ in cloud.got if "feed" in p]
    key = feed_key()
    ed.upload()
    ed.upload()
    sent = [body for p, body in cloud.got if p == "/upload/feed.xml"]
    assert len(sent) == 1 and key.encode() in sent[0] and cloud.got[-1][0] == "/upload/feed.xml"
    ed.remove(ed.read_epub(ed.DATA / "editions/2026-12-25.epub")[0][0]["url"], DAY)
    ed.upload()
    assert len([p for p, _ in cloud.got if p == "/upload/feed.xml"]) == 2


def test_a_new_feed_link_is_kept_only_once_cloudflare_has_it(monkeypatch):
    ed.build(DAY, get)
    cloud, given, works = Cloud(), [], [False]
    def run(command, **options):
        given.append((command, options["input"]))
        return subprocess.CompletedProcess(command, 0 if works[0] else 1, "", "not signed in")
    monkeypatch.setattr(ed.subprocess, "run", run)
    path = ed.DATA / "cloudflare-feed-token.txt"
    with pytest.raises(OSError):
        ed.set_up_feed()
    assert not path.exists()
    works[0] = True
    ed.set_up_feed()
    first = path.read_text().strip()
    assert len(first) >= 40 and path.stat().st_mode & 0o777 == 0o600 and given[-1][1] == first
    assert not any(first in part for command, _ in given for part in command)      # never on a command line
    ed.set_up_feed()
    assert path.read_text().strip() == first
    ed.set_up_feed(new=True)
    second = path.read_text().strip()
    assert second != first and second.encode() in cloud.got[-1][1] and first.encode() not in cloud.got[-1][1]


def test_topping_up_adds_after_what_is_there_and_leaves_saved_ones_waiting():
    web = long_site("a", 10, 10, 9) | long_site("b", 10, 8, 3) | long_site("c", 1)
    ed.SOURCES.write_text("max total minutes: 20\n" + A + B)
    first, _ = built(DAY, web)
    assert first == ["a 1", "b 1"]
    ed.save("https://c.test/blog/post-number-1", DAY)
    before = ed.article_feed("https://d.test", "K")
    ed.SOURCES.write_text("max total minutes: 40\n" + A + B)
    asked = []
    path = ed.top_up(DAY, lambda url: (asked.append(url), (url, web[url]))[1])
    assert titles(path) == ["a 1", "b 1", "a 2", "b 2"]
    assert not {"https://a.test/blog", "https://b.test/blog"} & set(asked)              # uses what is already listed
    entry = lambda feed: re.findall("<entry>.*?</entry>", feed, re.S)
    assert entry(ed.article_feed("https://d.test", "K"))[:2] == entry(before)           # apps won't show them again
    assert built(NEXT, web)[0][0] == "c 1"
    ed.SOURCES.write_text("max total minutes: 20\n" + A + B)
    data = path.read_bytes()
    asked.clear()
    assert ed.top_up(DAY, lambda url: asked.append(url)) == path and path.read_bytes() == data and not asked   # already full
    with pytest.raises(ValueError):
        ed.top_up(NEXT + dt.timedelta(days=5))


class Online:
    """Stands in for the Worker as the morning job sees it."""
    def __init__(self, place, monkeypatch):
        self.state, self.tag, self.sources, self.inbox, self.books, self.feed, self.log = None, "none", None, {}, {}, None, []
        self.coming, self.broken = {}, None
        self.removals, self.summary, self.old = {}, None, False      # old: a Worker from before the saved page
        online = self
        class Take(ed.BaseHTTPRequestHandler):
            def answer(self, status=200, body=b"", **headers):
                self.send_response(status)
                for k, v in {"Content-Length": str(len(body)), **headers}.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)
            def go(self):
                body = self.rfile.read(int(self.headers["Content-Length"] or 0))
                assert self.headers["Authorization"] == "Bearer from-env"
                path, ask = self.path.removeprefix("/upload/"), self.command
                online.log.append(f"{ask} {path}")
                if online.broken and online.broken in f"{ask} {path}":
                    return self.answer(500)
                if online.old and path.split("/")[0] in ("removals", "saved"):
                    return self.answer(404)
                if path == "removals":
                    return self.answer(200, json.dumps([{"id": k, **v} for k, v in online.removals.items()]).encode())
                if ask == "GET" and path == "state":
                    return self.answer(200, online.state, ETag=online.tag) if online.state else self.answer(404)
                if ask == "PUT" and path.startswith("state/"):
                    if self.headers["If-Match"] != online.tag:
                        return self.answer(412)
                    online.state, online.tag = body, online.tag + "+"
                elif path == "sources":
                    if ask == "GET":
                        return self.answer(200, online.sources.encode()) if online.sources else self.answer(404)
                    online.sources = body.decode()
                elif path == "inbox":
                    return self.answer(200, json.dumps([{"id": k, **v} for k, v in online.inbox.items()]).encode())
                elif path.startswith("inbox/"):
                    online.inbox.pop(path[6:], None)
                elif path.startswith("removals/"):
                    del online.removals[path[9:]]
                elif path == "saved":
                    online.summary = json.loads(body)
                elif path == "editions":
                    return self.answer(200, json.dumps(sorted(online.books, reverse=True)).encode())
                elif path == "feed.xml":
                    online.feed = body
                elif ask == "GET":
                    return self.answer(200, online.books[path[:10]])
                elif path.endswith("/edition.epub"):
                    online.coming[path[:10]] = body
                elif path.endswith("/done"):
                    online.books[path[:10]] = online.coming[path[:10]]
                self.answer()
            do_GET = do_PUT = do_DELETE = go
            def log_message(self, *a):
                pass
        srv = ThreadingHTTPServer(("127.0.0.1", 0), Take)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.place, self.patch, self.runs = place, monkeypatch, 0
        monkeypatch.setenv("EDITION_URL", f"http://127.0.0.1:{srv.server_port}")
        monkeypatch.setenv("EDITION_UPLOAD_TOKEN", "from-env")
        monkeypatch.setattr(ed, "UPLOAD_WAITS", (0, 0))

    def run(self, day, web, **options):
        """One run on a fresh computer. Returns the edition's titles as readers see them."""
        self.runs += 1
        self.patch.setattr(ed, "DATA", self.place / f"run{self.runs}")
        self.patch.setattr(ed, "SOURCES", self.place / f"run{self.runs}.txt")
        def grab(url):
            if url not in web:
                raise OSError(f"404 {url}")
            return url, web[url]
        self.result = ed.morning(day=day, get=grab, **options)
        if day.isoformat() not in self.books:
            return None
        self.place.joinpath("seen.epub").write_bytes(self.books[day.isoformat()])
        return titles(self.place / "seen.epub")

    def saved(self, *urls, at="2026-12-25T18:00:00.000Z"):
        for url in urls:
            self.inbox[f"i{len(self.log)}{len(self.inbox)}"] = {"url": url, "at": at}

    def unsaved(self, url, at):
        self.removals[f"r{len(self.log)}{len(self.removals)}"] = {"url": url, "at": at}


@pytest.fixture
def online(tmp_path, monkeypatch):
    ed.SOURCES.write_text("max total minutes: 20\n" + A)
    online = Online(tmp_path, monkeypatch)
    ed.db().close()
    ed.move_online()
    return online


def test_each_morning_starts_from_what_the_last_one_left(online):
    web = long_site("a", 10, 10, 10, 10)
    assert online.sources.endswith(A)
    assert online.run(DAY, web) == ["a 1", "a 2"]
    assert online.run(NEXT, web) == ["a 3", "a 4"]
    assert [online.feed.count(f">a {n}<".encode()) for n in (1, 2, 3, 4)] == [1, 1, 1, 1]       # earlier editions stay in the feed


def test_a_second_run_on_the_same_day_does_nothing(online):
    web = long_site("a", 10, 10, 10)
    online.run(DAY, web)
    before, online.log[:] = online.state, []
    online.run(DAY, web)
    assert online.log == ["GET state"] and online.state == before


def test_saved_articles_are_taken_from_the_inbox_once_and_go_into_the_next_edition(online):
    web = long_site("a", 5) | long_site("b", 3, 4)
    one, two = "https://b.test/blog/post-number-1", "https://b.test/blog/post-number-2"
    online.saved(one)
    online.saved(two, at="2026-12-26T09:30:00.000Z")          # 4:30 in New York, just after midnight's date change
    assert online.run(NEXT, web) == ["b 1", "a 1"]
    assert online.inbox == {}
    assert online.run(NEXT + dt.timedelta(days=1), web) == ["b 2"]
    online.saved("http://[bad")
    online.saved(one, at="2026-12-27T18:00:00.000Z")          # asked for again
    assert online.run(NEXT + dt.timedelta(days=2), web) == ["b 1"] and online.inbox == {}


@pytest.mark.parametrize("broken", ["PUT feed.xml", "PUT state", "DELETE inbox"])
def test_a_run_that_breaks_off_is_finished_by_the_next_without_repeating_anything(online, broken):
    web = long_site("a", 10, 10, 10, 10) | long_site("b", 3)
    online.saved("https://b.test/blog/post-number-1")
    online.broken = broken
    with pytest.raises(OSError):
        online.run(NEXT, web)
    online.broken = None
    first = online.run(NEXT, web)
    assert first == ["b 1", "a 1"] and online.feed and online.state
    later = online.run(NEXT + dt.timedelta(days=1), web)
    assert not set(later) & set(first)


def test_a_run_cannot_replace_a_queue_that_changed_meanwhile(online):
    web = long_site("a", 10)
    real = ed.upload
    def upload():
        online.tag = "someone else's"
        return real()
    online.patch.setattr(ed, "upload", upload)
    before = online.state
    with pytest.raises(OSError):
        online.run(DAY, web)
    assert online.state == before


def test_a_rehearsal_changes_nothing_online(online, capsys):
    web = long_site("a", 10, 10)
    online.saved("https://a.test/blog/post-number-2")
    online.log.clear()
    online.run(NEXT, web, task="rehearse")
    assert not [line for line in online.log if not line.startswith("GET")]
    assert online.books == {} and online.inbox
    said = capsys.readouterr().out
    assert "a 1" in said and "from-env" not in said
    online.state = online.sources = None                       # before the move, it uses the example list
    online.run(NEXT, web, task="rehearse", example=A)
    assert "a 2" in capsys.readouterr().out


def test_an_edition_can_be_topped_up_or_shortened_from_there(online):
    web = long_site("a", 10, 10, 10, 10)
    online.run(DAY, web)
    online.sources = online.sources.replace("20", "30")
    assert online.run(DAY, web, task="topup") == ["a 1", "a 2", "a 3"]
    assert online.run(DAY, web, task="remove", url="https://a.test/blog/post-number-2") == ["a 1", "a 3"]
    assert online.run(NEXT, web) == ["a 4"]


def test_the_job_refuses_to_run_over_this_computers_own_queue(online):
    ed.db().close()
    with pytest.raises(ValueError):
        ed.morning(day=DAY)


def test_the_queue_is_moved_online_only_once(online):
    with pytest.raises(OSError):
        ed.move_online()


def test_a_morning_with_nothing_to_read_counts_as_a_failure(online):
    assert online.run(DAY, {}) is None
    assert online.result is None and online.state


def test_a_site_that_refuses_is_asked_once_a_day_and_its_posts_keep_their_tries():
    web, asked, refusing = long_site("a", 2, 2, 2) | long_site("b", 2), [], [False]
    def grab(url):
        asked.append(url)
        if refusing[0] and url.startswith("https://a.test"):
            raise urllib.error.HTTPError(url, 403, "Forbidden", None, None)
        return url, web[url]
    ed.SOURCES.write_text("articles: 1\n" + A + B)
    ed.build(DAY, grab)
    refusing[0] = True
    ed.SOURCES.write_text("articles: 5\n" + A + B)
    for n in range(1, 5):
        asked.clear()
        ed.build(DAY + dt.timedelta(days=n), grab)
        assert len([u for u in asked if u.startswith("https://a.test/blog/")]) <= 1
    assert front(ed.DATA / "editions/2026-12-26.epub").count("403") == 1
    refusing[0] = False
    assert titles(ed.build(DAY + dt.timedelta(days=6), grab)) == ["a 2", "a 3"]


def test_writing_can_be_tried_without_changing_the_queue(online):
    online.run(DAY, long_site("a", 10))
    before, tag = online.state, online.tag
    online.log.clear()
    online.run(DAY, {}, task="test-write")
    assert online.state == before and online.tag != tag
    assert [line for line in online.log if not line.startswith("GET")] == ["PUT state/2026-12-25", "PUT saved"]


ONE, TWO, THREE = (f"https://b.test/blog/post-number-{n}" for n in (1, 2, 3))
LATER = NEXT + dt.timedelta(days=1)


def listed(online, part):
    return [a["url"] for a in online.summary[part]]


def test_the_page_is_told_what_waits_what_was_delivered_and_what_failed(online):
    web = long_site("a", 5) | long_site("b", 3, 4)
    online.saved(ONE, "https://gone.test/x")
    online.saved(TWO, at="2026-12-28T18:00:00.000Z")
    online.run(NEXT, web)
    said = online.summary
    assert said["day"] == "2026-12-26"
    assert said["delivered"] == [{"url": ONE, "title": "b 1", "minutes": 3, "edition": "2026-12-26"}]
    assert [(a["url"], a["due"], bool(a.get("trouble"))) for a in said["waiting"]] == [
        ("https://gone.test/x", "2026-12-26", True), (TWO, "2026-12-29", False)]
    assert len(said["done"]) == 3 and said["failed"] == []
    for n in range(1, 3):
        online.run(NEXT + dt.timedelta(days=n), web)
    assert listed(online, "failed") == ["https://gone.test/x"] and listed(online, "waiting") == [TWO]
    assert online.summary["failed"][0]["trouble"] == "the site couldn't be reached"
    online.saved("https://gone.test/x", at="2026-12-28T18:00:00.000Z")       # asked for again
    online.run(NEXT + dt.timedelta(days=3), web)
    assert listed(online, "failed") == [] and "https://gone.test/x" in listed(online, "waiting")


@pytest.mark.parametrize("error, said", [
    (urllib.error.HTTPError("u", 403, "", None, None), "the site turned the edition away"),
    (urllib.error.HTTPError("u", 404, "", None, None), "the page isn't there any more"),
    (urllib.error.HTTPError("u", 502, "", None, None), "the site had a problem"),
    (TimeoutError(), "the site couldn't be reached"), (ed.lxml.etree.ParserError("empty"), "the page couldn't be read"),
    (ValueError("no readable article on the page"), "there's no readable article on the page")])
def test_failures_are_said_plainly(error, said):
    assert ed.in_plain_words(error) == said


def test_a_title_sent_with_a_save_is_kept_until_the_page_has_been_read(online):
    web = long_site("b", 3)
    online.inbox["i1"] = {"url": ONE, "at": "2026-12-26T18:00:00Z", "title": "<b>Tab</b> \ud800 & title"}
    online.run(NEXT, long_site("a", 5))
    assert online.summary["waiting"][0]["title"] == "<b>Tab</b>  & title"
    online.run(LATER, web)
    assert online.summary["delivered"][0]["title"] == "b 1"


def test_a_removed_article_is_not_delivered_and_can_be_saved_again(online):
    web = long_site("a", 1, 1, 1, 1) | long_site("b", 3, 4)
    online.saved(ONE, TWO, at="2026-12-26T18:00:00Z")
    online.run(NEXT, web)
    assert listed(online, "waiting") == [ONE, TWO]
    online.unsaved(ONE + "?utm_source=x", "2026-12-26T19:00:00Z")
    online.unsaved(TWO, "2026-12-26T19:00:00Z")
    online.saved(TWO, at="2026-12-26T20:00:00Z")               # changed their mind
    seen = online.run(LATER, web)
    assert "b 2" in seen and "b 1" not in seen
    assert online.removals == {} and listed(online, "waiting") == []


def test_a_removal_in_the_middle_of_a_run_counts_from_the_next_one(online):
    web = long_site("a", 10, 10, 10) | long_site("b", 3, 4)
    online.saved(ONE)                                          # goes into this edition
    online.saved(TWO, at="2026-12-26T09:00:00Z")               # only taken into the queue by this run
    real = ed.upload
    def upload():
        for url in (ONE, TWO):
            online.unsaved(url, "2026-12-26T09:20:00Z")
        online.inbox.clear()                                   # as the page does
        online.patch.setattr(ed, "upload", real)
        return real()
    online.patch.setattr(ed, "upload", upload)
    assert "b 1" in online.run(NEXT, web)
    assert len(online.removals) == 2 and listed(online, "waiting") == [TWO]
    assert not {"b 1", "b 2"} & set(online.run(LATER, web))
    assert listed(online, "delivered") == [ONE] and online.removals == {}


def test_a_removal_left_behind_by_a_broken_run_is_not_applied_twice(online):
    web = long_site("a", 1, 1, 1, 1) | long_site("b", 3)
    online.saved(ONE, at="2026-12-26T18:00:00Z")
    online.unsaved(ONE, "2026-12-26T18:30:00Z")
    online.saved(ONE, at="2026-12-26T19:00:00Z")
    online.broken = "DELETE removals"
    with pytest.raises(OSError):
        online.run(NEXT, web)
    online.broken = None
    assert "b 1" in online.run(LATER, web)


def test_removing_a_post_saved_from_a_source_leaves_other_posts_alone(online):
    web = long_site("a", 1, 1)
    online.unsaved("https://a.test/blog/post-number-1", "2026-12-24T19:00:00Z")      # never saved, only a new post
    assert "a 1" in online.run(DAY, web)


def test_an_article_removed_after_it_was_delivered_by_a_broken_run_counts_as_delivered(online):
    web = long_site("a", 1, 1) | long_site("b", 3)
    online.saved(ONE)
    online.broken = "PUT state"
    with pytest.raises(OSError):
        online.run(NEXT, web)
    online.broken = None
    online.unsaved(ONE, "2026-12-26T09:30:00Z")
    online.run(NEXT, web)
    assert listed(online, "delivered") == [ONE]


def test_the_job_works_with_a_worker_that_has_no_saved_page_yet(online):
    online.old = True
    online.saved(ONE)
    assert "b 1" in online.run(NEXT, long_site("a", 5) | long_site("b", 3))
    assert online.inbox == {} and online.summary is None
    assert online.run(NEXT, {}, task="test-write")


def test_trying_the_write_also_gives_the_page_its_list(online):
    online.saved(ONE, at="2026-12-26T18:00:00Z")
    online.old = True
    online.run(NEXT, long_site("a", 5))
    online.old = False
    online.run(NEXT, {}, task="test-write")
    assert listed(online, "waiting") == [ONE] and online.summary["day"] == "2026-12-26"


def test_a_removal_that_was_undone_keeps_its_day_even_if_the_job_had_already_applied_it(online):
    web = long_site("a", 10, 10, 10, 10, 10) | long_site("b", 3)
    online.saved(ONE, at="2026-12-27T18:00:00Z")
    online.unsaved(ONE, "2026-12-25T18:00:00Z")
    online.saved(ONE, at="2026-12-28T18:00:00Z")
    online.run(DAY, web)
    online.unsaved(ONE, "2026-12-26T18:00:00Z")
    online.run(NEXT, web)
    assert listed(online, "waiting") == []
    online.inbox["back"] = {"url": ONE, "at": "2026-12-27T17:00:00Z", "asked": "2026-12-26T18:00:05Z"}
    online.unsaved(ONE, "2026-12-26T18:00:00Z")               # still in a list that lags behind
    assert "b 1" not in online.run(LATER, web)
    assert [a["due"] for a in online.summary["waiting"]] == ["2026-12-28"]
    assert "b 1" in online.run(LATER + dt.timedelta(days=1), web)


@pytest.mark.parametrize("head, encoding", [
    ("", "utf-8"),                                                          # nothing declared: UTF-8 is tried first
    ("", "cp1252"),                                                         # not UTF-8, so guessed as before
    ('<meta charset="windows-1252">', "cp1252"),
    ('<meta http-equiv="Content-Type" content="text/html; charset=windows-1251">', "cp1251"),
])
def test_text_is_read_in_the_right_encoding(head, encoding):
    words = "Привет, мир. " if encoding == "cp1251" else "The café’s “joy” isn’t gone. " if encoding == "utf-8" or head else "The café is open. "
    raw = f"<html><head>{head}<title>A post</title></head><body><article><p>{words * 40}</p></article></body></html>".encode(encoding)
    item = {"url": "https://a.example/post", "title": "", "source": "A", "feed_only": 0, "body": "", "published": None}
    assert words.strip() in ed.load_article(item, lambda url: (url, raw))["body"].text_content()


SVG = ('<svg xmlns="http://www.w3.org/2000/svg" xmlns:x="http://www.w3.org/1999/xlink" viewBox="0 0 200 100">'
       '<rect width="100" height="100" fill="#000"/>{}</svg>')


def drawing(svg):
    ext, data = ed.shrink(svg.encode())
    return ext, Image.open(io.BytesIO(data)).convert("L")


def test_an_svg_drawing_becomes_a_picture():
    ext, im = drawing('<?xml version="1.0"?>\n<!-- made by hand -->' + SVG.format(""))
    assert ext == "png" and im.size == (400, 200) and im.getpixel((50, 50)) == 0 and im.getpixel((300, 100)) == 255
    assert drawing(SVG.format("").replace('viewBox="0 0 200 100"', 'width="9000px" height="9000"'))[1].size[0] == 1400
    with pytest.raises(ValueError, match="icon"):
        drawing(SVG.format("").replace("200 100", "24 24"))


def test_nothing_in_an_svg_is_run_or_loaded(tmp_path):
    Image.new("RGB", (100, 100), "black").save(tmp_path / "secret.png")
    outside = f'<image x="100" width="100" height="100" x:href="{tmp_path}/secret.png"/><image x="100" width="100" height="100" href="file://{tmp_path}/secret.png"/>'
    _, im = drawing(SVG.format(outside + '<script>alert(1)</script><foreignObject><p>x</p></foreignObject>'))
    assert im.getpixel((300, 100)) == 255
    with pytest.raises(Exception):
        drawing(f'<!DOCTYPE svg [<!ENTITY s SYSTEM "file://{tmp_path}/secret.png">]>' + SVG.format("<text>&s;</text>"))


def test_a_drawing_with_text_is_left_out_where_there_are_no_fonts(monkeypatch):
    monkeypatch.setattr(ed, "has_fonts", lambda: False)
    with pytest.raises(ValueError, match="fonts"):
        drawing(SVG.format("<text>Words</text>"))
    drawing(SVG.format(""))


def cells(table):
    return [[c.text_content() for c in row.xpath("./td | ./th")] for row in table.iter("tr")]


def test_a_wide_table_is_cut_into_parts_that_repeat_the_first_column():
    table = lambda n: ("<table><thead><tr>" + "".join(f"<th>h{i}</th>" for i in range(n)) + "</tr></thead><tbody><tr>"
                       + "".join(f"<td><b>c{i}</b></td>" for i in range(n)) + "</tr></tbody></table>")
    body = article_with(PROSE + table(16) + "<p>After the wide one.</p>" + table(7) + PROSE)
    *parts, small = body.iter("table")
    assert [len(cells(p)[0]) for p in parts] == [6, 6, 6] and len(cells(small)[0]) == 7
    for row, letter in enumerate("hc"):
        assert all(cells(p)[row][0] == f"{letter}0" for p in parts)
        assert [c for p in parts for c in cells(p)[row][1:]] == [f"{letter}{i}" for i in range(1, 16)]
    text = body.text_content()
    assert text.index("h15") < text.index("After the wide one.")


def test_a_browser_also_gets_a_wide_table_whole(tmp_path):
    table = lambda name, n: "<table>" + "".join("<tr>" + "".join(f"<td>{name}{r}.{i} é</td>" for i in range(n)) + "</tr>" for r in range(3)) + "</table>"
    body = article_with(PROSE + table("a", 16) + table("b", 9) + "<p>After.</p>" + table("c", 5) + PROSE)
    ed.write_epub("2026-12-25", [{"title": "T", "source": "S", "url": "https://a.example/", "minutes": 1, "body": body, "images": {}}], [], tmp_path / "e.epub")
    with zipfile.ZipFile(tmp_path / "e.epub") as z:
        raw, front = z.read("OEBPS/article1.xhtml"), z.read("OEBPS/front.xhtml")
    assert b"whole" not in raw and ed.for_browser(front) == front
    root = lxml.html.fromstring(ed.for_browser(raw))
    assert [cells(t) for t in root.xpath("//div[@class='whole']/table")] == [
        [[f"{name}{r}.{i} é" for i in range(n)] for r in range(3)] for name, n in (("a", 16), ("b", 9))]
    assert len(root.xpath("//table[starts-with(@class, 'part')]")) == 5 and root.text_content().count("After.") == 1
    ed.write_epub("2026-12-25", *ed.read_epub(tmp_path / "e.epub"), tmp_path / "again.epub")     # as when an article is added or removed
    with zipfile.ZipFile(tmp_path / "again.epub") as z:
        assert ed.for_browser(z.read("OEBPS/article1.xhtml")) == ed.for_browser(raw)


def test_the_whole_table_is_uploaded_to_the_page_but_not_in_the_book(monkeypatch):
    path = ed.DATA / "editions" / "2026-12-25.epub"
    path.parent.mkdir(parents=True, exist_ok=True)
    body = article_with(PROSE + "<table><tr>" + "".join(f"<td>c{i}</td>" for i in range(16)) + "</tr></table>Loose words.<p>After.</p>" + PROSE)
    ed.write_epub("2026-12-25", [{"title": "T", "source": "S", "url": "https://a.example/", "minutes": 1, "body": body, "images": {}}], [], path)
    sent = {}
    monkeypatch.setenv("EDITION_URL", "https://daily.example")
    monkeypatch.setattr(ed, "send", lambda address, body=None, *a, **k: sent.update({address.rsplit("/", 1)[-1]: body}) or ({}, b""))
    ed.upload()
    assert b'class="whole"' in sent["article1.xhtml"] and sent["edition.epub"] == path.read_bytes()
    assert b"whole" not in zipfile.ZipFile(path).read("OEBPS/article1.xhtml")
    content = etree.fromstring(sent["feed.xml"]).findtext(".//{*}entry/{*}content")
    feed = lxml.html.fromstring(content)
    table, = feed.iter("table")
    assert cells(table) == [[f"c{i}" for i in range(16)]] and table.getparent().get("style") == "overflow-x:auto"
    assert content.count("Loose words.") == content.count("After.") == 1


def test_a_wide_table_with_merged_cells_is_left_whole():
    body = lxml.html.fromstring("<div><table><tr><th colspan='2'>a</th>" + "<th>b</th>" * 9 + "</tr><tr>" + "<td>c</td>" * 10 + "</tr></table></div>")
    ed.split_wide(body)
    assert len(list(body.iter("table"))) == 1


def test_a_page_that_hides_itself_until_its_script_runs_is_read():
    raw = f"<html><head><title>Post</title></head><body style='visibility:hidden'><article><h1>Post</h1>{PROSE * 3}</article></body></html>".encode()
    item = {"url": "https://hide.test/a", "title": "", "source": "s", "body": "", "feed_only": 0, "published": None}
    assert "Plain readable words" in ed.load_article(item, lambda url: (url, raw))["body"].text_content()
