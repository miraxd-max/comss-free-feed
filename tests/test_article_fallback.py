"""Offline tests for the article-page picture fallback (COMSS feed). Saved fixtures and a fake network only."""
import datetime as dt
import json
import os
import sys
import tempfile
import unittest
import urllib.robotparser
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import site_to_feed as s2f  # noqa: E402
from fakeweb import FakeResponse, FakeSession, image, read_fixture  # noqa: E402

PAGE_URL = "https://www.comss.ru/list.php?c=club"
COMSS = "https://www.comss.ru"
CDN = "https://cdn.comss.ru"
RULES = os.path.join(ROOT, "rules", "comss-club.json")
NOW = dt.datetime(2026, 12, 7, 12, 0, tzinfo=dt.timezone.utc)
PAGE_TYPE = "text/html;charset=windows-1251"
MEDIA = "{http://search.yahoo.com/mrss/}"
MINITOOL_ID = "16682"
MINITOOL_TAG = f'<a href="page.php?id={MINITOOL_ID}"><img class="img-icon" src="https://cdn.comss.ru/logo/MiniTool-Video-Converter.png?class=thumbnails" /></a>'
OG_IMAGE = f"{COMSS}/img/offer/minitool-big.jpg"
TWITTER_IMAGE = f"{COMSS}/img/offer/minitool-twitter.jpg"


def rules_with(**overrides):
    with open(RULES, encoding="utf-8") as fh:
        data = json.load(fh)
    data.update(overrides)
    fd, path = tempfile.mkstemp(suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh)
    try:
        return s2f.load_rules(path)
    finally:
        os.remove(path)


def robots_response(body):
    return FakeResponse(200, body, {"Content-Type": "text/plain"}, f"{COMSS}/robots.txt")


def page_response(body, url):
    return FakeResponse(200, body, {"Content-Type": "text/html; charset=utf-8"}, url)


def article_html(name):
    return read_fixture(name)


class ArticleSession(FakeSession):
    """Fake network: exact-URL routes, plus fake small thumbnails for any cdn.comss.ru picture."""

    def get(self, url, timeout=None, stream=False, allow_redirects=True):
        if url.startswith(CDN + "/") and url != CDN + "/robots.txt":
            self.requested.append(url)
            if url.split("?")[0].lower().endswith(".png"):
                return FakeResponse(200, b"\x89PNG\r\n\x1a\n" + b"0" * 64, {"Content-Type": "image/png"}, url)
            return FakeResponse(200, b"\xff\xd8\xff" + b"0" * 64, {"Content-Type": "image/jpeg"}, url)
        return super().get(url, timeout=timeout, stream=stream, allow_redirects=allow_redirects)


def base_routes(list_page, robots=None):
    return {
        f"{COMSS}/robots.txt": robots_response(robots if robots is not None else read_fixture("comss_robots.txt")),
        f"{CDN}/robots.txt": FakeResponse(200, read_fixture("comss_cdn_robots.txt"),
                                          {"Content-Type": "text/plain"}, f"{CDN}/robots.txt"),
        PAGE_URL: FakeResponse(200, list_page, {"Content-Type": PAGE_TYPE}, PAGE_URL),
    }


def saved_list_without_minitool_picture():
    body = read_fixture("comss_list_club_cp1251.html")
    assert body.count(MINITOOL_TAG.encode()) == 1
    return body.replace(MINITOOL_TAG.encode(), f'<a href="page.php?id={MINITOOL_ID}"></a>'.encode())


def synthetic_list(count):
    """A list page with `count` items and no pictures, shaped like the COMSS list."""
    rows = []
    for n in range(count):
        rows.append(
            f'<div class="row"><div class="list_title clip"><a href="page.php?id={9000 + n}">'
            f"Offer number {n + 1}</a></div></div>"
        )
    return ("<!DOCTYPE html><html><head><meta charset=\"utf-8\"></head><body>"
            + "".join(rows) + "</body></html>").encode("utf-8")


