#!/usr/bin/env python3
"""Turn one public web page that lists items into an RSS 2.0 feed file.

Usage:
  python site_to_feed.py RULES.json -o OUTPUT.xml

The rules file says where the items are on the page (CSS selectors). See README.md.
Only public pages are read. robots.txt is obeyed, and a block, a challenge or a 403
stops the run without retrying.
"""

import argparse
import codecs
import datetime as dt
import email.utils
import json
import os
import re
import sys
import tempfile
import time
import urllib.parse
import urllib.robotparser
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field, fields
from http.cookiejar import DefaultCookiePolicy

import requests
from bs4 import BeautifulSoup

USER_AGENT_NAME = "SiteToFeed"
USER_AGENT_VERSION = "0.1"
MEDIA_NS = "http://search.yahoo.com/mrss/"

DEFAULT_TIMEOUT = 15.0
MAX_TIMEOUT = 30.0
DEFAULT_MIN_DELAY = 2.0
MIN_DELAY_FLOOR = 1.0
DEFAULT_PAGE_LIMIT = 2_000_000
DEFAULT_IMAGE_LIMIT = 3_000_000
MAX_LIMIT = 10_000_000
ROBOTS_LIMIT = 500_000
BLOCK_STATUSES = {401, 403, 429, 503}
CHALLENGE_MARKERS = (
    "just a moment...",
    "challenge-platform",
    "cf-chl",
    "verify you are human",
    "are you a robot",
)
IMAGE_TYPES = {"image/jpeg": "image/jpeg", "image/jpg": "image/jpeg", "image/png": "image/png"}
JPEG_START = b"\xff\xd8\xff"
PNG_START = b"\x89PNG\r\n\x1a\n"
MAX_ARTICLE_PAGES = 15  # article pages one run may open to look for a picture (fallback only)


class SiteToFeedError(Exception):
    """A plain message for the member. The run stops or skips with it."""


class RequestFailed(SiteToFeedError):
    """A download could not be completed (network error, error status, or too large)."""


class TooLarge(RequestFailed):
    pass


class RobotsRefused(SiteToFeedError):
    pass


class BlockedError(SiteToFeedError):
    """The site blocked, challenged or refused the request. The whole run stops."""


class SkipImage(SiteToFeedError):
    """One image is left out of the feed. The item itself is still kept."""


@dataclass
class Rules:
    page_url: str
    contact: str
    item_selector: str
    title_selector: str
    link_selector: str
    container_selector: str = ""
    feed_title: str = ""
    feed_description: str = ""
    date_selector: str = ""
    date_attr: str = ""
    description_selector: str = ""
    image_selector: str = ""
    image_attr: str = "src"
    image_hosts: list = field(default_factory=list)
    max_items: int = 30
    min_delay_seconds: float = DEFAULT_MIN_DELAY
    timeout_seconds: float = DEFAULT_TIMEOUT
    page_limit_bytes: int = DEFAULT_PAGE_LIMIT
    image_limit_bytes: int = DEFAULT_IMAGE_LIMIT
    guid_regex: str = ""  # optional: one group taken from the item link, used as the stable id
    guid_prefix: str = ""  # added in front of the group, for example "comss-"
    keep_items: int = 500  # how many items the feed keeps, newest first (history included)


@dataclass
class Item:
    title: str
    link: str
    description: str
    pub_date: dt.datetime
    image_url: str = ""
    image_type: str = ""
    image_length: int = 0
    guid: str = ""  # stable id; the link when the rules give no guid pattern


def check_contact(contact):
    text = (contact or "").strip()
    if len(text) < 5 or text.upper().startswith("REPLACE"):
        raise SiteToFeedError(
            "Set your contact in the rules file first (an email address or a project link). "
            "Sites use it to reach the person behind the reader."
        )
    return text


