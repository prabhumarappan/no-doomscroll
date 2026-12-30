# Daily Edition

One short edition each morning at 5:30. It has up to ten new articles from your sources (you can
change the number), plus anything you saved the day before, and then it ends.

It can be made on a computer that is awake at 5:30 (see Start), or by GitHub each morning (see "Making it on GitHub").

## Start

    python3 -m venv .venv
    .venv/bin/pip install -r requirements.txt
    cp sources.example.txt sources.txt
    .venv/bin/python edition.py install

It now runs in the background, and starts again each time you log in. Open http://localhost:8321 on this
computer. The computer has to be awake for new editions and for other devices to connect. If it was asleep
at 5:30, the edition is made when it wakes later that day.

To stop it and remove it from login (your editions and queue stay):

    .venv/bin/python edition.py uninstall

To run it only while a terminal is open, use `edition.py serve`; add `--lan` to let other devices connect.

## Phone, iPad and Kindle

Other devices must be on the same Wi-Fi. They sign in as `reader`, with the password in `data/password.txt`.
To change the password, edit that file and run `install` again.

- **Phone or iPad:** open `http://<name>.local:8321` in the browser. `scutil --get LocalHostName` prints the name.
- **KOReader:** File browser > magnifying glass > OPDS > plus button. Enter `http://<name>.local:8321/opds`,
  the username and the password. Each edition is there to download as an EPUB.

If the `.local` name doesn't work on a device, use the number that `ipconfig getifaddr en0` prints instead,
as in `http://192.168.1.20:8321`. Your router may change that number from time to time.

The password is not encrypted on its way over Wi-Fi, so don't reuse one from elsewhere.

## Reading away from home (Cloudflare)

A small Worker in `cloudflare/` can hold a copy of each edition at a fixed `https://….workers.dev` address, on
Cloudflare's free plan. This computer still makes the editions and copies each one there; the last 30 days stay.
Devices sign in as `reader` with the password in `data/cloudflare-password.txt`. That page is for reading only:
save articles and change sources on this computer or the home network.

To set it up, with a free Cloudflare account that has a workers.dev name (needs Node.js 20.3 or later):

    cd cloudflare
    npm ci
    npx wrangler login --scopes account:read user:read workers:write workers_kv:write workers_scripts:write
    npx wrangler deploy
    tr -d '\n' < ../data/cloudflare-password.txt | npx wrangler secret put READER_PASSWORD
    tr -d '\n' < ../data/cloudflare-upload-token.txt | npx wrangler secret put UPLOAD_TOKEN
    npx wrangler logout

Then put the address that `deploy` printed in `data/cloudflare-url.txt`. New editions are copied within a minute or so
of being made; a failed copy is tried again every 10 minutes. `edition.py upload` does it now. To stop copying,
delete `data/cloudflare-url.txt`.

## Making it on GitHub

`.github/workflows/edition.yml` makes the edition at 4:17 New York time, so no computer has to be awake. A second run
at 5:07 does nothing if the first one worked. The queue, the sources and saved articles are kept on Cloudflare, not in
the repository. On the Cloudflare page you can then save articles and change sources, from any device.

To switch over, set up Cloudflare as above (deploy the Worker again after an update), then on the computer that has made
the editions so far:

    tr -d '\n' < data/cloudflare-upload-token.txt | gh secret set EDITION_UPLOAD_TOKEN
    .venv/bin/python edition.py uninstall
    .venv/bin/python edition.py move-online
    gh variable set EDITION_ON --body yes

From then on the commands `save`, `remove`, `topup` and `build` on that computer no longer reach the real edition. Use:

    gh workflow run edition.yml -f task=rehearse                    # test every source and show the next edition; changes nothing
    gh workflow run edition.yml -f task=make                        # make today's edition now
    gh workflow run edition.yml -f task=topup                       # add more to today's, up to the limits
    gh workflow run edition.yml -f task=remove -f url=https://...   # take an article out of today's

    gh workflow run edition.yml -f task=test-write                  # check that GitHub can write the queue; puts it back as it was

The home Wi-Fi address stops working after `uninstall`; read from the Cloudflare address instead.

GitHub emails you when a run fails, and a morning with nothing to read counts as a failure. Cloudflare keeps the queue
of each of the last 10 days, at `/upload/state/<date>` for whoever has the upload token.

A site may refuse GitHub's computers, or any program. It is then asked once a day, and the front page says so.

### Starting on time

GitHub's schedule can be hours late, so the Worker starts the job at 4:17 New York time, and at 4:42 if the edition isn't
there yet. GitHub's own schedule stays as the backup. The Worker needs a GitHub key for this, made once:

1. On GitHub: Settings > Developer settings > Personal access tokens > Fine-grained tokens > Generate new token. Under
   "Only select repositories" choose this one, and under Repository permissions set Actions to "Read and write".
2. In `cloudflare/`, signed in to wrangler as above, run this and paste the key when it asks. It isn't shown.

       npx wrangler secret put GITHUB_JOB_KEY

The front page says when the key is missing, was refused, or expires within two weeks; replace it the same way. To try a
key without changing any edition, send `POST /upload/rehearsal` with the upload token.