def run_with(session, rules, fetcher_kwargs=None):
    fetcher = s2f.Fetcher(rules.contact, session=session, sleep=lambda seconds: None, **(fetcher_kwargs or {}))
    return s2f.run(rules, fetcher, now=NOW)


def article_requests(session):
    return [url for url in session.requested if url.startswith(COMSS + "/page.php")]


def entry_by_guid(data, guid):
    for entry in ET.fromstring(data).findall("./channel/item"):
        if entry.find("guid").text == guid:
            return entry
    raise AssertionError(f"no entry {guid}")


class FallbackWorksTests(unittest.TestCase):
    def test_picture_is_taken_from_the_article_page_when_the_list_has_none(self):
        routes = base_routes(saved_list_without_minitool_picture())
        routes[f"{COMSS}/page.php?id={MINITOOL_ID}"] = page_response(
            article_html("comss_article_with_og.html"), f"{COMSS}/page.php?id={MINITOOL_ID}")
        routes[OG_IMAGE] = image("kettle.jpg", OG_IMAGE)
        session = ArticleSession(routes)
        items, notes, data = run_with(session, rules_with())
        first = items[0]
        self.assertEqual(first.guid, "comss-16682")
        self.assertEqual(first.image_url, OG_IMAGE)
        self.assertEqual(first.image_type, "image/jpeg")
        self.assertEqual(article_requests(session), [f"{COMSS}/page.php?id={MINITOOL_ID}"])
        self.assertEqual(notes, [])
        entry = entry_by_guid(data, "comss-16682")
        self.assertEqual(entry.find("enclosure").get("url"), OG_IMAGE)
        self.assertEqual(entry.find(MEDIA + "content").get("url"), OG_IMAGE)
        # The other fourteen items keep their list pictures and open no article page.
        self.assertEqual(len(article_requests(session)), 1)

    def test_twitter_image_is_used_when_og_image_is_unusable(self):
        page = (b'<html><head><meta charset="utf-8">'
                b'<meta property="og:image" content="img/offer/missing-og.jpg">'
                b'<meta name="twitter:image" content="img/offer/minitool-twitter.jpg">'
                b"</head><body></body></html>")
        routes = base_routes(saved_list_without_minitool_picture())
        routes[f"{COMSS}/page.php?id={MINITOOL_ID}"] = page_response(page, f"{COMSS}/page.php?id={MINITOOL_ID}")
        routes[TWITTER_IMAGE] = image("lamp.png", TWITTER_IMAGE)
        session = ArticleSession(routes)
        items, _, data = run_with(session, rules_with())
        self.assertEqual(items[0].image_url, TWITTER_IMAGE)
        self.assertEqual(items[0].image_type, "image/png")
        og_index = session.requested.index(f"{COMSS}/img/offer/missing-og.jpg")
        self.assertLess(og_index, session.requested.index(TWITTER_IMAGE))

    def test_relative_picture_address_is_read_against_the_article_address(self):
        page = b'<meta property="og:image" content="../img/offer/x.jpg">'
        candidates = s2f.preview_image_candidates(page, "text/html", f"{COMSS}/page.php?id=5")
        self.assertEqual(candidates, [f"{COMSS}/img/offer/x.jpg"])

    def test_og_and_twitter_are_read_in_that_order_and_data_placeholders_are_skipped(self):
        page = (b'<meta name="twitter:image" content="https://www.comss.ru/t.jpg">'
                b'<meta property="og:image" content="data:image/gif;base64,R0lG">'
                b'<meta property="og:image" content="https://www.comss.ru/o.jpg">')
        candidates = s2f.preview_image_candidates(page, "text/html", f"{COMSS}/page.php?id=5")
        self.assertEqual(candidates, ["https://www.comss.ru/o.jpg", "https://www.comss.ru/t.jpg"])

    def test_list_pictures_present_means_no_article_page_is_opened(self):
        session = ArticleSession(base_routes(read_fixture("comss_list_club_cp1251.html")))
        items, notes, _ = run_with(session, rules_with())
        self.assertEqual(len(items), 15)
        self.assertEqual(article_requests(session), [])
        self.assertEqual(notes, [])