def load_rules(path):
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, json.JSONDecodeError) as exc:
        raise SiteToFeedError(f"Could not read the rules file ({type(exc).__name__}).") from None
    if not isinstance(data, dict):
        raise SiteToFeedError("The rules file must be a JSON object.")

    known = {f.name for f in fields(Rules)}
    unknown = sorted(set(data) - known)
    if unknown:
        raise SiteToFeedError("The rules file has keys I do not know: " + ", ".join(unknown))
    required = ("page_url", "contact", "item_selector", "title_selector", "link_selector")
    missing = [key for key in required if not data.get(key)]
    if missing:
        raise SiteToFeedError("The rules file is missing: " + ", ".join(missing))

    rules = Rules(**data)
    scheme = urllib.parse.urlsplit(rules.page_url).scheme
    if scheme not in ("http", "https"):
        raise SiteToFeedError("The page address must start with http:// or https://")
    check_contact(rules.contact)
    for name in ("container_selector", "item_selector", "title_selector", "link_selector",
                 "date_selector", "description_selector", "image_selector"):
        selector = getattr(rules, name)
        if selector:
            try:
                BeautifulSoup("", "html.parser").select(selector)
            except Exception:
                raise SiteToFeedError(f"The selector for {name} is not valid CSS.") from None

    rules.timeout_seconds = min(max(float(rules.timeout_seconds), 1.0), MAX_TIMEOUT)
    rules.min_delay_seconds = max(float(rules.min_delay_seconds), MIN_DELAY_FLOOR)
    rules.page_limit_bytes = min(max(int(rules.page_limit_bytes), 1), MAX_LIMIT)
    rules.image_limit_bytes = min(max(int(rules.image_limit_bytes), 1), MAX_LIMIT)
    rules.max_items = min(max(int(rules.max_items), 1), 200)
    rules.keep_items = min(max(int(rules.keep_items), 1), 5000)
    rules.image_hosts = [host.lower() for host in rules.image_hosts]
    if rules.guid_regex:
        try:
            if re.compile(rules.guid_regex).groups < 1:
                raise re.error("no group")
        except re.error:
            raise SiteToFeedError("The guid_regex in the rules file must have one group in brackets.") from None
    return rules


def host_of(url):
    return urllib.parse.urlsplit(url).netloc.lower()


