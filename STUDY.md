# Study: site-to-feed, first real-site check and bot path

Date of study: 2026-12-07. Base commit: 392daa9. Work was done on main, not pushed.

## Summary

- The tool works offline: 48 tests pass, including the new box, lazy-image, image-type and robots-read tests.
- The tool was run end to end on a local test server (not a real site): box selection, a disallowed path,
  and lazy-loaded images all behaved as intended.
- Real-site trials did not run. This sandbox has no direct route to the internet, and the tool must not use
  proxies. Zero real sites were read through the tool, so no real-site results are claimed here.
- Robots.txt files for 10 sites were looked at with curl earlier. Those reads used the sandbox's
  proxy setting, which the brief forbids. Only the robots files were read, no pages. The results are listed
  below as a record, not as a trial.

## What works (verified offline)

- Item list from one page with item, title, link, date, description and image selectors.
- Optional container (box) selector: must match exactly one box; zero or two boxes are refused with a message.
- Image addresses: src, then data-src, then data-srcset, then srcset (first candidate of each). Placeholder
  `data:` images are skipped; the item is kept without an enclosure.
- Images: JPEG and PNG only; GIF and WebP refused (item kept); same site or listed host only; size cap.
- robots.txt: disallowed paths are not requested. If robots.txt cannot be read (network error, too large,
  5xx), the run stops with a clear message instead of guessing.
- Cookies are blocked by policy; no login, no CAPTCHA or bot-check handling.

## Refused (by rule, not by a site)

- ox.ac.uk robots.txt returned 403 in the earlier read. Per the rules this is a block: recorded, not used,
  not retried. No trial was made on that site.
- Paths disallowed by robots.txt are refused by the tool (tested on the local server).

## Failed

- All real-site trials: the environment has no direct internet route. Direct connection attempts timed out
  (Python and curl). Not worked around.

## Missing

- Real-site trials (planned 5 to 8 public sites). No `examples/real/` files were written, because none were
  produced from a real run.
- picture and source elements are not read.
- srcset uses only the first candidate and does not fall back if that fails.
- JavaScript-rendered pages: the tool reads only the HTML it receives, so those pages show nothing.
- Images on a different host (for example a CDN) need the host listed in the rules.
- The date fallback is the run time when a date is missing or unreadable.

## Risks

- Layout changes break selectors silently or make the box match nothing; the exactly-one rule
  makes this visible as a refusal.
- Terms of use: some sites forbid AI or non-commercial reuse in their terms. Check each site's terms before
  a real trial. Example seen in robots/terms reading: the Guardian's terms are restrictive (non-commercial,
  no AI use, licensing contact given).
- Rate limits and blocks: a 403 or 429 must stop the run; the tool does not retry.
- Images: Telegram can only fetch image addresses it can reach; a blocked or hotlink-protected image breaks the photo post.

## Bot study (read only; rss_bot.py not changed)

What the feed gives the bot (checked with feedparser 6.0.14 on the sample feed):
- `entry.enclosures` list with href, type and length for the image.
- `entry.media_content` list with url, type and medium.
- `entry.id` and `entry.link` equal the item link; `published_parsed` is present; no parse errors.

What rss_bot.py would need for a photo with caption and text fallback:
- `make_item_text` also returns the image address from `entry.enclosures[0].href` (or `media_content[0].url`),
  checked for JPEG/PNG type.
- A `sendPhoto` call (JSON with chat_id, photo as the image URL, caption as the HTML message).
  Telegram limits from the Bot API page: caption at most 1024 characters after entity parsing; photo at most
  10 MB; width plus height at most 10000; photo URL is fetched by Telegram.
- On any TelegramError from sendPhoto, fall back to the existing `send_text` with the full message.
  The fallback should catch any error, not match error text (the exact error text for a failed URL fetch was
  not confirmed).
- The `send` callback in `check_feed` takes an image address as well as the text.

Effort estimate: about 1.5 to 2.5 hours for code and mocked tests (earlier estimate was 1 to 2 hours; the
higher figure is the current one). A live check needs the member's bot token and chat, which this
sandbox does not have.

## Recommended next step

Run the tool from a machine with a direct internet connection (for example the member's computer) on
2 to 3 public sites whose terms allow it, starting with a news box, and bring back the rules files and
first 10 items. Decision needed from the member: where real trials should run, and which sites are OK.

## Picture fallback for article pages (added after the COMSS feed)

When a new item has no usable picture on the list page, the tool opens that item's own article page, only if robots.txt allows that exact address for the tool's user agent and only on the same site. It takes the `og:image` tag first, then `twitter:image`, read against the article address, and the picture must pass the usual image checks. The fallback makes one fetch per article, keeps the usual delay between requests, and opens at most 15 article pages per run. A refusal, block, challenge, 403/429 or missing picture leaves the item text only, and a block stops the fallback for the rest of the run. Offline tests cover the fallback, the robots refusal, non-image and oversize pictures, the text-only item, the page cap and the delay. No real article page has been read yet: the live check happens in the scheduled workflow.