class NoPictureStaysTextOnlyTests(unittest.TestCase):
    def test_article_without_preview_tags_leaves_the_item_text_only(self):
        routes = base_routes(saved_list_without_minitool_picture())
        routes[f"{COMSS}/page.php?id={MINITOOL_ID}"] = page_response(
            article_html("comss_article_no_image.html"), f"{COMSS}/page.php?id={MINITOOL_ID}")
        session = ArticleSession(routes)
        items, notes, data = run_with(session, rules_with())
        self.assertEqual(items[0].image_url, "")
        self.assertEqual(len(items), 15)
        entry = entry_by_guid(data, "comss-16682")
        self.assertIsNone(entry.find("enclosure"))
        self.assertIsNone(entry.find(MEDIA + "content"))
        self.assertIn("MiniTool", entry.find("title").text)
        self.assertNotIn(f"{COMSS}/img/offer/body-photo-only.jpg", session.requested)

    def test_article_page_missing_from_the_site_leaves_the_item_text_only(self):
        session = ArticleSession(base_routes(saved_list_without_minitool_picture()))
        items, notes, data = run_with(session, rules_with())
        self.assertEqual(len(items), 15)
        self.assertEqual(items[0].image_url, "")
        self.assertIsNone(entry_by_guid(data, "comss-16682").find("enclosure"))
        self.assertEqual(notes, [])


class RobotsTests(unittest.TestCase):
    def test_robots_refusal_stops_the_fallback(self):
        robots = b"User-agent: *\nDisallow: /page.php\n"
        session = ArticleSession(base_routes(saved_list_without_minitool_picture(), robots=robots))
        items, notes, data = run_with(session, rules_with())
        self.assertEqual(article_requests(session), [])
        self.assertEqual(items[0].image_url, "")
        self.assertEqual(len(items), 15)
        self.assertIsNone(entry_by_guid(data, "comss-16682").find("enclosure"))

    def test_saved_comss_robots_allow_the_article_address_used_here(self):
        parser = urllib.robotparser.RobotFileParser()
        parser.parse(read_fixture("comss_robots.txt").decode("utf-8").splitlines())
        self.assertTrue(parser.can_fetch("SiteToFeed", f"{COMSS}/page.php?id={MINITOOL_ID}"))


class RefusalsAndBlocksTests(unittest.TestCase):
    def test_article_refused_with_403_is_not_retried_and_the_run_stops_the_fallback(self):
        page = synthetic_list(3)
        routes = base_routes(page)
        routes[f"{COMSS}/page.php?id=9000"] = FakeResponse(403, b"no", {"Content-Type": "text/html"})
        session = ArticleSession(routes)
        items, notes, _ = run_with(session, rules_with(max_items=3))
        self.assertEqual(len(items), 3)
        self.assertEqual(article_requests(session), [f"{COMSS}/page.php?id=9000"])
        self.assertTrue(any("blocked" in note for note in notes))

    def test_challenge_page_stops_the_fallback(self):
        page = synthetic_list(3)
        routes = base_routes(page)
        routes[f"{COMSS}/page.php?id=9000"] = page_response(
            read_fixture("challenge_page.html"), f"{COMSS}/page.php?id=9000")
        session = ArticleSession(routes)
        items, notes, _ = run_with(session, rules_with(max_items=3))
        self.assertEqual(len(items), 3)
        self.assertEqual(article_requests(session), [f"{COMSS}/page.php?id=9000"])

    def test_article_on_another_site_is_never_opened(self):
        page = (b'<html><head><meta charset="utf-8"></head><body>'
                b'<div class="row"><div class="list_title"><a href="https://other.example.org/x?id=1">Offer</a>'
                b"</div></div></body></html>")
        session = ArticleSession(base_routes(page))
        items, _, _ = run_with(session, rules_with(max_items=1))
        self.assertEqual(len(items), 1)
        self.assertEqual([u for u in session.requested if "other.example.org" in u], [])


