#!/usr/bin/env python3
"""A small daily edition: a few good articles, then it ends. See README.md."""
import argparse, base64, calendar, copy, datetime as dt, functools, gzip, hashlib, hmac, html, io, ipaddress, json, os, plistlib, re, secrets, socket
import sqlite3, subprocess, sys, threading, time, traceback, urllib.error, urllib.request, uuid, zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, parse_qsl, quote, urlencode, urljoin, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

import feedparser
import lxml.html
import resvg_py
from lxml import etree
from PIL import Image
from readability import Document

ROOT = Path(__file__).resolve().parent
DATA = Path(os.environ.get("EDITION_DATA", ROOT / "data"))
SOURCES = Path(os.environ.get("EDITION_SOURCES", ROOT / "sources.txt"))
BUILD_AT = dt.time(5, 30)
ZONE = ZoneInfo("America/New_York")           # whose mornings the job on GitHub goes by
MIN_TEXT = 400                                # shorter pages are treated as "not an article"
MIN_WORDS = 200                               # new posts with fewer are blurbs for a podcast or video
MAX_TRIES = 3
PORT = 8321
AGENT_FILE = Path.home() / "Library/LaunchAgents/local.no-doomscroll.edition.plist"
MOST_COLUMNS = 7                              # a table with more is cut into several
MOST_TRIED = 40                               # posts looked at for one edition, so a hunt for short ones ends
PAUSE = 1                                     # seconds to wait after a page that "only:" turned down
AGENT = "Mozilla/5.0 (compatible; daily-edition/1.0)"


# ---------- fetching ----------

def check_public(url):
    """Refuse anything but public web pages, so a saved link can't read the home network."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError(f"not a web address: {url}")
    for info in socket.getaddrinfo(parts.hostname, parts.port or 443, type=socket.SOCK_STREAM):
        if not ipaddress.ip_address(info[4][0].split("%")[0]).is_global:
            raise ValueError(f"not a public address: {url}")


class PublicRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_public(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url, limit=15_000_000):
    """Return (final address, bytes)."""
    check_public(url)
    url = quote(url, safe=":/?#[]@!$&'()*+,;=%~")
    req = urllib.request.Request(url, headers={"User-Agent": AGENT, "Accept": "*/*"})
    with urllib.request.build_opener(PublicRedirects).open(req, timeout=30) as r:
        body = r.read(limit + 1)
        if len(body) > limit:
            raise ValueError(f"too large: {url}")
        return r.geturl(), body


def parse_page(raw):
    """Parse a web page. lxml reads one that doesn't declare its encoding as Latin-1, so try UTF-8 before that."""
    if not re.search(rb"<meta[^>]+charset", raw, re.I):
        try:
            raw.decode("utf-8")
            return lxml.html.fromstring(raw, parser=lxml.html.HTMLParser(encoding="utf-8"))
        except UnicodeDecodeError:
            pass
    return lxml.html.fromstring(raw)


def canonical(url):
    p = urlsplit(url.strip())
    query = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
             if not k.lower().startswith("utm_") and k.lower() not in ("fbclid", "gclid")]
    return urlunsplit((p.scheme.lower(), p.netloc.lower(), p.path or "/", urlencode(query), ""))


# ---------- sources ----------

# The lines at the top of sources.txt: what each is when missing, and the lowest and highest it can be.
# The minutes are reading time, and 0 there means no limit.
SETTINGS = {"articles": (10, 1, 30), "max article minutes": (15, 0, 999), "max total minutes": (45, 0, 999)}


def setting_line(name):
    return re.compile(rf"^[ \t]*{name}[ \t]*:(.*)$", re.I | re.M)


def settings(text):
    found = {}
    for name, (usual, low, high) in SETTINGS.items():
        m = setting_line(name).search(text)
        value = m[1].strip() if m else str(usual)
        if not re.fullmatch(r"[0-9]{1,3}", value) or not low <= int(value) <= high:
            raise ValueError(f"{name} must be a whole number from {low} to {high}, not \"{value}\"")
        found[name] = int(value)
    return found


def set_setting(text, name, value):
    """Change only this setting's line, adding it at the top if there is none."""
    line, pattern = f"{name}: {value.strip()}", setting_line(name)
    settings(line)
    return pattern.sub(line, text, count=1) if pattern.search(text) else f"{line}\n{text}"


def parse_sources(text):
    found = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or any(setting_line(n).match(line) for n in SETTINGS):
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) == 1:
            parts = [urlsplit(parts[0]).hostname or parts[0], parts[0]]
        if urlsplit(parts[1]).scheme not in ("http", "https"):
            raise ValueError(f"no web address in this line: {line}")
        only = next((p[5:].strip() for p in parts[2:] if p.lower().startswith("only:")), None)
        if only == "":
            raise ValueError(f"no label after \"only:\" in this line: {line}")
        found.append({"name": parts[0], "url": parts[1], "feed_only": "feed" in parts[2:], "only": only})
    return found


def looks_like_post(path):
    """Tell /blog/back-to-the-monolith from a category such as /blog/core-platform."""
    slug = path.rstrip("/").rsplit("/", 1)[-1]
    return slug.count("-") >= 2 or bool(re.search(r"/20\d\d/", path))


def discover(source, get=fetch):
    """List a source's posts, newest first, as dicts of url, title, published, body."""
    base, raw = get(source["url"])
    feed = feedparser.parse(raw)
    if not feed.entries:
        page = parse_page(raw)
        for link in page.xpath("//link[@rel='alternate'][contains(@type,'rss') or contains(@type,'atom')]/@href"):
            try:
                feed = feedparser.parse(get(urljoin(base, link))[1])
            except (OSError, ValueError):
                continue
            if feed.entries:
                break
    posts = []
    if feed.entries:
        for e in feed.entries:
            if not e.get("link"):
                continue
            when = e.get("published_parsed") or e.get("updated_parsed")
            body = e.content[0].value if e.get("content") else e.get("summary", "")
            posts.append({"url": canonical(urljoin(base, e.link)), "title": e.get("title", ""),
                          "published": calendar.timegm(when) if when else None, "body": body})
        return posts
    home, seen = urlsplit(base), set()
    prefix = home.path.rstrip("/") + "/"
    for a in page.xpath("//a[@href]"):
        p = urlsplit(urljoin(base, a.get("href")))
        url = canonical(urlunsplit((p.scheme, p.netloc, p.path, "", "")))
        if p.netloc != home.netloc or not p.path.startswith(prefix) or url in seen:
            continue
        if looks_like_post(p.path):
            seen.add(url)
            posts.append({"url": url, "title": " ".join(a.text_content().split())[:200],
                          "published": None, "body": ""})
    return posts


# ---------- the queue ----------

def db():
    DATA.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DATA / "edition.db", timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("""create table if not exists items(
        url text primary key, source text, title text, body text default '', feed_only int default 0,
        published real, first_seen real, pos int default 0, saved_on text,
        tries int default 0, edition text)""")
    have = {row["name"] for row in con.execute("pragma table_info(items)")}
    # label and label_ok: the "only:" label the page was checked for, and the answer. minutes: how long it takes to read.
    # trouble: why a saved article couldn't be read, in plain words.
    for column in ("label text", "label_ok int", "minutes int", "trouble text"):
        if column.split()[0] not in have:
            con.execute(f"alter table items add column {column}")
    return con


def save(url, today=None, title=""):
    """Queue one article for the next day's reading. False if it is already waiting."""
    url = canonical(url)
    if urlsplit(url).scheme not in ("http", "https") or not urlsplit(url).hostname:
        raise ValueError("That is not a web address.")
    today = (today or dt.date.today()).isoformat()
    con = db()
    with con:
        row = con.execute("select saved_on, edition, tries from items where url=?", (url,)).fetchone()
        if row and row["saved_on"] and not row["edition"] and row["tries"] < MAX_TRIES:
            return False
        con.execute("""insert into items(url, source, title, first_seen, saved_on) values(?,?,?,?,?)
            on conflict(url) do update set saved_on=excluded.saved_on, edition=null, tries=0, feed_only=0,
            trouble=null, title=coalesce(nullif(items.title, ''), excluded.title)""",
            (url, "Saved by you", title, time.time(), today))
    return True


def refresh(con, sources, get=fetch):
    problems = []
    for s in sources:
        try:
            posts = discover(s, get)
            if not posts:
                problems.append(f"{s['name']}: no posts found")
        except Exception as e:                # one broken site must not stop the edition
            problems.append(f"{s['name']}: {e}")
            continue
        now = time.time()                     # the same for all, so undated posts keep the page's order
        with con:
            for pos, p in enumerate(posts):
                con.execute("""insert or ignore into items
                    (url, source, title, body, feed_only, published, first_seen, pos) values(?,?,?,?,?,?,?,?)""",
                    (p["url"], s["name"], p["title"], p["body"], s["feed_only"],
                     p["published"], now, pos))
    return problems