class Fetcher:
    """Downloads with timeouts, size caps, a delay per host, robots.txt and no cookies."""

    def __init__(self, contact, *, timeout=DEFAULT_TIMEOUT, min_delay=DEFAULT_MIN_DELAY,
                 page_limit=DEFAULT_PAGE_LIMIT, image_limit=DEFAULT_IMAGE_LIMIT,
                 session=None, clock=time.monotonic, sleep=time.sleep):
        contact = check_contact(contact)
        self.user_agent = f"{USER_AGENT_NAME}/{USER_AGENT_VERSION} (+{contact})"
        self.session = session or self._make_session(self.user_agent)
        self.timeout = timeout
        self.min_delay = max(min_delay, MIN_DELAY_FLOOR)
        self.page_limit = page_limit
        self.image_limit = image_limit
        self.clock = clock
        self.sleep = sleep
        self._last_request = {}
        self._robots = {}
        self._images = {}

    @staticmethod
    def _make_session(user_agent):
        session = requests.Session()
        session.trust_env = False  # ignore environment proxies and .netrc logins
        session.cookies.set_policy(DefaultCookiePolicy(allowed_domains=[]))  # store no cookies
        session.headers.update({
            "User-Agent": user_agent,
            "Accept": "text/html,application/xhtml+xml,image/jpeg,image/png;q=0.8,*/*;q=0.5",
        })
        return session

    def _wait_for_host(self, host):
        last = self._last_request.get(host)
        if last is not None:
            remaining = self.min_delay - (self.clock() - last)
            if remaining > 0:
                self.sleep(remaining)
        self._last_request[host] = self.clock()

    def _get(self, url, limit, allow_redirects=True):
        """Return (status, headers, body, final_url). Blocks raise BlockedError; size or network problems raise RequestFailed."""
        host = host_of(url)
        self._wait_for_host(host)
        try:
            resp = self.session.get(url, timeout=self.timeout, stream=True,
                                    allow_redirects=allow_redirects)
        except requests.RequestException as exc:
            raise RequestFailed(f"Could not reach {host} ({type(exc).__name__}).") from None
        try:
            if resp.status_code in BLOCK_STATUSES:
                raise BlockedError(
                    f"{host} answered with status {resp.status_code}. This looks like a block or a "
                    "login wall, so I stopped and did not try again."
                )
            declared = resp.headers.get("Content-Length", "")
            if declared.isdigit() and int(declared) > limit:
                raise TooLarge(f"The file from {host} is larger than the limit, so I skipped it.")
            chunks, total = [], 0
            for chunk in resp.iter_content(65536):
                total += len(chunk)
                if total > limit:
                    raise TooLarge(f"The file from {host} is larger than the limit, so I skipped it.")
                chunks.append(chunk)
            return resp.status_code, resp.headers, b"".join(chunks), resp.url
        finally:
            resp.close()

    def _robots_for(self, url):
        parts = urllib.parse.urlsplit(url)
        key = (parts.scheme, parts.netloc.lower())
        if key not in self._robots:
            self._robots[key] = self._load_robots(f"{parts.scheme}://{parts.netloc}/robots.txt")
        return self._robots[key]

    def _load_robots(self, robots_url):
        parser = urllib.robotparser.RobotFileParser(robots_url)
        parser.unreadable = False
        try:
            status, _, body, _ = self._get(robots_url, ROBOTS_LIMIT)
        except RequestFailed:  # includes too large: the rules cannot be read, so read nothing
            parser.disallow_all = True
            parser.unreadable = True
            return parser
        if 200 <= status < 300:
            parser.parse(body.decode("utf-8", "replace").splitlines())
        elif 400 <= status < 500:
            parser.allow_all = True  # no robots.txt means no rules
        else:
            parser.disallow_all = True
            parser.unreadable = True
        return parser

    def allowed_by_robots(self, url):
        return self._robots_for(url).can_fetch(USER_AGENT_NAME, url)

    def article_allowed(self, url):
        """True when robots.txt allows this exact article address for our user agent. No request is made."""
        robots = self._robots_for(url)
        return not robots.unreadable and robots.can_fetch(USER_AGENT_NAME, url)

    def fetch_page(self, url):
        """Return (body bytes, Content-Type header text) for the page."""
        robots = self._robots_for(url)
        if robots.unreadable:
            raise RobotsRefused(
                f"Could not read the robots.txt of {host_of(url)}, so nothing was read from that page."
            )
        if not robots.can_fetch(USER_AGENT_NAME, url):
            raise RobotsRefused(
                f"Refused: the site's robots.txt does not allow reading {urllib.parse.urlsplit(url).path or '/'}. "
                "Nothing was read from that page."
            )
        host = host_of(url)
        status, headers, body, final_url = self._get(url, self.page_limit)
        if status != 200:
            raise RequestFailed(f"The page answered with status {status}, so nothing was written.")
        if host_of(final_url) != host:
            raise RequestFailed("The page moved to another site, so I stopped and wrote nothing.")
        lowered = body[:200000].lower()
        if any(marker.encode() in lowered for marker in CHALLENGE_MARKERS):
            raise BlockedError(
                "The site showed a check page (a browser or robot challenge) instead of the content. "
                "I stopped here. This tool does not get past such checks."
            )
        return body, headers.get("Content-Type", "")

    def fetch_image(self, url, allowed_hosts):
        """Return (content_type, length) for a small public JPEG or PNG. Raises SkipImage otherwise."""
        if url in self._images:
            cached = self._images[url]
            if isinstance(cached, SkipImage):
                raise cached
            return cached
        try:
            result = self._fetch_image_uncached(url, allowed_hosts)
        except SkipImage as exc:
            self._images[url] = exc
            raise
        self._images[url] = result
        return result

    def _fetch_image_uncached(self, url, allowed_hosts):
        parts = urllib.parse.urlsplit(url)
        if parts.scheme not in ("http", "https"):
            raise SkipImage("An image address was not http or https, so I skipped it.")
        if parts.netloc.lower() not in allowed_hosts:
            raise SkipImage(f"An image is on {parts.netloc}, which is not the site or a listed image host.")
        if not self.allowed_by_robots(url):
            raise SkipImage(f"robots.txt does not allow the image on {parts.netloc}.")
        try:
            status, headers, body, _ = self._get(url, self.image_limit, allow_redirects=False)
        except TooLarge:
            raise SkipImage("An image is larger than the size limit, so I skipped it.") from None
        except RequestFailed:
            raise SkipImage("An image could not be downloaded, so I skipped it.") from None
        if status != 200:
            raise SkipImage(f"An image answered with status {status}, so I skipped it.")
        declared = headers.get("Content-Type", "").split(";")[0].strip().lower()
        content_type = IMAGE_TYPES.get(declared)
        if content_type is None:
            raise SkipImage("An image was not a JPEG or PNG, so I skipped it.")
        magic_ok = body.startswith(JPEG_START) if content_type == "image/jpeg" else body.startswith(PNG_START)
        if not magic_ok:
            raise SkipImage("An image did not match its type, so I skipped it.")
        return content_type, len(body)