class ImageCheckTests(unittest.TestCase):
    def test_non_image_picture_is_dropped_and_the_item_stays(self):
        page = b'<meta property="og:image" content="img/offer/not-an-image.jpg">'
        routes = base_routes(saved_list_without_minitool_picture())
        routes[f"{COMSS}/page.php?id={MINITOOL_ID}"] = page_response(page, f"{COMSS}/page.php?id={MINITOOL_ID}")
        routes[f"{COMSS}/img/offer/not-an-image.jpg"] = FakeResponse(
            200, b"<html>not a picture</html>", {"Content-Type": "text/html"})
        session = ArticleSession(routes)
        items, notes, data = run_with(session, rules_with())
        self.assertEqual(items[0].image_url, "")
        self.assertEqual(len(items), 15)
        self.assertIsNone(entry_by_guid(data, "comss-16682").find("enclosure"))

    def test_oversize_picture_is_dropped_and_the_item_stays(self):
        routes = base_routes(saved_list_without_minitool_picture())
        routes[f"{COMSS}/page.php?id={MINITOOL_ID}"] = page_response(
            article_html("comss_article_with_og.html"), f"{COMSS}/page.php?id={MINITOOL_ID}")
        routes[OG_IMAGE] = image("kettle.jpg", OG_IMAGE)  # 2246 bytes, over the limit below
        session = ArticleSession(routes)
        items, _, data = run_with(session, rules_with(), {"image_limit": 100})
        self.assertEqual(items[0].image_url, "")
        self.assertEqual(len(items), 15)
        self.assertIsNone(entry_by_guid(data, "comss-16682").find("enclosure"))


class PageCapTests(unittest.TestCase):
    def test_page_cap_holds_at_fifteen_article_pages(self):
        session = ArticleSession(base_routes(synthetic_list(20)))
        items, notes, data = run_with(session, rules_with(max_items=20))
        self.assertEqual(len(items), 20)
        self.assertEqual(len(article_requests(session)), s2f.MAX_ARTICLE_PAGES)
        self.assertEqual(len(article_requests(session)), 15)
        self.assertTrue(any("stopped after 15" in note for note in notes))
        # Items past the cap still appear in the feed, without pictures.
        self.assertEqual(len(ET.fromstring(data).findall("./channel/item")), 20)

    def test_a_small_cap_opens_only_that_many_article_pages(self):
        rules = rules_with(max_items=4)
        session = ArticleSession(base_routes(synthetic_list(4)))
        fetcher = s2f.Fetcher("tester@example.com", session=session, sleep=lambda seconds: None)
        items, notes, _ = s2f.run(rules, fetcher, now=NOW)
        self.assertEqual(len(article_requests(session)), 4)
        session2 = ArticleSession(base_routes(synthetic_list(4)))
        fetcher2 = s2f.Fetcher("tester@example.com", session=session2, sleep=lambda seconds: None)
        page_items, _ = s2f.parse_items(synthetic_list(4), rules, PAGE_URL, NOW)
        notes2 = s2f.attach_article_images(page_items, fetcher2, rules, PAGE_URL, page_limit=2)
        self.assertEqual(article_requests(session2), [f"{COMSS}/page.php?id=9000", f"{COMSS}/page.php?id=9001"])
        self.assertTrue(any("stopped after 2" in note for note in notes2))


class DelayTests(unittest.TestCase):
    def test_article_pages_wait_the_same_delay_as_other_requests(self):
        routes = base_routes(synthetic_list(3))
        session = ArticleSession(routes)
        sleeps = []
        fetcher = s2f.Fetcher("tester@example.com", session=session, min_delay=2.0,
                              clock=lambda: 0.0, sleep=sleeps.append)
        s2f.run(rules_with(max_items=3), fetcher, now=NOW)
        www = [u for u in session.requested if u.startswith(COMSS)]
        self.assertEqual(len(article_requests(session)), 3)
        # With a fixed clock every request after the first to the same host waits the full delay.
        self.assertEqual(len(sleeps), len(www) - 1)
        self.assertTrue(all(seconds == 2.0 for seconds in sleeps))


if __name__ == "__main__":
    unittest.main()