def candidates(con, sources, allowed=lambda source, item: True, longest=None):
    """Take one from each source in turn, starting with whichever was used longest ago.
    A post that isn't allowed (False) is passed over for the source's next one; None ends the source's turn."""
    queues = []
    for i, s in enumerate(sources):
        last = con.execute("select max(edition) from items where source=? and saved_on is null and edition not in ('removed', 'short')",
                           (s["name"],)).fetchone()[0]
        rows = con.execute("""select * from items where source=? and saved_on is null and edition is null
            and tries<? and not (label is ? and label_ok is 0) and coalesce(minutes, 0)<=? order by coalesce(published, first_seen) desc, pos""",
            (s["name"], MAX_TRIES, plain(s["only"]) if s.get("only") else "", longest or 10**9)).fetchall()
        queues.append((last or "", i, s, rows))
    queues = [q[2:] for q in sorted(queues, key=lambda q: q[:2])]
    while any(rows for _, rows in queues):
        for s, rows in queues:
            while rows:
                item = rows.pop(0)
                answer = allowed(s, item)
                if answer:
                    yield item
                if answer is not False:
                    break


# ---------- labels ----------

def plain(text):
    return " ".join(text.split()).casefold()


def has_label(raw, label):
    """Whether a post's page carries this label, or one of several with commas between them, as its own. Only the
    space around the post's title counts, because menus and cards for related posts show labels too."""
    page = parse_page(raw)
    labels = {plain(part) for part in label.split(",")} - {""}
    if labels.intersection(map(plain, page.xpath("//meta[@property='article:section' or @property='article:tag']/@content"))):
        return True
    heads = page.xpath("//h1")
    if not heads:
        return False
    title = plain(" ".join(page.xpath("//title/text() | //meta[@property='og:title']/@content")))
    head = next((h for h in heads if plain(h.text_content()) and plain(h.text_content()) in title), heads[0])
    around = head
    while around.tag != "header" and around.getparent() is not None:
        up = around.getparent()
        if up.tag != "header" and (up.tag == "body" or len(up.xpath(".//h1 | .//h2 | .//h3")) > 1
                                   or any(len(p.text_content()) > 200 for p in up.xpath(".//p"))):
            break                             # past the title's block and into the article
        around = up
    if any(plain(el.text_content()).strip(" ,") in labels
           for el in around.xpath(".//*[not(ancestor-or-self::nav or ancestor-or-self::h1)]")):
        return True
    # Some sites put the category link in a short line of its own, just above the article.
    above = around.xpath("ancestor-or-self::*[ancestor::main]/preceding-sibling::*[not(self::nav or self::header)]")
    if any(plain(a.text_content()).strip(" ,") in labels for line in above
           if len(line.text_content()) < 200 and not line.xpath(".//h1 | .//h2 | .//h3 | .//nav")
           for a in line.xpath("descendant-or-self::a[contains(@href, '/category/')]")):
        return True
    # Others link the post's topics in a column beside the text. The nearest box with a heading must then be the article
    # itself, with the title or long paragraphs in it, and not a card for another post.
    for a in page.xpath("//main//a[contains(@href, '/topic/')][not(ancestor::nav or ancestor::footer or ancestor::aside)]"):
        if plain(a.text_content()).strip(" ,") in labels:
            box = next((up for up in a.iterancestors() if up.xpath(".//h1 | .//h2 | .//h3 | .//h4")), None)
            if box is not None and (head in box.iter("h1") or any(len(p.text_content()) > 200 for p in box.iter("p"))):
                return True
    return False


# ---------- articles ----------

KEEP = set("""p div h1 h2 h3 h4 h5 h6 ul ol li dl dt dd blockquote pre code em strong b i u s sub sup a
img figure figcaption table thead tbody tfoot tr td th caption br hr span""".split())
DROP = set("""script style noscript iframe object embed form button input select textarea svg canvas video
audio nav link meta head title template""".split())
ATTRS = {"a": ("href",), "img": ("src", "alt", "title"), "td": ("colspan", "rowspan"), "th": ("colspan", "rowspan")}


def image_address(el, base):
    src = el.get("data-src") or el.get("data-original") or el.get("src") or ""
    if (not src or src.startswith("data:")) and (el.get("srcset") or el.get("data-srcset")):
        src = (el.get("srcset") or el.get("data-srcset")).split()[0].rstrip(",")
    return "" if not src or src.startswith("data:") else urljoin(base, src)


def prepare(page):
    """Readability drops headings, code and pictures because of the wrappers around them, so remove those first."""
    for el in page.xpath("//button | //template"):
        el.drop_tree()
    for el in page.xpath("/html | //body"):    # some pages hide themselves until their script runs, and it drops what is hidden
        el.attrib.pop("style", None)
        el.attrib.pop("hidden", None)
    for el in page.xpath("//*[@class]"):
        if re.search(r"visually-?hidden|sr-only|screen-reader", el.get("class"), re.I):
            el.drop_tree()
    for el in page.xpath("//header[ancestor::article or ancestor::main or ancestor::section][not(.//nav)]"):
        el.drop_tag()
    for el in page.xpath("//h1 | //h2 | //h3 | //h4 | //h5 | //h6"):   # an id such as "tool-comments" counts against it
        el.attrib.pop("id", None)
        el.attrib.pop("class", None)
        for link in el.xpath(".//a[starts-with(@href, '#')]"):         # so does a link to itself
            link.drop_tag()
    for el in page.xpath("//iframe[@title][starts-with(@src, '/') and not(starts-with(@src, '//'))]"):
        note = etree.Element("p")         # a site's own interactive figure can't run in a book, but its description can
        etree.SubElement(note, "em").text = f"Interactive figure: {el.get('title')}"
        note.tail = el.tail
        el.getparent().replace(el, note)
    for el in page.xpath("//ul[../p][not(ancestor::nav or ancestor::footer or ancestor::aside)]"):
        if sum(len(squash(a.text_content())) for a in el.iter("a")) < .7 * len(squash(el.text_content())):
            el.tag = "ol"                 # it drops short bulleted lists but not numbered ones; clean() turns it back
            el.set("class", "bullets")
    alone = "//pre | //img[not(ancestor::table)] | //table[not(ancestor::table)]"
    for el in page.xpath(alone):
        text, up, inside = "".join(el.text_content().split()), el.getparent(), len(el.xpath(".//img | .//pre | .//table"))
        while up is not None and up.tag in ("div", "span", "a", "picture", "figure"):
            if "".join(up.text_content().split()) != text or len(up.xpath(".//img | .//pre | .//table")) > inside + 1:
                break
            wrapper, up = up, up.getparent()
            if wrapper.tag == "div":
                wrapper.drop_tag()
    # When a page splits its text into blocks, readability joins the blocks and loses what stood between them.
    # Attach a code block, table or picture that stands alone to the end of the text just before it.
    after = {}
    for el in page.xpath(alone):
        while el.getparent() is not None and el.getparent().tag in ("span", "a", "picture", "figure"):
            el = el.getparent()
        if el.getparent() is None or el.getparent().find("p") is not None or (el.tail or "").strip():
            continue
        before = el.xpath("preceding::text()[normalize-space()][not(ancestor::script or ancestor::style)][1]")
        blocks = before and before[0].getparent().xpath(
            "ancestor-or-self::*[self::p or self::pre or self::ul or self::ol or self::table or self::blockquote"
            " or self::figure or self::h1 or self::h2 or self::h3 or self::h4 or self::h5 or self::h6]")
        if blocks and blocks[0] not in el.iterancestors() and not (blocks[0].tail or "").strip():
            el.tail = None
            after.get(blocks[0], blocks[0]).addnext(el)
            after[blocks[0]] = el


def squash(text):
    return "".join(text.split())


def whole_text(page, found):
    """If readability's result misses over a tenth of the page's paragraphs, return the element holding them, else None."""
    for el in page.xpath("//nav | //footer | //aside | //form | //script | //style | //noscript"):
        el.drop_tree()
    for el in page.xpath("//div | //section | //ul"):
        if el.getparent() is not None and re.search(r"cookie|consent|comments|related|newsletter|footer",
                                                    f"{el.get('class')} {el.get('id')}", re.I):
            el.drop_tree()
    blocks = [(el, squash(el.text_content())) for el in page.xpath("//p | //li[not(.//p)] | //pre")]
    blocks = [(el, text) for el, text in blocks if len(text) > 60]
    found, total = squash(found), sum(len(text) for _, text in blocks)
    if sum(len(text) for _, text in blocks if text not in found) <= total / 10:
        return None
    size = {}
    for el, text in blocks:
        for up in el.iterancestors():
            size[up] = size.get(up, 0) + len(text)
    holder = page
    while True:
        inner = next((el for el in holder if size.get(el, 0) >= total * .9), None)
        if inner is None:
            return holder
        holder = inner