## Saving from the browser

`extension/` is a small extension for Brave, Chrome or Edge. Its toolbar button (or Alt+Shift+S) opens a popup that saves
the page you're on, with Undo. On a page that is already on your list the button is green with a tick, and the popup
offers "Remove article" instead, also with Undo. Right-click a link and choose "Save link for tomorrow" to save it
straight away; the button shows a tick, or "!" if it didn't work (hover over it to see why).

Set up its key once, signed in to wrangler as above, after deploying the Worker:

    .venv/bin/python edition.py save-key

Then, in the browser:

1. Open `brave://extensions` (`chrome://extensions` in Chrome) and turn on Developer mode.
2. Choose "Load unpacked" and pick the `extension` folder. Leave the folder where it is; the browser reads it from there.
   After an update, press the reload arrow on the extension's card.
3. Pin "Save for tomorrow" from the puzzle-piece menu and click it. Follow its link to the connect page, copy the key, and
   paste it into the popup.

The key can save articles, take them off the list and put them back, and fetch a fingerprint (a hash) and the day of
each waiting article. It can't show the list or open anything else. The browser keeps it on that computer. Running
`edition.py save-key` again ends it and makes a new one. At most 200 saved articles can wait at once. For another Worker
address, change it in `extension/edition.js` and `extension/manifest.json`.

The browser says the extension can "read your browsing history". That is the `tabs` permission, which it needs to see
the address of the page you're on and colour the button. It compares addresses with the fingerprints on your computer;
an address is sent only when you save it. The fingerprints are fetched when the popup opens, and at most every 15
minutes while you browse, so a change made elsewhere can take that long to show on the button.

## The Saved page

"Saved articles" on the Cloudflare page lists what is waiting and for which morning, what couldn't be delivered and why,
and the last 30 delivered, each with its edition. Remove takes an article off the list. The page learns about the queue
when the job runs. After installing an update that adds this page, fill it in without waiting for the morning:

    gh workflow run edition.yml -f task=test-write

## Reading in an RSS app

The Cloudflare copy can also offer the last 7 editions as a feed, one entry per article, with text and pictures. After
the setup above, sign wrangler in again, then:

    (cd cloudflare && npx wrangler deploy)
    .venv/bin/python edition.py feed
    (cd cloudflare && npx wrangler logout)

On the phone, open the Cloudflare page in a browser, sign in, copy the link "Read in an RSS app" at the bottom, and add
it as a feed in the app, for example Feeder on Android. The link works without a password, because many RSS apps don't
send one for pictures, so keep it private: anyone who has it can read the feed, but nothing else. If it gets out,
`edition.py feed --new` (signed in, as above) replaces it. An app keeps articles it already has, even if you later take
them out of the edition.

## Sources

Edit `sources.txt`, or use the Sources page. For blogs without a feed, links on the front page
count as posts when their address looks like a title (three or more words) or contains a year.

To use only part of a blog, add the label its posts carry:

    Shepherd | https://www.shepherdinsurance.com/blog | only: Engineering & Product

For any of several labels, put commas between them, as in `only: Engineering, AI`.

A post is used only if its own page shows that whole label beside the title (capitals don't matter; it may
have other labels too). Posts without it are left out and not fetched again until you change or remove the
label. Articles you save yourself are never left out. If no post has the label, or posts that had it stop
showing it, the edition's front page says so.

## Length of an edition

Three lines at the top of `sources.txt`, or the number fields on the Sources page, keep an edition short:

    articles: 10               # most new articles, 1 to 30
    max article minutes: 15    # skip new articles that take longer to read; 0 for any length
    max total minutes: 45      # stop adding new articles here; 0 for no limit

Leave out the notes after `#`. These are also the values used when a line is missing. Saved articles always go in,
whatever their length, and count towards the total. If they fill it, there is still room for a comic. An article that
is too long is left out until you raise the limit; one that only didn't fit that day waits for a later one. Changes
apply from the next edition. After raising a limit, `edition.py topup` adds more to the end of today's edition;
`build --force` remakes it, but may pick different articles.

New posts under 200 words, such as a blurb for a podcast, are left out for good. Comics and articles you save are not
affected.

## Saving an article for tomorrow

Use "Save an article for tomorrow" on the page, or:

    .venv/bin/python edition.py save https://example.com/post

For a browser bookmark that fills in the page you're on, use this as its address:

    javascript:location='http://localhost:8321/save?url='+encodeURIComponent(location.href)

## Taking an article out

    .venv/bin/python edition.py remove https://example.com/post              # from today's edition
    .venv/bin/python edition.py remove https://example.com/post 2026-12-25   # from another day's

Use the article's own address, which is behind "original" at the top of it. The other articles stay as they are,
and it won't come back unless you save it again. The Cloudflare copy follows within a minute or so. A device that already
downloaded the edition has to download it again.

## Other commands

    .venv/bin/python edition.py build --include-today --force   # remake today's edition now
    .venv/bin/pip install pytest && .venv/bin/python -m pytest
    (cd cloudflare && npm test)

Editions and the queue live in `data/`. The build time is at the top of `edition.py`.