def _text(element):
    if element is None:
        return ""
    return " ".join(element.get_text(" ").split())


def _href(element, base):
    if element is None:
        return ""
    anchor = element if element.name == "a" else element.find("a", href=True)
    if anchor is None or not anchor.get("href"):
        return ""
    return urllib.parse.urljoin(base, anchor["href"].strip())


def _first_srcset_url(value):
    """The first address in a srcset value: "a.jpg 320w, b.jpg 640w" gives "a.jpg"."""
    parts = (value or "").split(",")[0].split()
    return parts[0] if parts else ""


def _image_address(element, attr):
    """The image address of an <img>: the plain attribute first, then the lazy-load ones.
    A data: placeholder (common on lazy-loaded images) is skipped, so the real address is used."""
    candidates = (element.get(attr), element.get("data-src"),
                  _first_srcset_url(element.get("data-srcset")), _first_srcset_url(element.get("srcset")))
    for raw in candidates:
        raw = (raw or "").strip()
        if raw and not raw.lower().startswith("data:"):
            return raw
    return ""


def _parse_date(text):
    text = (text or "").strip()
    if not text:
        return None
    try:
        parsed = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        try:
            parsed = email.utils.parsedate_to_datetime(text)
        except (TypeError, ValueError, IndexError):
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed


CHARSET_IN_HEADER = re.compile(r"charset\s*=\s*[\"']?\s*([A-Za-z0-9._:-]+)", re.IGNORECASE)
CHARSET_IN_PAGE = re.compile(rb"charset\s*=\s*[\"']?\s*([A-Za-z0-9._:-]+)", re.IGNORECASE)


def _known_codec(name):
    try:
        return codecs.lookup(name).name
    except LookupError:
        return ""


def decode_page(body, content_type=""):
    """Text of a page. The charset the server sends in its header wins; otherwise the page's own
    charset tag is used; otherwise UTF-8. Undecodable bytes are replaced, never silently dropped."""
    match = CHARSET_IN_HEADER.search(content_type or "")
    if match and _known_codec(match.group(1)):
        return body.decode(_known_codec(match.group(1)), "replace")
    match = CHARSET_IN_PAGE.search(body[:4096])
    if match and _known_codec(match.group(1).decode("ascii")):
        return body.decode(_known_codec(match.group(1).decode("ascii")), "replace")
    return body.decode("utf-8", "replace")


def parse_items(page, rules, page_url, now, content_type=""):
    """Return (items, notes) from a saved page. Pure: no network. `page` is the bytes or text of the page."""
    if isinstance(page, bytes):
        page = decode_page(page, content_type)
    soup = BeautifulSoup(page, "html.parser")
    base = page_url
    base_tag = soup.find("base", href=True)
    if base_tag:
        base = urllib.parse.urljoin(page_url, base_tag["href"])

    scope = soup
    if rules.container_selector:
        boxes = soup.select(rules.container_selector)
        if len(boxes) != 1:
            raise SiteToFeedError(
                f"The box selector matched {len(boxes)} boxes on the page, but it must match exactly one. "
                "Make the container selector more exact."
            )
        scope = boxes[0]

    items, notes = [], []
    for block in scope.select(rules.item_selector):
        if len(items) >= rules.max_items:
            break
        title = _text(block.select_one(rules.title_selector))
        link = _href(block.select_one(rules.link_selector), base)
        if not title or not link:
            notes.append("One item had no title or no link, so I left it out.")
            continue
        guid = link
        if rules.guid_regex:
            found = re.search(rules.guid_regex, link)
            if not found:
                notes.append("One item had no id in its link, so I left it out.")
                continue
            guid = rules.guid_prefix + found.group(1)
        description = _text(block.select_one(rules.description_selector)) if rules.description_selector else ""
        description = description[:1000] or title

        pub_date = None
        if rules.date_selector:
            date_el = block.select_one(rules.date_selector)
            if date_el is not None:
                raw = date_el.get(rules.date_attr) if rules.date_attr else date_el.get_text(" ")
                pub_date = _parse_date(raw)
        if pub_date is None:
            pub_date = now

        image_url = ""
        if rules.image_selector:
            image_el = block.select_one(rules.image_selector)
            if image_el is not None:
                raw = _image_address(image_el, rules.image_attr)
                if raw:
                    image_url = urllib.parse.urljoin(base, raw)

        items.append(Item(title=title, link=link, description=description,
                          pub_date=pub_date, image_url=image_url, guid=guid))
    return items, notes