def tidy_title(title, sites):
    """Remove a site's name from the end of a page title."""
    for site in filter(None, sites):
        title = re.sub(rf"\s+[|·–—-]\s+{re.escape(site.strip())}\s*$", "", title, flags=re.I)
    return title


def clean(fragment, base):
    """Reduce page HTML to a <div> of plain reading markup."""
    fragment = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", fragment)
    root = lxml.html.fragment_fromstring(fragment, create_parent="div")
    for el in list(root.iter()):
        if el is root:
            continue
        if not isinstance(el.tag, str) or el.tag in DROP:
            el.drop_tree()
            continue
        if el.tag not in KEEP:
            el.drop_tag()
            continue
        if el.tag == "img":
            el.set("src", image_address(el, base))
        if el.tag == "a" and el.get("href"):
            el.set("href", urljoin(base, el.get("href")))
            if urlsplit(el.get("href")).scheme not in ("http", "https", "mailto"):
                del el.attrib["href"]
        if el.tag == "ol" and el.get("class") == "bullets":
            el.tag = "ul"
        for name in list(el.attrib):
            if name not in ATTRS.get(el.tag, ()):
                del el.attrib[name]
    return root


def draw_svg(raw):
    """Turn an SVG drawing into a PNG. Nothing in it is run, and nothing outside it is loaded."""
    root = etree.fromstring(raw, etree.XMLParser(resolve_entities=False, no_network=True))
    if etree.QName(root).localname != "svg":
        raise ValueError("not an SVG drawing")
    for el in list(root.iter("{*}script", "{*}foreignObject")):
        el.getparent().remove(el)
    for el in root.iter("*"):
        for name, value in el.attrib.items():
            if etree.QName(name).localname == "href" and not value.strip().startswith(("#", "data:")):
                del el.attrib[name]
    size = [re.fullmatch(r"\s*([\d.]+)(px)?\s*", root.get(side, "")) for side in ("width", "height")]
    box = re.split(r"[\s,]+", root.get("viewBox", "").strip())
    width, height = (float(m[1]) for m in size) if all(size) else (float(n) for n in box[2:4])
    if width < 40 or height < 40:
        raise ValueError("an icon")
    if root.find(".//{*}text") is not None and not has_fonts():
        raise ValueError("no fonts here to write its text with")
    return resvg_py.svg_to_bytes(svg_string=etree.tostring(root, encoding="unicode"), background="white",
                                 width=max(1, round(width * min(2, 1400 / width, 1800 / height))))


@functools.cache
def has_fonts():
    """Without any font, text is left out of a drawing with no error, so see whether a letter leaves a mark."""
    letter = '<svg xmlns="http://www.w3.org/2000/svg" width="60" height="60"><text x="10" y="50" font-size="50">H</text></svg>'
    png = resvg_py.svg_to_bytes(svg_string=letter, background="white")
    return Image.open(io.BytesIO(png)).convert("L").getextrema()[0] < 128


