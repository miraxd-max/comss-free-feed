# site-to-feed

A small Python tool that turns one public web page with a list of items (articles, offers, products)
into an RSS 2.0 feed file. The feed carries a title, link, description, date and GUID for each item,
plus an image as an enclosure (JPEG or PNG) and a `media:content` tag, so a feed reader or the
RSS Telegram bot can use it.

Status: first stage. The tool works offline on saved pages and is tested. It is not published
anywhere yet: no GitHub repo, no GitHub Pages, nothing is pushed.

## What it does

- Reads one page address and a small JSON rules file (CSS selectors for the item, title, link,
  date, description and image).
- Finds every item on the page and makes a feed item from it. Relative links and image addresses
  are turned into full addresses using the page address (or the page's `<base>` tag).
- Checks each image: it must be on the same site (or a host you list in the rules), be a JPEG or PNG
  by its `Content-Type` and by its first bytes, and stay under a size cap. The feed stores the image
  address only. Images are not copied or re-hosted in this stage.
- Writes a valid RSS 2.0 file (written to a temporary file first, then renamed, so a half-written
  feed never replaces a good one).

## What it does not do

- It does not log in, use cookies, use a browser, or solve a CAPTCHA or any bot check.
- It does not change its identity: no proxies, no rotating addresses, no browser fingerprint.
- It does not follow links to other sites to find content, and it does not crawl a whole site.
- It does not translate text. The RSS Telegram bot does the translation.
- It does not publish the feed. Hosting it (for example on GitHub Pages) is a separate step that
  needs the owner's yes.

## Hard rules (built in, not optional)

1. Only public pages. A page behind a login is never read, and no cookies are stored or sent.
2. robots.txt is read for the page's host (and for any image host). A path it disallows is refused
   with a clear message, and the page is not requested.
3. A real User-Agent is sent: `SiteToFeed/0.1 (+your contact)`. The contact is required in the
   rules file; the tool refuses to run while it still says `REPLACE...`.
4. Every download has a timeout (default 15 s, max 30 s) and a size limit (default 2 MB for pages,
   3 MB for images, hard maximum 10 MB).
5. At least 1 second between requests to the same host (default 2 seconds).
6. If the site answers 401, 403, 429 or 503, or the page shows a challenge ("just a moment",
   "verify you are human" and similar), the run stops and says so. It does not retry.
7. Images: only http or https addresses; only on the page's host or a host listed in
   `image_hosts`; no redirects are followed for images; the bytes must start with a JPEG or PNG
   signature. Nothing from a page or image is executed.
8. Environment proxy settings and `.netrc` login files are ignored (`trust_env` is off), so no
   hidden proxy or stored login is used.

## Install

```
python3 -m pip install -r requirements.txt
```

Python 3.9 or newer.

## Run

1. Copy `examples/sample_rules.json` and change the page address, the contact and the selectors.
2. Run:

```
python3 site_to_feed.py my_rules.json -o my_feed.xml
```

The tool prints how many items it wrote and any notes (for example, an image it skipped and why).
A refusal or a stop is printed as one plain sentence, and nothing is written.

## Rules file

| Key | Needed | Meaning |
| --- | --- | --- |
| `page_url` | yes | The public page that lists the items (http or https). |
| `contact` | yes | Email or project link, sent in the User-Agent. Must not be a placeholder. |
| `container_selector` | no | CSS selector for one box on the page, for example a news box. It must match exactly one element; the item selector then looks only inside that box. Without it, the whole page is searched. |
| `item_selector` | yes | CSS selector for one item (the container). |
| `title_selector` | yes | Element inside the item whose text is the title. |
| `link_selector` | yes | Link inside the item (an `<a href>`, or an element that contains one). |
| `feed_title`, `feed_description` | no | Feed title and description. |
| `date_selector`, `date_attr` | no | Element with the date. Read from `date_attr` if set, else its text. Without a date, the run time is used. |
| `description_selector` | no | Element with a short text. Falls back to the title. Cut to 1000 characters. |
| `image_selector`, `image_attr` | no | Image element. Reads `image_attr` (default `src`), then `data-src`, `data-srcset` and `srcset` (first address of each). A `data:` placeholder is skipped, so the real address of a lazy-loaded image is used. |
| `image_hosts` | no | Extra hosts allowed for images, for example a known CDN. |
| `max_items` | no | Default 30, max 200. |
| `min_delay_seconds` | no | Default 2, never below 1. |
| `timeout_seconds` | no | Default 15, max 30. |
| `page_limit_bytes`, `image_limit_bytes` | no | Size caps, max 10 MB each. |

Unknown keys are reported, so a typo does not pass silently.

## Tests

Tests are offline. They use saved pages and images in `tests/fixtures` and a fake network. One test
starts a local server on 127.0.0.1 to check that cookies are never stored or sent.

```
python3 -m unittest discover -s tests -v
```

They cover: a good page, a page with a missing image, relative links and a `<base>` tag, a news box
on a front page (only the box's items, refusal when the box selector matches zero or several boxes),
lazy-loaded images (`data-src`, `data-srcset`, `srcset`, placeholder-only items), GIF and WebP images
(refused), robots.txt that cannot be read (refused, with a message that says so), robots.txt
disallowing the path (refused), a 403, a 429, a challenge page (stopped), a page and an image over
the size cap, unsafe or off-site image addresses, image redirects, image bytes that do not match
their type, the delay between requests, the placeholder contact, and the output (parsed back as XML,
with required tags, the enclosure type and the `media:content` tag).

To rebuild the sample feed from the saved page:

```
python3 tests/make_example.py
```

## Sample output

`examples/sample_feed.xml` is made from `tests/fixtures/good_page.html` with `examples/sample_rules.json`.
The image addresses in it are sample addresses on `shop.example.com`, which does not exist, so the
images will not load. The file shows the structure. It parses with the feed parser the RSS Telegram
bot uses (checked with feedparser, no errors).

## COMSS free-offer feed (stage 1, local only)

Rules: `rules/comss-club.json`. Page: `https://www.comss.ru/list.php?c=club`. The first item is the
current free offer; the list is newest first and has 15 items.

What was checked before building:

- robots.txt (`tests/fixtures/comss_robots.txt`, saved from `https://www.comss.ru/robots.txt`). The
  group that applies to `SiteToFeed` is `User-agent: *`. The page `list.php?c=club` is allowed, and
  so is the offer page `page.php?id=...`. The `/cgi-bin/` path is disallowed, and the tool does not
  request it.
- Thumbnails are on `cdn.comss.ru`. Its robots.txt (`tests/fixtures/comss_cdn_robots.txt`) allows
  `/` for the `*` group.
- Charset: the page is windows-1251 (declared in the HTTP header and in the page's meta tag). The
  tool decodes with the header charset first, then the meta charset, then UTF-8. The saved page
  decodes with no broken letters, and the first title is read in Russian.
- Saved page: `tests/fixtures/comss_list_club_cp1251.html` (16 entries; the rules keep the first 15).

Item rules: the item selector skips the outer box that wraps the whole list (an earlier version
duplicated the first item because of it). The link id (`id=NNNN`) becomes the GUID as `comss-NNNN`,
so the same offer keeps the same GUID from run to run.

History: the run reads the existing feed file (`--history`). Entries that are no longer on the
page stay in the file. New items go to the top. Duplicate GUIDs are removed, the file keeps at most
`keep_items` entries (default 500), and only new items have their thumbnails checked. If the old
feed file cannot be read, the run stops and the file is not replaced.

Picture fallback: when an item has no usable picture on the list page, the tool opens that item's own article page (same site only, and only if robots.txt allows that exact address) and takes the picture from its `og:image` tag, or else its `twitter:image` tag. The picture must pass the same checks as any other (same site or listed host, JPEG or PNG, size cap). One fetch per article, the same delay between requests, and at most 15 article pages per run. A refused, blocked or challenged article page, a 403 or 429, or no usable picture leaves the item text only; a block stops the fallback for the rest of that run. Nothing is retried, and no proxy, cookie or other way around a block is used.

Automation: `.github/workflows/daily-feed.yml` runs every 2 hours and on demand. It runs the tests,
builds `docs/comss-club.xml` and commits it to `main` only if the content changed. GitHub Pages
serves `docs/` from `main`.

Setup still to do (not done yet, needs the owner's yes):

1. Create a public repository named `comss-free-feed` under `miraxd-max`.
2. Push this project folder to its `main` branch.
3. Settings, Pages: source "Deploy from a branch", branch `main`, folder `/docs`.
4. Settings, Actions, General, Workflow permissions: "Read and write permissions" (the workflow
   commits the feed).
5. Actions, "Daily COMSS free-offer feed", Run workflow, once, to create the first feed file.
6. Feed address: `https://miraxd-max.github.io/comss-free-feed/comss-club.xml`

Known gaps:

- The robots.txt reader used here (Python's standard `urllib.robotparser`) does not understand the
  `*` and `$` wildcards in paths. The two addresses checked above contain no wildcard, so the
  result for them is not affected. Any new path added to the rules needs its own check.
- The site uses a bot check (Qrator). It has not been tested from GitHub's servers yet. If it
  refuses the run there, the workflow fails, the old feed stays, and nothing is bypassed.
- The offer's image is read from the page; the feed stores its address only.

## Limits (please read)

- Some sites forbid automated reading in their terms of use, even when robots.txt allows it. Check
  the site's terms before you point the tool at it. The tool cannot tell whether terms allow it.
- Sites change their layout. When they do, the selectors in the rules file stop matching. The run
  then finds no items and says so, or finds the wrong things. Someone has to update the rules.
- A site that needs JavaScript to show its items will show nothing to this tool. It reads the page
  as the server sends it.
- Blocks, challenges and 403 answers stop the run on purpose. Nothing here gets around them.
- Image checks download each image once per run. On a page with many large images this is slow and
  uses bandwidth; the size caps keep it bounded.
- Corporate or home networks with a required proxy will not work, because proxy settings from the
  environment are ignored on purpose.
- The date falls back to the run time when a page has no date, so such items look new on each run
  (the RSS Telegram bot still sends each item once, because it uses the link as the key).