def read_history(path):
    """Items from a feed written earlier, in the feed's order (newest first). A missing file gives none.
    A file that is not a readable RSS feed stops the run, so no history is ever lost by overwriting it."""
    if not path or not os.path.exists(path):
        return []
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        raise SiteToFeedError(
            "The earlier feed file could not be read, so nothing was written and the old file is kept."
        ) from None
    if root.tag != "rss":
        raise SiteToFeedError("The earlier file is not an RSS feed, so nothing was written.")

    def text(element, tag):
        child = element.find(tag)
        return (child.text or "").strip() if child is not None else ""

    items = []
    for el in root.findall("./channel/item"):
        guid, title, link = text(el, "guid"), text(el, "title"), text(el, "link")
        if not (guid and title and link):
            continue
        pub_date = _parse_date(text(el, "pubDate")) or dt.datetime(1970, 1, 1, tzinfo=dt.timezone.utc)
        item = Item(title=title, link=link, description=text(el, "description"),
                    pub_date=pub_date, guid=guid)
        enclosure = el.find("enclosure")
        if enclosure is not None and enclosure.get("url"):
            item.image_url = enclosure.get("url", "")
            item.image_type = enclosure.get("type", "")
            try:
                item.image_length = int(enclosure.get("length", "0") or 0)
            except ValueError:
                item.image_length = 0
        items.append(item)
    return items


def attach_images(items, fetcher, rules, page_url):
    """Check each item's image and fill its type and length. Bad images are dropped, the item stays."""
    notes = []
    allowed_hosts = {host_of(page_url)} | set(rules.image_hosts)
    for item in items:
        if not item.image_url:
            continue
        try:
            item.image_type, item.image_length = fetcher.fetch_image(item.image_url, allowed_hosts)
        except SkipImage as exc:
            notes.append(f"{item.title[:60]}: {exc}")
            item.image_url = ""
    return notes


def preview_image_candidates(body, content_type, article_url):
    """Picture addresses from an article page's standard preview tags: og:image first, then twitter:image.
    Only the first of each is used. Relative addresses are read against the article page's own address."""
    text = decode_page(body, content_type) if isinstance(body, bytes) else body
    soup = BeautifulSoup(text, "html.parser")
    og, twitter = [], []
    for meta in soup.find_all("meta"):
        keys = {(meta.get(attr) or "").strip().lower() for attr in ("property", "name")}
        content = (meta.get("content") or "").strip()
        if not content or content.lower().startswith("data:"):
            continue
        if "og:image" in keys:
            og.append(content)
        elif "twitter:image" in keys:
            twitter.append(content)
    return [urllib.parse.urljoin(article_url, raw) for raw in og[:1] + twitter[:1]]


def attach_article_images(items, fetcher, rules, page_url, page_limit=MAX_ARTICLE_PAGES):
    """Fallback for new items with no usable picture from the list page: open the item's own article page
    and take its preview picture. Same site only; robots.txt is obeyed for the exact address; one fetch per
    article; at most page_limit article pages per run. A refusal, a block or a challenge leaves the item
    without a picture, and a block stops the fallback for the rest of the run."""
    notes = []
    page_host = host_of(page_url)
    allowed_hosts = {page_host} | set(rules.image_hosts)
    opened = 0
    for item in items:
        if item.image_url:
            continue
        title = item.title[:60]
        if host_of(item.link) != page_host:
            continue  # articles on other sites are never opened
        if not fetcher.article_allowed(item.link):
            continue  # robots.txt does not allow this address: not requested, no picture
        if opened >= page_limit:
            notes.append(f"The picture check stopped after {page_limit} article pages in this run.")
            break
        opened += 1
        try:
            body, content_type = fetcher.fetch_page(item.link)
        except BlockedError:
            notes.append(f"{title}: the site blocked or challenged the article page, so the picture check stopped for this run.")
            break
        except SiteToFeedError:
            continue  # refused, too large, or failed: the item simply has no picture
        blocked = False
        for url in preview_image_candidates(body, content_type, item.link):
            try:
                item.image_type, item.image_length = fetcher.fetch_image(url, allowed_hosts)
                item.image_url = url
                break
            except SkipImage as exc:
                notes.append(f"{title}: {exc}")
            except BlockedError:
                blocked = True
                break
        if blocked:
            notes.append(f"{title}: the site blocked an image, so the picture check stopped for this run.")
            break
    return notes