def split_wide(body):
    """Cut a table with too many columns for a phone or e-reader into several, each starting with its first column."""
    for table in list(body.iter("table")):
        rows = [[c for c in row if c.tag in ("td", "th")] for row in table.iter("tr")]
        columns = len(rows[0]) if rows else 0
        if (columns <= MOST_COLUMNS or any(len(row) != columns for row in rows) or table.find(".//table") is not None
                or table.xpath(".//*[@colspan or @rowspan]")):
            continue
        parts = -(-(columns - 1) // (MOST_COLUMNS - 1))
        each = -(-(columns - 1) // parts)             # about the same number in each
        for first in reversed(range(1, columns, each)):
            part = copy.deepcopy(table) if first > 1 else table
            for row in part.iter("tr"):
                for n, cell in enumerate([c for c in row if c.tag in ("td", "th")]):
                    if n and not first <= n < first + each:
                        row.remove(cell)
            part.set("class", "part more" if first > 1 else "part")
            if first > 1:
                part.tail, table.tail = table.tail, None
                for caption in part.findall("caption"):
                    part.remove(caption)
                table.addnext(part)


WIDE_CSS = """.whole{display:none}
@media (min-width:700px){.part{display:none}.whole{display:block;width:max-content;max-width:calc(100vw - 1em);overflow-x:auto;
position:relative;left:50%;transform:translateX(-50%)}.whole table{font-size:.7em}}"""


def join_parts(table):
    """Returns the table that split_wide cut, whole again, and its other parts. Changes nothing."""
    local = lambda el: etree.QName(el).localname
    rows = lambda t: [el for el in t.iter(etree.Element) if local(el) == "tr"]
    whole, others = copy.deepcopy(table), []
    whole.tail = None
    del whole.attrib["class"]
    part = table.getnext()
    while part is not None and part.get("class") == "part more":
        for row, more in zip(rows(whole), rows(part)):
            row.extend(copy.deepcopy([c for c in more if local(c) in ("td", "th")][1:]))
        others.append(part)
        part = part.getnext()
    return whole, others


def for_browser(raw):
    """An edition's page for a browser: tables that split_wide cut are also there whole, for screens with the room.
    The book itself has only the parts, as an e-reader may ignore the rule that hides one or the other."""
    if b'class="part"' not in raw:
        return raw
    root = etree.fromstring(raw)
    tag = lambda name: "{http://www.w3.org/1999/xhtml}" + name
    for table in root.xpath("//*[@class='part']"):
        whole = etree.Element(tag("div"), {"class": "whole"})
        whole.append(join_parts(table)[0])
        table.addprevious(whole)
    etree.SubElement(root.find(tag("head")), tag("style")).text = WIDE_CSS
    return etree.tostring(root, encoding="utf-8", xml_declaration=True, doctype="<!DOCTYPE html>")


def shrink(raw):
    """Return (extension, bytes) in a format every reader can show."""
    if re.match(rb"(\xef\xbb\xbf)?\s*<(svg|\?xml|!--|!DOCTYPE svg)", raw):
        raw = draw_svg(raw)
    im = Image.open(io.BytesIO(raw))
    im.seek(0)
    if im.width < 40 or im.height < 40:
        raise ValueError("tracking pixel or icon")
    im.thumbnail((1400, 1800))
    out = io.BytesIO()
    if im.mode in ("P", "L", "1", "LA", "RGBA"):
        rgba = im.convert("RGBA")
        page = Image.new("RGB", im.size, "white")
        page.paste(rgba, mask=rgba.getchannel("A"))
        page.save(out, "PNG")
        return "png", out.getvalue()
    im.convert("RGB").save(out, "JPEG", quality=82)
    return "jpg", out.getvalue()


def load_article(item, get=fetch):
    """Return title, a cleaned body element and its images, or raise if it can't be read."""
    title, base = item["title"], item["url"]
    if item["feed_only"]:
        body = clean(item["body"], base)
    else:
        base, raw = get(item["url"])
        page = parse_page(raw)
        meta = page.xpath("//meta[@property='og:title']/@content")
        site = page.xpath("//meta[@property='og:site_name']/@content")
        prepare(page)
        doc = Document(etree.tostring(page, encoding="unicode", method="html"))
        body = clean(doc.summary(html_partial=True), base)
        whole = whole_text(page, body.text_content())
        if whole is not None:
            body = clean(etree.tostring(whole, encoding="unicode", method="html", with_tail=False), base)
        if len(body.text_content().strip()) < MIN_TEXT and item["body"]:
            body = clean(item["body"], base)
        if len(body.text_content().strip()) < MIN_TEXT:
            raise ValueError("no readable article on the page")
        title = item["title"] if item["published"] and item["title"] else (meta[0] if meta else doc.short_title())
        title = tidy_title(title, [*site, item["source"]])
        first = next(body.iter("h1", "h2"), None)    # the edition prints the title itself
        if first is not None and first.text_content().split() == title.split():
            first.drop_tree()
    images = {}
    for img in list(body.iter("img")):
        try:
            ext, data = shrink(get(img.get("src"))[1])
        except Exception:                     # a missing picture shouldn't lose the article
            img.drop_tree()
            continue
        name = f"{uuid.uuid5(uuid.NAMESPACE_URL, img.get('src')).hex[:12]}.{ext}"
        images[name] = data
        img.set("src", f"images/{name}")
        img.set("alt", img.get("alt") or "")
        if item["feed_only"] and img.get("title"):   # xkcd's hidden joke, which e-readers can't show
            note = etree.Element("p")
            etree.SubElement(note, "em").text = img.get("title")
            note.tail, img.tail = img.tail, None
            img.addnext(note)
    if item["feed_only"] and not images and not body.text_content().strip():
        raise ValueError("the feed entry is empty")
    words = len(body.text_content().split())
    split_wide(body)
    return {"title": " ".join((title or item["url"]).split()), "source": item["source"], "url": item["url"],
            "body": body, "images": images, "words": words, "minutes": max(1, round(words / 230))}


# ---------- the edition file ----------

CSS = """body{font-family:Georgia,serif;line-height:1.55;max-width:42em;margin:0 auto;padding:1em}
img{max-width:100%;height:auto}pre{white-space:pre-wrap;font-size:.85em}h1{line-height:1.2}h1,h2,h3,h4{text-align:left}
.by{color:#666;font-size:.9em}li{margin:.5em 0}
table{border-collapse:collapse;font-size:.75em;line-height:1.35;margin:1em 0}
td,th{border:1px solid #999;padding:.3em;text-align:left;vertical-align:top}
figure{margin:1em 0}
@media (max-width:480px){table{display:block;overflow-x:auto;font-size:.72em}}
@media (prefers-color-scheme:dark){body{background:#161616;color:#ddd}a{color:#9bf}.by{color:#999}}"""


def xhtml(title, inner):
    return ('<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE html>\n'
            '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops"><head>'
            '<meta charset="utf-8"/><meta name="viewport" content="width=device-width, initial-scale=1"/>'
            f'<title>{html.escape(title)}</title><link rel="stylesheet" href="style.css"/></head>'
            f'<body>{inner}</body></html>')


def edition_title(eid):
    d = dt.date.fromisoformat(eid)
    return f"{d:%A}, {d.day} {d:%B %Y}"


def write_epub(eid, articles, problems, path):
    e, title = html.escape, edition_title(eid)
    files, manifest, spine, contents = {}, [], [], []
    for n, a in enumerate(articles, 1):
        name = f"article{n}.xhtml"
        nxt = (f'<a href="article{n + 1}.xhtml">Next: {e(articles[n]["title"])}</a>' if n < len(articles)
               else "That's everything. Enjoy the rest of your day.")
        body = etree.tostring(a["body"], encoding="unicode", method="xml", with_tail=False)
        files[name] = xhtml(a["title"], f'<h1>{e(a["title"])}</h1><p class="by">{e(a["source"])} · '
                            f'{a["minutes"]} min · <a href="{e(a["url"])}">original</a></p>{body}<hr/><p>{nxt}</p>')
        manifest.append(f'<item id="a{n}" href="{name}" media-type="application/xhtml+xml"/>')
        spine.append(f'<itemref idref="a{n}"/>')
        contents.append((name, a))
        for img, data in a["images"].items():
            if f"images/{img}" not in files:
                kind = "image/png" if img.endswith("png") else "image/jpeg"
                manifest.append(f'<item id="i{img.split(".")[0]}" href="images/{img}" media-type="{kind}"/>')
            files[f"images/{img}"] = data
    rows = "".join(f'<li><a href="{f}">{e(a["title"])}</a></li>' for f, a in contents)
    files["nav.xhtml"] = xhtml(title, f'<nav epub:type="toc"><h1>{e(title)}</h1><ol>{rows}</ol></nav>')
    listing = "".join(f'<li><a href="{f}">{e(a["title"])}</a><br/><span class="by">{e(a["source"])} · '
                      f'{a["minutes"]} min</span></li>' for f, a in contents)
    trouble = ('<p class="by">Not in this edition: ' + e("; ".join(problems)) + "</p>") if problems else ""
    count, minutes = len(articles), sum(a["minutes"] for a in articles)
    total = f'<p class="by">{count} article{"s" * (count != 1)}, about {minutes} min</p>'
    files["front.xhtml"] = xhtml(title, f"<h1>{e(title)}</h1>{total}<ol>{listing}</ol>{trouble}")
    files["style.css"] = CSS
    points = "".join(f'<navPoint id="n{n}" playOrder="{n}"><navLabel><text>{e(a["title"])}</text></navLabel>'
                     f'<content src="{f}"/></navPoint>' for n, (f, a) in enumerate(contents, 1))
    uid = f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, 'daily-edition/' + eid)}"
    files["toc.ncx"] = ('<?xml version="1.0" encoding="utf-8"?><ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" '
                        f'version="2005-1"><head><meta name="dtb:uid" content="{uid}"/></head>'
                        f'<docTitle><text>{e(title)}</text></docTitle><navMap>{points}</navMap></ncx>')
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    files["content.opf"] = (
        '<?xml version="1.0" encoding="utf-8"?><package xmlns="http://www.idpf.org/2007/opf" version="3.0" '
        'unique-identifier="id"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
        f'<dc:identifier id="id">{uid}</dc:identifier><dc:title>{e(title)}</dc:title><dc:language>en</dc:language>'
        f'<dc:creator>Daily Edition</dc:creator><meta property="dcterms:modified">{now}</meta></metadata><manifest>'
        '<item id="front" href="front.xhtml" media-type="application/xhtml+xml"/>'
        '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
        '<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>'
        '<item id="css" href="style.css" media-type="text/css"/>'
        f'{"".join(manifest)}</manifest><spine toc="ncx"><itemref idref="front"/>{"".join(spine)}</spine></package>')
    tmp = path.with_suffix(".tmp")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("mimetype", "application/epub+zip", zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml",
                   '<?xml version="1.0"?><container version="1.0" '
                   'xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile '
                   'full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
        for name, data in files.items():
            z.writestr(f"OEBPS/{name}", data)
    tmp.replace(path)


BUILDING = threading.Lock()


def in_plain_words(e):
    """Why an article couldn't be read, for its reader."""
    if isinstance(e, urllib.error.HTTPError):
        return ("the site turned the edition away" if e.code in (401, 403, 429) else
                "the page isn't there any more" if e.code in (404, 410) else "the site had a problem")
    if isinstance(e, OSError):
        return "the site couldn't be reached"
    return "there's no readable article on the page" if "no readable article" in str(e) else "the page couldn't be read"


def build(today=None, get=fetch, force=False, include_today=False, more=False):
    """Make the day's edition. Returns its path, or None when there is nothing to read."""
    today = today or dt.date.today()
    eid = today.isoformat()
    path = DATA / "editions" / f"{eid}.epub"
    with BUILDING:
        if path.exists() and not force and not more:
            return path
        path.parent.mkdir(parents=True, exist_ok=True)
        text = SOURCES.read_text()
        sources, limits = parse_sources(text), settings(text)
        con = db()
        if force:                             # put this edition's articles back before remaking it
            with con:
                con.execute("update items set edition=null where edition=?", (eid,))
        articles, problems = read_epub(path) if more else ([], refresh(con, sources, get))
        there = len(articles)
        cutoff = (today + dt.timedelta(days=1 if include_today else 0)).isoformat()
        saved = [] if more else con.execute("""select * from items where saved_on<? and edition is null and tries<?
            order by first_seen""", (cutoff, MAX_TRIES)).fetchall()
        used = []
        passed, turned_down, full, tried = set(), {}, set(), []

        def failed(item, e):
            with con:
                con.execute("update items set tries=tries+1, trouble=? where url=?", (in_plain_words(e), item["url"]))
            problems.append(f"{item['title'] or item['url']}: {e}")

        def left():
            """Reading minutes still free. Saved articles that fill the edition leave one, enough for a comic."""
            if not limits["max total minutes"]:
                return 10**9
            free = limits["max total minutes"] - sum(a["minutes"] for a in articles)
            return max(free, 1) if kept and len(articles) == len(kept) else free

        def allowed(source, item):
            """Load the article and keep it if it has the source's "only:" label and is neither a blurb nor too long.
            What was learned is remembered, so a page that isn't wanted is fetched only once."""
            if source["name"] in full or (item["minutes"] or 0) > left() or len(tried) >= MOST_TRIED:
                full.add(source["name"])          # its next post waits for another day
                return None
            tried.append(item["url"])
            try:
                pages = {}
                if source["only"]:
                    pages[item["url"]] = get(item["url"])
                    ok = has_label(pages[item["url"]][1], source["only"])
                    with con:
                        con.execute("update items set label=?, label_ok=? where url=?",
                                    (plain(source["only"]), int(ok), item["url"]))
                    if not ok:
                        turned_down.setdefault(source["name"], []).append(item["url"])
                        time.sleep(PAUSE)
                        return False
                    passed.add(source["name"])
                article = load_article(item, lambda url: pages.pop(url, None) or get(url))
            except Exception as e:
                if isinstance(e, urllib.error.HTTPError) and e.code in (401, 403, 429):
                    full.add(source["name"])      # the site is turning us away: leave it alone until tomorrow
                    if not any(p.startswith(f"{source['name']}: ") for p in problems):
                        problems.append(f"{source['name']}: {e}")
                    return None
                return failed(item, e)
            with con:
                con.execute("update items set minutes=? where url=?", (article["minutes"], item["url"]))
            if not item["feed_only"] and article["words"] < MIN_WORDS:
                with con:
                    con.execute("update items set edition='short' where url=?", (item["url"],))
                time.sleep(PAUSE)
                return False
            if limits["max article minutes"] and article["minutes"] > limits["max article minutes"]:
                time.sleep(PAUSE)
                return False
            if article["minutes"] > left():
                full.add(source["name"])
                return None
            articles.append(article)
            used.append(item["url"])
            return True

        def label_trouble(source):
            """Tell a source with nothing new from one whose label is wrong or has disappeared from the site."""
            rows = con.execute("""select url, label_ok from items where source=? and label=?
                order by label_ok desc, coalesce(published, first_seen) desc, pos""",
                (source["name"], plain(source["only"]))).fetchall()
            if not rows:
                return None
            if not rows[0]["label_ok"]:
                return f"no post has the label \"{source['only']}\" ({len(rows)} checked)"
            try:                                  # look again at a post that did have it
                if has_label(get(rows[0]["url"])[1], source["only"]):
                    return None
            except Exception:
                return None
            with con:                             # today's answers can't be trusted, so check those posts again
                con.executemany("update items set label=null, label_ok=null where url=?",
                                [(url,) for url in turned_down.get(source["name"], [])])
            return f"posts no longer show the label \"{source['only']}\""

        for item in saved:
            try:
                articles.append(load_article(item, get))
                used.append(item["url"])
            except Exception as e:
                failed(item, e)
            else:
                with con:
                    con.execute("update items set title=?, minutes=? where url=?",
                                (articles[-1]["title"], articles[-1]["minutes"], item["url"]))
        kept = articles[there:]
        room = there < limits["articles"] and left() > 0
        for n, _ in enumerate(candidates(con, sources, allowed, limits["max article minutes"]) if room else (), 1):
            if there + n >= limits["articles"] or left() <= 0:   # stop before the next post's page is fetched
                break
        for s in sources:
            if not more and s["only"] and s["name"] not in passed and (trouble := label_trouble(s)):
                problems.append(f"{s['name']}: {trouble}")
        for p in problems:
            print("  skipped", p, file=sys.stderr)
        if not articles:
            return None
        if more and not used:
            return path
        write_epub(eid, articles, problems, path)
        with con:
            con.executemany("update items set edition=? where url=?", [(eid, u) for u in used])
        return path


def top_up(day=None, get=fetch):
    """Add new articles after the ones an edition already has, up to the current limits."""
    day = day or dt.date.today()
    if not (DATA / "editions" / f"{day}.epub").exists():
        raise ValueError(f"there is no edition for {day}")
    return build(day, get, more=True)


def read_epub(path):
    """The articles and problems that write_epub was given."""
    articles, problems = [], []
    with zipfile.ZipFile(path) as z:
        def body_of(name):
            root = etree.fromstring(z.read(f"OEBPS/{name}"))
            for el in root.iter(etree.Element):
                el.tag = etree.QName(el).localname
            etree.cleanup_namespaces(root)
            return root.find("body")
        front = body_of("front.xhtml")
        for p in front.findall("p"):
            if p.text.startswith("Not in this edition: "):
                problems.append(p.text.removeprefix("Not in this edition: "))
        for n in range(1, len(front.findall("ol/li")) + 1):
            page = body_of(f"article{n}.xhtml")
            by, body = page.find("p"), page.find("div")
            source, minutes = re.fullmatch(r"(.*) · (\d+) min · ", by.text, re.S).groups()
            names = {img.get("src")[7:] for img in body.iter("img")}
            articles.append({"title": page.findtext("h1"), "source": source, "minutes": int(minutes),
                             "url": by.find("a").get("href"), "body": body,
                             "images": {name: z.read(f"OEBPS/images/{name}") for name in sorted(names)}})
    return articles, problems


def remove(url, day=None):
    """Take one article out of an edition, leaving the others as they are, and keep it out of later ones."""
    eid, url = (day or dt.date.today()).isoformat(), canonical(url)
    path = DATA / "editions" / f"{eid}.epub"
    with BUILDING:
        if not path.exists():
            raise ValueError(f"there is no edition for {eid}")
        articles, problems = read_epub(path)
        gone = [a for a in articles if a["url"] == url]
        if not gone:
            raise ValueError(f"that article is not in the edition for {eid}")
        if len(articles) == 1:
            raise ValueError("that is the only article in the edition")
        write_epub(eid, [a for a in articles if a["url"] != url], problems, path)
        con = db()
        with con:
            con.execute("update items set edition='removed' where url=?", (url,))
    return gone[0]["title"]


# ---------- web page, KOReader catalog and saving ----------

def editions():
    return sorted((DATA / "editions").glob("????-??-??.epub"), reverse=True)


def catalog():
    entries = []
    for p in editions()[:30]:
        when = dt.datetime.fromtimestamp(p.stat().st_mtime, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        entries.append(f'<entry><title>{html.escape(edition_title(p.stem))}</title><id>edition:{p.stem}</id>'
                       f'<updated>{when}</updated><author><name>Daily Edition</name></author>'
                       '<link rel="http://opds-spec.org/acquisition" type="application/epub+zip" '
                       f'href="/download/{p.name}"/></entry>')
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return ('<?xml version="1.0" encoding="utf-8"?><feed xmlns="http://www.w3.org/2005/Atom"><id>edition:catalog</id>'
            f'<title>Daily Edition</title><updated>{now}</updated><link rel="self" href="/opds" '
            'type="application/atom+xml;profile=opds-catalog;kind=acquisition"/>' + "".join(entries) + "</feed>")


def page(title, inner):
    return ('<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<title>{html.escape(title)}</title><style>{CSS} input,textarea{{width:100%;box-sizing:border-box;'
            f'font-size:1em;padding:.5em}}button{{font-size:1em;padding:.5em 1em;margin:.5em 0}}</style></head>'
            f'<body>{inner}</body></html>')


def home():
    items = editions()
    out = ["<h1>Daily Edition</h1>"]
    for i, p in enumerate(items[:14]):
        link = f'<a href="/read/{p.stem}/front.xhtml">{edition_title(p.stem)}</a>'
        out.append(f"<h2>{link}</h2><h3>Earlier</h3>" if i == 0 else f"<p>{link}</p>")
    if not items:
        out.append("<p>The first edition hasn't been made yet.</p>")
    out.append('<hr><p><a href="/save">Save an article for tomorrow</a> · <a href="/sources">Sources</a></p>')
    return page("Daily Edition", "".join(out))


def save_form(url="", note=""):
    return page("Save for tomorrow", f"<h1>Save for tomorrow</h1><p>{html.escape(note)}</p>"
                '<form method="post" action="/save"><input name="url" type="url" required placeholder="https://" '
                f'value="{html.escape(url)}"><button>Save</button></form><p><a href="/">Back</a></p>')


def sources_form(text, note=""):
    try:
        now = settings(text)
    except ValueError as e:
        now, note = {name: usual for name, (usual, _, _) in SETTINGS.items()}, note or str(e)
    labels = {"articles": "Most new articles in an edition", "max article minutes": "Longest new article, in minutes (0 for any length)",
              "max total minutes": "Whole edition, in minutes (0 for no limit)"}
    numbers = "".join(f'<p><label>{labels[name]}<input name="{name}" type="number" min="{low}" max="{high}" required '
                      f'value="{now[name]}"></label></p>' for name, (_, low, high) in SETTINGS.items())
    return page("Sources", f"<h1>Sources</h1><p>{html.escape(note)}</p><form method='post' action='/sources'>{numbers}"
                '<button>Save numbers</button></form><form method="post" action="/sources">'
                f'<textarea name="text" rows="16">{html.escape(text)}</textarea><button>Save sources</button></form>'
                '<p><a href="/">Back</a></p>')


def kept_secret(name, make):
    """A secret made on first use and kept in data/ where only you can read it."""
    path = DATA / name
    if not path.exists():
        DATA.mkdir(parents=True, exist_ok=True)
        with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
            f.write(make() + "\n")
    return path.read_text().strip()


def password():
    """The password other devices on this network need."""
    letters = "abcdefghjkmnpqrstuvwxyz23456789"         # none that look alike
    return kept_secret("password.txt", lambda: "-".join(
        "".join(secrets.choice(letters) for _ in range(4)) for _ in range(3)))


def may_enter(client, host, header, secret):
    """This computer may read without a password, but only under its own name: a website can point its name here."""
    if ipaddress.ip_address(client).is_loopback and (host or "").rsplit(":", 1)[0] in ("localhost", "127.0.0.1"):
        return True
    kind, _, value = (header or "").partition(" ")
    try:
        sent = base64.b64decode(value, validate=True)
    except ValueError:
        return False
    return kind.lower() == "basic" and hmac.compare_digest(sent, f"reader:{secret}".encode())


# ---------- the copy on Cloudflare ----------

UPLOAD_AGAIN = dt.timedelta(minutes=10)


def reader_password():
    """The password for the Cloudflare address: three random words, which are easy to type on a Kindle."""
    def words():
        known = [w for w in Path("/usr/share/dict/words").read_text().split() if re.fullmatch("[a-z]{4,5}", w)]
        return "-".join(secrets.choice(known) for _ in range(3))
    return kept_secret("cloudflare-password.txt", words)


def upload_token():
    """What lets this computer, and nothing else, add editions there."""
    return os.environ.get("EDITION_UPLOAD_TOKEN") or kept_secret("cloudflare-upload-token.txt", lambda: secrets.token_urlsafe(32))


def cloud_address():
    """Where the copy is, or None when Cloudflare isn't set up."""
    place = DATA / "cloudflare-url.txt"
    base = os.environ.get("EDITION_URL") or (place.read_text() if place.exists() else "")
    base = base.strip().rstrip("/")
    where = urlsplit(base)
    if base and where.scheme != "https" and where.hostname not in ("localhost", "127.0.0.1"):
        raise ValueError("the Cloudflare address must start with https://")
    return base or None


def send(address, body=None, method="PUT", **headers):
    """Returns (headers, bytes) of the answer."""
    req = urllib.request.Request(address, body, method=method, headers={
        "Authorization": f"Bearer {upload_token()}", "User-Agent": AGENT, "Content-Type": "application/octet-stream",
        **{k.replace("_", "-"): v for k, v in headers.items()}})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.headers, r.read()


def uploads(con):
    con.execute("create table if not exists uploads(target text, name text, primary key(target, name))")


def upload_target(base, path):
    """The address of one edition as it is now. The same book always gets the same one, on any computer."""
    return f"{base}/upload/{path.stem}/{hashlib.sha256(path.read_bytes()).hexdigest()[:12]}"


def upload():
    """Copy editions that aren't on Cloudflare yet, newest first. Returns the days copied; raises if one fails.
    Each file that arrives is noted, so a second try sends only the rest."""
    base = cloud_address()
    if not base:
        return []
    con, copied = db(), []
    uploads(con)
    for path in editions()[:7]:
        target = upload_target(base, path)
        there = {row["name"] for row in con.execute("select name from uploads where target=?", (target,))}
        if "done" in there:
            continue
        with zipfile.ZipFile(path) as z:
            pages = [n for n in z.namelist() if n.startswith("OEBPS/") and n.rsplit(".", 1)[-1] in TYPES]
            for name in ["edition.epub", *(n[6:] for n in pages), "done"]:       # "done" makes it visible
                if name in there:
                    continue
                body = b"" if name == "done" else path.read_bytes() if name == "edition.epub" else z.read(f"OEBPS/{name}")
                if name.endswith(".xhtml"):
                    body = for_browser(body)
                send(f"{target}/{name}", body)
                with con:
                    con.execute("insert or ignore into uploads values(?,?)", (target, name))
        copied.append(path.stem)
    if feed_token().exists() or os.environ.get("EDITION_URL"):   # last, so its pictures are already there
        key = feed_token().read_text().strip() if feed_token().exists() else "FEED-KEY-GOES-HERE"   # the Worker fills it in
        body, target = article_feed(base, key).encode(), f"{base}/upload/feed.xml"
        digest = hashlib.sha256(body).hexdigest()
        if not con.execute("select 1 from uploads where target=? and name=?", (target, digest)).fetchone():
            send(target, body)
            with con:
                con.execute("delete from uploads where target=?", (target,))
                con.execute("insert into uploads values(?,?)", (target, digest))
    return copied


def feed_token():
    """The file with the secret part of the feed's address. There is no feed until it exists."""
    return DATA / "cloudflare-feed-token.txt"


def article_feed(base, token):
    """The last editions as an Atom feed with one entry per article, for RSS apps.
    It has no password: its address holds a long random token, which also opens its pictures."""
    entries, seen, e = [], set(), html.escape
    for path in editions()[:7]:
        start = dt.datetime.combine(dt.date.fromisoformat(path.stem), dt.time(1)).astimezone(dt.timezone.utc)
        for n, a in enumerate(read_epub(path)[0]):
            if a["url"] in seen:
                continue
            seen.add(a["url"])
            for img in a["body"].iter("img"):
                img.set("src", f"{base}/feed/{token}/{path.stem}/{img.get('src')}")
            for table in a["body"].xpath(".//table[@class='part']"):    # whole, in a box that scrolls if the app allows it
                whole, others = join_parts(table)
                box = etree.Element("div", style="overflow-x:auto")
                box.append(whole)
                box.tail = (others or [table])[-1].tail
                for part in others:
                    part.getparent().remove(part)
                table.getparent().replace(table, box)
            body = etree.tostring(a["body"], encoding="unicode", method="html", with_tail=False)
            when = (start - dt.timedelta(minutes=n)).strftime("%Y-%m-%dT%H:%M:%SZ")   # apps show the newest first
            entries.append(f'<entry><title>{e(a["title"])}</title><id>{e(a["url"])}</id><link href="{e(a["url"])}"/>'
                           f'<published>{when}</published><updated>{when}</updated>'
                           f'<author><name>{e(a["source"])}</name></author><content type="html">'
                           + e(f'<p>{e(a["source"])} · {a["minutes"]} min</p>{body}') + '</content></entry>')
    latest = re.search("<updated>(.*?)<", entries[0])[1] if entries else "2026-01-01T00:00:00Z"
    return ('<?xml version="1.0" encoding="utf-8"?>\n<feed xmlns="http://www.w3.org/2005/Atom"><id>edition:articles</id>'
            f'<title>Daily Edition</title><updated>{latest}</updated>{"".join(entries)}</feed>')


def give_worker(name, secret):
    """Hand the Worker a secret, through stdin so it shows in no command. Needs wrangler to be signed in."""
    done = subprocess.run(["npx", "wrangler", "secret", "put", name], cwd=ROOT / "cloudflare",
                          input=secret, capture_output=True, text=True)
    if done.returncode:
        raise OSError("Cloudflare did not take the new secret. Sign in first, as README.md describes.")


def new_save_key():
    """Make the browser extension's key, ending any earlier one. Only the Worker keeps it, and shows it at /connect."""
    give_worker("SAVE_KEY", secrets.token_urlsafe(32))


def set_up_feed(new=False):
    """Give the feed its private address, or a new one that ends the old. Needs wrangler to be signed in."""
    token = feed_token().read_text().strip() if feed_token().exists() and not new else secrets.token_urlsafe(32)
    give_worker("FEED_TOKEN", token)
    fresh = feed_token().with_suffix(".new")
    fresh.unlink(missing_ok=True)
    with open(os.open(fresh, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        f.write(token + "\n")
    fresh.replace(feed_token())
    upload()


def upload_if_due(now, last_failure):
    """Copy anything new, waiting a while after a failure. The edition here is fine either way."""
    if last_failure and now - last_failure < UPLOAD_AGAIN:
        return last_failure
    try:
        for day in upload():
            print(f"copied {day} to Cloudflare", flush=True)
        return None
    except Exception as e:
        print(f"could not copy to Cloudflare, will try again: {e}", file=sys.stderr, flush=True)
        return now


# ---------- making it on GitHub ----------
# The queue, the sources and saved articles are kept on Cloudflare. Each run fetches them, and puts the queue back last.

UPLOAD_WAITS = (20, 60)                       # seconds before another try


def move_online():
    """Hand this computer's queue and sources to the job on GitHub. Refused if there already is a queue there."""
    base = cloud_address()
    try:
        send(f"{base}/upload/state", method="GET")
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
    else:
        raise OSError("there already is a queue on Cloudflare")
    send(f"{base}/upload/sources", SOURCES.read_bytes())
    send(f"{base}/upload/state/{dt.datetime.now(ZONE).date()}", gzip.compress(db().serialize()), If_Match="none")


def morning(task="make", url=None, day=None, get=fetch, example=None):
    """One run of the job: "make" the day's edition, "topup" or "remove" from it, or "rehearse" and change nothing.
    "test-write" puts the queue back as it was.
    Returns None when there was nothing to read, so the run can be reported as failed."""
    if (DATA / "edition.db").exists():
        raise ValueError("this folder already has a queue; set EDITION_DATA to an empty one")
    day, base, rehearsal = day or dt.datetime.now(ZONE).date(), cloud_address(), task == "rehearse"
    ask = lambda path: send(f"{base}/upload/{path}", method="GET")
    DATA.mkdir(parents=True, exist_ok=True)
    try:
        headers, state = ask("state")
        tag = headers["ETag"]
        (DATA / "edition.db").write_bytes(gzip.decompress(state))
    except urllib.error.HTTPError as e:
        if not rehearsal or not (e.code == 404 or example):
            raise
        tag = None
    if task == "test-write":
        send(f"{base}/upload/state/{day}", state, If_Match=tag)
        if ask("state")[1] != state:
            raise OSError("the queue read back is not the one written")
        tell_page(base, db())
        print("Written and read back unchanged.")
        return True
    con = db()
    made = lambda: con.execute("select 1 from items where edition=?", (day.isoformat(),)).fetchone()
    if task == "make" and made():
        print(f"The edition for {day} is already there.")
        return True
    while rehearsal and made():
        day += dt.timedelta(days=1)
    SOURCES.write_bytes(ask("sources")[1] if tag else example.encode())
    waiting = removals = []
    if tag:
        removals = json.loads(if_known(lambda: ask("removals")[1]) or "[]")      # before the inbox: see take_saved
        waiting = json.loads(ask("inbox")[1])
        take_saved(con, waiting, removals)
        fetch_editions(con, base, json.loads(ask("editions")[1])[:7], ask)
    if rehearsal:
        get = remembering(get)
        check_sources(get)
    if task == "topup":
        path = top_up(day, get)
    elif task == "remove":
        print("Removed:", remove(url, day))
        path = DATA / "editions" / f"{day}.epub"
    else:
        path = build(day, get)
    if path:
        articles, problems = read_epub(path)
        print(f"{day}: {len(articles)} articles, about {sum(a['minutes'] for a in articles)} min")
        for a in articles:
            print(f"  {a['minutes']} min  {a['title']} ({a['source']})")
    else:
        print("Nothing to read.")
    if rehearsal:
        print("This was a rehearsal: nothing was changed.")
        return path
    for wait in (*UPLOAD_WAITS, None):
        try:
            upload()
            break
        except OSError:
            if wait is None:
                raise
            time.sleep(wait)
    con.close()
    con = db()
    send(f"{base}/upload/state/{day}", gzip.compress(con.serialize()), If_Match=tag)
    tell_page(base, con)
    for item in waiting:
        send(f"{base}/upload/inbox/{item['id']}", method="DELETE")
    for item in removals:
        send(f"{base}/upload/removals/{item['id']}", method="DELETE")
    return path


def take_saved(con, waiting, removals=()):
    """Do what was asked on the Cloudflare page since the last run, in the order it was asked: put saved articles into
    the queue, and take removed ones out. Each counts only once, even if a run breaks off. The removals are fetched
    first, so one that arrives in between is left for the next run, never seen without the save it belongs to."""
    with con:
        con.execute("create table if not exists taken(id text primary key)")
    when = dt.datetime.fromisoformat          # a save that was put back has its first date in "at", and "asked" is newer
    asked = [(when(i.get("asked") or i["at"]), n, i) for n, group in enumerate((waiting, removals)) for i in group]
    for _, removing, item in sorted(asked, key=lambda a: a[:2]):
        if con.execute("select 1 from taken where id=?", (item["id"],)).fetchone():
            continue
        try:
            if removing:
                with con:
                    con.execute("update items set edition='removed' where url=? and saved_on is not null and edition is null",
                                (canonical(item["url"]),))
            else:
                title = item.get("title", "").encode(errors="ignore").decode()
                save(item["url"], when(item["at"]).astimezone(ZONE).date(), title)
        except ValueError as e:
            print(f"  could not {'remove' if removing else 'save'} an article: {e}", file=sys.stderr)
        with con:
            con.execute("insert into taken values(?)", (item["id"],))


def if_known(do):
    """None when the Worker is from before the saved page and doesn't know the address."""
    try:
        return do()
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise


def saved_summary(con):
    """What the Saved page shows, which can't read the queue itself. "done" is what it should no longer count."""
    con.execute("create table if not exists taken(id text primary key)")
    def rows(where, *values, order, most):
        return [{k: v for k, v in dict(r).items() if v not in (None, "")} for r in con.execute(
            f"""select url, substr(title, 1, 200) title, minutes, edition, date(saved_on, '+1 day') due, trouble
                from items where saved_on is not null and {where} order by {order} limit {most}""", values)]
    def only(found, *names):
        return [{k: r[k] for k in names if k in r} for r in found]
    day = con.execute("select max(edition) from items where edition like '____-__-__'").fetchone()[0]
    return {
        "day": day,
        "waiting": only(rows("edition is null and tries<?", MAX_TRIES, order="saved_on, first_seen", most=300),
                        "url", "title", "minutes", "due", "trouble"),
        "failed": only(rows("edition is null and tries>=?", MAX_TRIES, order="saved_on desc, first_seen desc", most=10),
                       "url", "title", "trouble"),
        "delivered": only(rows("edition like '____-__-__'", order="edition desc, first_seen desc", most=30),
                          "url", "title", "minutes", "edition"),
        "done": [r[0] for r in con.execute("select id from taken order by rowid desc limit 300")],
    }


def tell_page(base, con):
    if_known(lambda: send(f"{base}/upload/saved", json.dumps(saved_summary(con)).encode()))


def fetch_editions(con, base, days, ask):
    """Get the last editions back for the feed, and mark their articles as used in case the run that made one broke off."""
    (DATA / "editions").mkdir(exist_ok=True)
    uploads(con)
    for eid in days:
        path = DATA / "editions" / f"{eid}.epub"
        path.write_bytes(ask(f"{eid}/edition.epub")[1])
        with con:
            con.execute("insert or ignore into uploads values(?, 'done')", (upload_target(base, path),))
            for a in read_epub(path)[0]:
                con.execute("insert or ignore into items(url, source, title, first_seen) values(?,?,?,?)",
                            (a["url"], a["source"], a["title"], time.time()))
                con.execute("""update items set edition=? where url=? and (edition is null or edition='removed')
                    and (saved_on is null or saved_on<?)""", (eid, a["url"], eid))
                con.execute("""update items set minutes=coalesce(minutes, ?), title=coalesce(nullif(title, ''), ?)
                    where url=? and edition=?""", (a["minutes"], a["title"], a["url"], eid))


def remembering(get):
    """The same as get, but asks each site for a page only once."""
    pages = {}
    def ask(url):
        if url not in pages:
            pages[url] = get(url)
        return pages[url]
    return ask


def check_sources(get):
    """Say for each source whether its list and a whole article can be read from here."""
    print("SVG drawings: " + ("their text can be written" if has_fonts() else "FAILED: no fonts here, so those with text are left out"))
    for s in parse_sources(SOURCES.read_text()):
        try:
            posts = discover(s, get)
            said = f"{len(posts)} posts listed"
            for p in posts[:5]:
                if s["only"] and not has_label(get(p["url"])[1], s["only"]):
                    continue
                a = load_article({**p, "source": s["name"], "feed_only": s["feed_only"]}, get)
                said += f"; read \"{a['title']}\": {a['words']} words, {len(a['images'])} pictures"
                break
            else:
                said += "; none of the newest has the label" if posts else ""
        except Exception as e:
            said = f"FAILED: {e}"
        print(f"{s['name']}: {said}", flush=True)


TYPES = {"xhtml": "application/xhtml+xml", "css": "text/css", "png": "image/png", "jpg": "image/jpeg"}


class Handler(BaseHTTPRequestHandler):
    def reply(self, body, kind="text/html; charset=utf-8", status=200, extra=()):
        body = body.encode() if isinstance(body, str) else body
        self.send_response(status)
        for k, v in (("Content-Type", kind), ("Content-Length", str(len(body))),
                     ("X-Content-Type-Options", "nosniff"), ("Content-Security-Policy",
                      "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'"), *extra):
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def refused(self):
        """Ask for the password if this request needs one."""
        secret = getattr(self.server, "password", None)
        if secret is None or may_enter(self.client_address[0], self.headers.get("Host"),
                                       self.headers.get("Authorization"), secret):
            return False
        self.reply(page("Password needed", "<h1>Password needed</h1>"), status=401,
                   extra=[("WWW-Authenticate", 'Basic realm="Daily Edition", charset="UTF-8"')])
        return True

    def do_GET(self):
        if self.refused():
            return
        parts = urlsplit(self.path)
        if parts.path == "/":
            return self.reply(home())
        if parts.path.rstrip("/") == "/opds":
            return self.reply(catalog(), "application/atom+xml;profile=opds-catalog;kind=acquisition")
        if parts.path == "/save":             # only fills in the form; saving needs the button
            return self.reply(save_form(parse_qs(parts.query).get("url", [""])[0]))
        if parts.path == "/sources":
            return self.reply(sources_form(SOURCES.read_text()))
        m = re.fullmatch(r"/download/(\d{4}-\d\d-\d\d)\.epub", parts.path)
        if m and (DATA / "editions" / f"{m[1]}.epub").exists():
            return self.reply((DATA / "editions" / f"{m[1]}.epub").read_bytes(), "application/epub+zip",
                              extra=[("Content-Disposition", f'attachment; filename="{m[1]}.epub"')])
        m = re.fullmatch(r"/read/(\d{4}-\d\d-\d\d)/([\w./]+)", parts.path)
        if m and (DATA / "editions" / f"{m[1]}.epub").exists():
            with zipfile.ZipFile(DATA / "editions" / f"{m[1]}.epub") as z:
                kind = TYPES.get(m[2].rsplit(".", 1)[-1])
                if kind and f"OEBPS/{m[2]}" in z.namelist():
                    body = z.read(f"OEBPS/{m[2]}")
                    return self.reply(for_browser(body) if m[2].endswith(".xhtml") else body, kind)
        self.reply(page("Not found", "<h1>Not found</h1>"), status=404)

    do_HEAD = do_GET

    def do_POST(self):
        if self.refused():
            return
        origin = self.headers.get("Origin")   # other websites must not be able to post here
        if origin and urlsplit(origin).netloc != self.headers.get("Host"):
            return self.reply("Refused", "text/plain", 403)
        size = int(self.headers.get("Content-Length") or 0)
        if size > 200_000:
            return self.reply("Too large", "text/plain", 413)
        form = parse_qs(self.rfile.read(size).decode("utf-8", "replace"), keep_blank_values=True)
        try:
            if self.path == "/save":
                url = form.get("url", [""])[0]
                fresh = save(url)
                return self.reply(save_form(note="Saved for tomorrow." if fresh else "That one is already waiting."))
            if self.path == "/sources":
                if "text" in form:
                    text = form["text"][0].replace("\r\n", "\n")
                    parse_sources(text)
                    settings(text)
                else:
                    text = SOURCES.read_text()
                    for name in reversed(SETTINGS):
                        if name in form:
                            text = set_setting(text, name, form[name][0])
                SOURCES.write_text(text)
                return self.reply(sources_form(text, "Saved."))
        except ValueError as e:
            back = save_form(form.get("url", [""])[0], str(e)) if self.path == "/save" else \
                sources_form(form["text"][0] if "text" in form else SOURCES.read_text(), str(e))
            return self.reply(back, status=400)
        self.reply("Not found", "text/plain", 404)

    def log_message(self, *args):
        pass


def online():
    """Whether any source's site can be found. Just after waking, Wi-Fi may not be back yet."""
    try:
        hosts = {urlsplit(s["url"]).hostname for s in parse_sources(SOURCES.read_text())}
    except (OSError, ValueError):
        return True                           # let the build report what is wrong
    for host in hosts:
        try:
            socket.getaddrinfo(host, 443)
            return True
        except OSError:
            pass
    return not hosts


def build_if_due(now, last_try):
    """Build today's edition at any time after BUILD_AT, so one missed during sleep is made on waking.
    A failed or empty try is repeated after half an hour. Returns the time of the latest try."""
    if now.time() < BUILD_AT or (last_try and last_try.date() == now.date()
                                 and now - last_try < dt.timedelta(minutes=30)):
        return last_try
    if not online():                          # building now would use up the saved articles' tries
        return last_try
    try:
        build(now.date())                     # does nothing when today's edition exists
    except Exception:
        traceback.print_exc()
    return now


def keep_building():
    last_try = last_failure = None
    while True:
        last_try = build_if_due(dt.datetime.now(), last_try)
        last_failure = upload_if_due(dt.datetime.now(), last_failure)
        time.sleep(60)


def install():
    """Start the edition now and at every login, and again if it stops."""
    uninstall()
    DATA.mkdir(parents=True, exist_ok=True)
    AGENT_FILE.parent.mkdir(parents=True, exist_ok=True)
    AGENT_FILE.write_bytes(plistlib.dumps({
        "Label": AGENT_FILE.stem, "ProgramArguments": [sys.executable, str(ROOT / "edition.py"), "serve", "--lan"],
        "WorkingDirectory": str(ROOT), "RunAtLoad": True, "KeepAlive": True,
        "StandardOutPath": str(DATA / "serve.log"), "StandardErrorPath": str(DATA / "serve.log")}))
    for _ in range(10):                       # launchd can still be clearing away the one just removed
        done = subprocess.run(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(AGENT_FILE)],
                              capture_output=True, text=True)
        if not done.returncode:
            return
        time.sleep(1)
    raise RuntimeError(f"could not start it: {done.stderr.strip()}")


def uninstall():
    """Stop the edition and don't start it at login any more. Editions and the queue stay."""
    if AGENT_FILE.exists():
        subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{AGENT_FILE.stem}"], capture_output=True, text=True)
        AGENT_FILE.unlink()


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="make today's edition now")
    b.add_argument("--force", action="store_true", help="remake it if it exists")
    b.add_argument("--include-today", action="store_true", help="include articles saved today")
    sub.add_parser("save", help="save an article for tomorrow").add_argument("url")
    r = sub.add_parser("remove", help="take an article out of an edition")
    r.add_argument("url")
    r.add_argument("date", nargs="?", type=dt.date.fromisoformat, help="the edition's date, such as 2026-12-25; today if left out")
    s = sub.add_parser("serve", help="serve the reading page and catalog, and build on schedule")
    s.add_argument("--lan", action="store_true", help="let other devices on this network connect")
    s.add_argument("--port", type=int, default=PORT)
    sub.add_parser("install", help="start now and at every login, for this network's devices too")
    sub.add_parser("upload", help="copy new editions to Cloudflare now")
    sub.add_parser("topup", help="add more to today's edition, up to the current limits")
    j = sub.add_parser("morning", help="one run of the job on GitHub, which keeps its queue on Cloudflare")
    j.add_argument("task", nargs="?", default="make", choices=["make", "rehearse", "topup", "remove", "test-write"])
    j.add_argument("url", nargs="?", help="the article to remove")
    sub.add_parser("move-online", help="hand the queue and sources to the job on GitHub")
    sub.add_parser("save-key", help="make a new key for the browser extension, ending the old one")
    f = sub.add_parser("feed", help="set up the feed for RSS apps on Cloudflare")
    f.add_argument("--new", action="store_true", help="give it a new private address and end the old one")
    sub.add_parser("uninstall", help="stop, and don't start at login any more")
    a = ap.parse_args()
    if a.cmd == "save":
        print("Saved for tomorrow." if save(a.url) else "Already waiting.")
    elif a.cmd == "remove":
        try:
            print(f"Removed: {remove(a.url, a.date)}")
        except ValueError as e:
            print(e, file=sys.stderr)
            return 1
    elif a.cmd == "build":
        try:
            path = build(force=a.force, include_today=a.include_today)
        except ValueError as e:               # a mistake in sources.txt
            print(e, file=sys.stderr)
            return 1
        print(path or "Nothing to read right now.")
        return 0 if path else 1
    elif a.cmd == "install":
        install()
        print(f"Running, and will start at login. Other devices sign in as reader, with the password in {DATA / 'password.txt'}")
    elif a.cmd == "upload":
        if not cloud_address():
            print("Cloudflare isn't set up yet. See README.md.", file=sys.stderr)
            return 1
        try:
            print("Copied: " + ", ".join(days) if (days := upload()) else "Everything is already there.")
        except (OSError, ValueError) as e:
            print(f"Could not copy: {e}", file=sys.stderr)
            return 1
    elif a.cmd == "topup":
        try:
            print(top_up())
        except ValueError as e:
            print(e, file=sys.stderr)
            return 1
    elif a.cmd == "morning":
        return 0 if morning(a.task, a.url, example=(ROOT / "sources.example.txt").read_text()) else 1
    elif a.cmd == "move-online":
        move_online()
        print("Done. The job on GitHub makes the editions from now on.")
    elif a.cmd in ("feed", "save-key"):
        try:
            if a.cmd == "feed":
                set_up_feed(a.new)
                print("Ready. The address is behind \"Read in an RSS app\" on the Cloudflare page.")
            else:
                new_save_key()
                print("Ready. The key is behind \"Connect the browser extension\" on the Cloudflare page.")
        except (OSError, ValueError) as e:
            print(e, file=sys.stderr)
            return 1
    elif a.cmd == "uninstall":
        uninstall()
        print("Stopped, and won't start at login.")
    else:
        srv = ThreadingHTTPServer(("0.0.0.0" if a.lan else "127.0.0.1", a.port), Handler)
        srv.password = password() if a.lan else None
        threading.Thread(target=keep_building, daemon=True).start()
        print(f"http://{'<this computer>' if a.lan else 'localhost'}:{a.port}/  (KOReader catalog: /opds)", flush=True)
        srv.serve_forever()


if __name__ == "__main__":
    sys.exit(main())
