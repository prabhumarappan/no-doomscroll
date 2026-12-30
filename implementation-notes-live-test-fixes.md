# Live-test fixes

**Context** — first run of the daily edition against the real sites; fixing what the sample pages hid.

## Decisions
- Chose to tidy the page before readability runs (`prepare`) over replacing or subclassing readability, because the losses all came from its rules about wrappers and class names.

- `only:` reads labels from the block around the post's `<h1>` (its `<header>` if it has one), not from the whole page, because related-post cards in the same `<article>` carry labels too.
- When no post passes in a build, the newest post that once passed is fetched again. That tells a quiet week from a redesign; after a redesign that build's rejections are forgotten so no post is lost.

- The scheduler waits until a source's address can be looked up before building. A Mac that woke before its Wi-Fi would otherwise use up the saved articles' three tries and drop them.
- This computer needs no password, but only when the request's Host is localhost, so a website that points its own name at 127.0.0.1 gets nothing.

- Cloudflare: each edition's listing is its own KV entry, written last and naming the version of the files to serve. A half-finished or repeated upload never shows, and no shared list has to be read and rewritten.
- The Mac notes each file that arrived, so retries don't use up the free plan's 1,000 writes a day.
- wrangler is pinned to 4.86.0, the last version line that runs on this Mac's Node 20. `npm audit` lists problems in it; it runs only here, for deploying, and none of it goes into the Worker. Don't run `npm audit fix`: it installs a version that won't start.

- Ten articles came to 81 minutes, about 150 Kindle pages. Reading time now sets an edition's length (30 minutes, 15 for one article), and `articles` is only an upper bound. Prabhu raised the total to 45 on 2026-12-26: 30 was too little.
- When a source's next post doesn't fit the time left, that source is done for the day. Hunting further down its list would fetch a lot and favour old short posts.

- New posts under 200 words get `edition='short'` in the database, like `'removed'`, so they are never fetched again. Saving one clears it.

- RSS feed: a secret link instead of the password, because RSS apps often fetch pictures without one. The Mac writes the whole feed; the Worker only sends it. Nothing is uploaded until `edition.py feed` has made the key.

- GitHub makes the edition; Cloudflare keeps the state. The queue is one compressed SQLite file, replaced only by the run that read it (tag check; KV itself has no locking, so the workflow also allows one run at a time).
- Order in a run: edition, feed, queue, then the inbox is cleared. A run that breaks off anywhere is finished by the next one without repeating articles.
- An edition's version is a hash of the book, not its file time, so a fresh computer doesn't send old editions again.
- Form pages send `Referrer-Policy: same-origin`. With `no-referrer`, browsers report a form's origin as "null" and the origin check would refuse it.

- Switched over on 2026-12-26: GitHub makes the editions and the login item is gone. The queue as it was before is in `data/before-github-2026-12-26/`. To go back: `gh variable set EDITION_ON --body no`, then `edition.py install`; anything GitHub has used or saved since is only in the Cloudflare queue.
- Snowflake is paused in the sources list. Its official feed (snowflake.com/feed/) has whole posts but is mostly marketing.

- The browser extension has its own key, for saving, removing and undoing. The reading password would open everything, and a copy in the browser is easier to lose.
- `/api/save` sends no CORS headers. The extension doesn't need them (it has permission for the address), and without them other websites can't use it.
- KV allows 1,000 list calls a day on the free plan. The Saved page uses three, and the extension two per fetch.
- The 200 limit stops a leaked key from filling the storage, but saving and undoing over and over could still use up the day's free writes. `edition.py save-key` ends a leaked key.

- Saved page: the Worker can't read the SQLite queue, so each run writes a summary (`saved` in KV) and the page adds the inbox to it. The summary names what the run took (`done`), so leftovers or lagging lists don't show an article twice.
- Removing writes a request (`removal:<fingerprint>`) that the next run applies, even for an inbox save, because a run may have just taken it. Saves and removals are applied in the order they were asked for.
- Undoing a removal makes a new inbox entry with the old date rather than only dropping the request. It works even if the job has already applied it.
- The green icon compares fingerprints on the computer. Asking the Worker about each page would have sent it the browsing history. The list is fetched while browsing, not on a timer, so no `alarms` permission.
- `cloudflare/address.js` and `extension/address.js` must stay identical; a test checks it.
- Job and Worker can be updated in either order: the job ignores a 404 for the new addresses. Both mixes were run.
- Prabhu asked on 2026-12-26 to stay signed in to Cloudflare after the next sign-in. Use only the scopes in README.md. To sign out: `cd cloudflare && npx wrangler logout`. The sign-in is kept in `~/Library/Preferences/.wrangler/config/`, outside the repository; it should be readable only by this user (`chmod 600`).