def _sub(parent, tag, text, **attrs):
    element = ET.SubElement(parent, tag, attrs)
    element.text = text
    return element


def build_feed(rules, items, now):
    """Return RSS 2.0 XML bytes for the items."""
    ET.register_namespace("media", MEDIA_NS)
    rss = ET.Element("rss", version="2.0")
    channel = ET.SubElement(rss, "channel")
    _sub(channel, "title", rules.feed_title or rules.page_url)
    _sub(channel, "link", rules.page_url)
    _sub(channel, "description", rules.feed_description or f"Items from {rules.page_url}")
    _sub(channel, "lastBuildDate", email.utils.format_datetime(now.astimezone(dt.timezone.utc)))
    for item in items:
        el = ET.SubElement(channel, "item")
        _sub(el, "title", item.title)
        _sub(el, "link", item.link)
        _sub(el, "description", item.description)
        _sub(el, "pubDate", email.utils.format_datetime(item.pub_date.astimezone(dt.timezone.utc)))
        guid = item.guid or item.link
        is_url = guid.startswith(("http://", "https://"))
        _sub(el, "guid", guid, isPermaLink="true" if is_url else "false")
        if item.image_url:
            ET.SubElement(el, "enclosure", url=item.image_url,
                          length=str(item.image_length), type=item.image_type)
            ET.SubElement(el, f"{{{MEDIA_NS}}}content", url=item.image_url,
                          type=item.image_type, medium="image")
    ET.indent(rss)
    return ET.tostring(rss, encoding="utf-8", xml_declaration=True)


def run(rules, fetcher, now=None, history=None):
    """Fetch the page and its images. Returns (feed_items, notes, feed_bytes).

    With history (items from the feed written before), items already known by their guid are not
    checked or sent again, items that left the page are kept, and new items go on top in page order."""
    now = now or dt.datetime.now(dt.timezone.utc)
    history = history or []
    page_bytes, content_type = fetcher.fetch_page(rules.page_url)
    items, notes = parse_items(page_bytes, rules, rules.page_url, now, content_type)
    if not items:
        raise SiteToFeedError(
            "No items were found on the page. Check the item selector in the rules file."
        )
    known = {old.guid or old.link for old in history}
    new_items = [item for item in items if (item.guid or item.link) not in known]
    notes += attach_images(new_items, fetcher, rules, rules.page_url)
    notes += attach_article_images(new_items, fetcher, rules, rules.page_url)
    feed_items = (new_items + history)[:rules.keep_items]
    return feed_items, notes, build_feed(rules, feed_items, now)


def write_atomic(path, data):
    directory = os.path.dirname(os.path.abspath(path))
    fd, tmp_path = tempfile.mkstemp(dir=directory, suffix=".tmp")
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    os.chmod(tmp_path, 0o644)
    os.replace(tmp_path, path)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Turn a public page with a list of items into an RSS 2.0 feed.")
    parser.add_argument("rules", help="JSON rules file (see README.md)")
    parser.add_argument("-o", "--output", required=True, help="where to write the feed XML")
    parser.add_argument("--history", default="",
                        help="an earlier feed file; its items are kept in the new feed (may be the same path as -o)")
    args = parser.parse_args(argv)
    try:
        rules = load_rules(args.rules)
        history = read_history(args.history)
        fetcher = Fetcher(rules.contact, timeout=rules.timeout_seconds,
                          min_delay=rules.min_delay_seconds, page_limit=rules.page_limit_bytes,
                          image_limit=rules.image_limit_bytes)
        items, notes, data = run(rules, fetcher, history=history)
        write_atomic(args.output, data)
    except SiteToFeedError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(f"Wrote {len(items)} item(s) to {args.output}")
    for note in notes:
        print(f"Note: {note}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