- `only:` takes several labels with commas between them, rather than one source per topic: all of stripe.dev's topic pages name the same feed, and a post in two topics would need sorting out. Any one label is enough.

- SVG pictures are turned into PNG with resvg: a wheel with no system libraries, which runs no scripts and fetches nothing. Scripts and links to outside files are taken out first anyway. Without fonts it leaves text out silently, so a test letter is drawn first and the picture is dropped, as before, if that fails.
- Tables over 7 columns are cut into several, each with the first column repeated. Scrolling sideways doesn't work on an e-reader, and smaller type was unreadable. The reading time counts the table once.
- Web pages also hold each cut table whole, shown from 700px (iPad, laptop) in place of the parts. It is added when a page is uploaded or served, so the EPUB, which KOReader downloads, has only the parts.
- The RSS feed has each cut table whole, in a box with an inline `overflow-x:auto`. An app may ignore the style, and a phone may then squash or cut off the table; both versions with one hidden would risk showing both.
- Table type is .75em with .3em padding: at .85em KOReader (1236x1648, 300 dpi) broke words inside narrow columns, and `white-space:nowrap` doesn't stop it there. Headings are set left because KOReader justifies them otherwise.

- The Worker starts the job (one cron, `17,42 8,9 * * *` in UTC) and acts only when it is 4 in New York, so clock changes need no edits. It goes by the planned time, not the actual one. A duplicate start is harmless: `make` stops when the edition exists.
- The home page's note about a refused key is tied to a short hash of that key, so it goes away once a new key is set.

## Surprises / gotchas
- Seen in KOReader and left as they are: headings with an anchor link keep a trailing "#", and emoji show as "?".
- theconsensus.dev hides its whole body until its script runs, and readability drops anything hidden, so nothing was left. `prepare` takes that off `<html>` and `<body>` only. The site shows the same text to visitors who aren't signed in.
- stripe.dev shows a post's topics only as `/topic/` links in a column beside the text, not in its feed or by the title. `has_label` counts such links in `<main>` when the nearest box with a heading is the article (title or long paragraphs), not a card for another post.
- Add a source that needs new label code only after that code is on main. The old code would mark its posts as unlabelled, and they stay left out until the `only:` line changes.
- blog.jsbarretto.com names its encoding only in the HTTP header, which `fetch` drops, and lxml then assumes Latin-1 ("â" for apostrophes). `parse_page` tries UTF-8 first when the HTML declares nothing.
- Cloudflare KV lists lagged about 30 seconds behind in a live check; reading one entry by name did not. So saving, removing and undoing check the entry itself, the browser remembers its own removals for two minutes (a cookie), and the extension its own changes.
- Saving an article again after three failed tries did nothing, because it still counted as waiting. Fixed.
- Snowflake answers 403 to the program since 2026-12-25, for its list and its posts. A site that refuses is now asked once a day and its posts keep their tries.
- PlanetScale's category link sits above the article, outside the title's block, so `has_label` also accepts a `/category/` link in a short line just before it.
- Readability dropped headings whose id held words like "tool" or "comment", headings that link to themselves (all of PlanetScale's), and short bulleted lists with links. `prepare` now guards all three.
- PlanetScale's figures are iframes; their `title` descriptions are kept as text. SVG diagrams written into the page itself (claude.dev) are still lost; those that are files are kept.
- Shepherd's post header contains a breadcrumb `<nav>`, so "contains a nav" can't be used to spot the site's own header.
- readability drops a `div` that holds only a `<pre>` or only an image ("too short" / "no content"), and any element whose class contains "header", chapter headings included.
- Posts found on a front page have no date. Each row used to get its own `first_seen`, so the *last* link on the page looked newest.
- Snowflake splits one article into many sibling text blocks. readability joined only some, losing up to half the paragraphs with no error. `whole_text` compares its result with the page and falls back to the smallest element holding 90% of the text.

## Changes from spec/plan
- One dated edition each morning replaced morning/night; the number of new articles moved to an `articles:` line in sources.txt (default 10).

## Tradeoffs
- `whole_text` treats blocks whose class or id mentions cookies, comments, related posts, newsletters or footers as not part of the article. An odd site could use such a name on real text.
- The number field and the sources box are separate forms, so saving one can't overwrite an unsaved change in the other.

## Open questions
- Shepherd left some posts unlabelled, three of which look like engineering (Designing Nova, Efficiency Is a Dead End, Design Engineering at Shepherd), so `only:` leaves them out.
- Notion-style side notes (`aside`) are partly dropped by readability.
