import datetime as dt
import io
import http.server
import json
import os
import sys
import tempfile
import threading
import unittest
import xml.etree.ElementTree as ET
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import site_to_feed as s2f  # noqa: E402
from fakeweb import (FakeResponse, FakeSession, PAGE_URL, SHOP, html, read_fixture,  # noqa: E402
                     rules_dict, standard_routes)

NOW = dt.datetime(2026, 12, 7, 12, 0, tzinfo=dt.timezone.utc)
MEDIA = "{http://search.yahoo.com/mrss/}"


def make_rules(**overrides):
    path = tempfile.mktemp(suffix=".json", dir=tempfile.gettempdir())
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(rules_dict(**overrides), fh)
    try:
        return s2f.load_rules(path)
    finally:
        os.remove(path)


def make_fetcher(routes, **kwargs):
    session = FakeSession(routes)
    fetcher = s2f.Fetcher("tester@example.com", session=session, sleep=lambda seconds: None, **kwargs)
    return fetcher, session


class GoodPageTests(unittest.TestCase):
    def test_good_page_makes_items_with_images(self):
        fetcher, _ = make_fetcher(standard_routes())
        items, notes, data = s2f.run(make_rules(), fetcher, now=NOW)
        self.assertEqual(len(items), 3)
        self.assertEqual(items[0].title, "Electric kettle 1.7 L")
        self.assertEqual(items[0].link, "https://shop.example.com/offers/kettle-2000")
        self.assertEqual(items[0].image_type, "image/jpeg")
        self.assertEqual(items[1].image_type, "image/png")
        self.assertEqual(notes, [])

    def test_dates_with_offsets_are_kept(self):
        fetcher, _ = make_fetcher(standard_routes())
        items, _, _ = s2f.run(make_rules(), fetcher, now=NOW)
        self.assertEqual(items[1].pub_date.isoformat(), "2026-12-03T14:30:00+02:00")

    def test_max_items_limits_output(self):
        fetcher, _ = make_fetcher(standard_routes())
        items, _, _ = s2f.run(make_rules(max_items=2), fetcher, now=NOW)
        self.assertEqual(len(items), 2)


class MissingImageTests(unittest.TestCase):
    def test_item_without_image_has_no_enclosure(self):
        fetcher, _ = make_fetcher(standard_routes(read_fixture("missing_image_page.html")))
        items, notes, data = s2f.run(make_rules(), fetcher, now=NOW)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[1].image_url, "")
        root = ET.fromstring(data)
        second = root.findall("./channel/item")[1]
        self.assertIsNone(second.find("enclosure"))
        self.assertIsNone(second.find(MEDIA + "content"))
        self.assertIsNotNone(root.findall("./channel/item")[0].find("enclosure"))


class RelativeLinkTests(unittest.TestCase):
    def test_relative_links_and_images_resolve_against_the_page(self):
        page_url = f"{SHOP}/catalog/offers.html"
        routes = standard_routes(read_fixture("relative_links_page.html"))
        routes[page_url] = html(read_fixture("relative_links_page.html"), page_url)
        routes[f"{SHOP}/img/kettle.jpg"] = routes[f"{SHOP}/img/kettle.jpg"]
        fetcher, _ = make_fetcher(routes)
        rules = make_rules(page_url=page_url)
        items, _, _ = s2f.run(rules, fetcher, now=NOW)
        self.assertEqual(items[0].link, f"{SHOP}/offers/kettle-2000")
        self.assertEqual(items[0].image_url, f"{SHOP}/img/kettle.jpg")
        self.assertEqual(items[1].link, f"{SHOP}/catalog/lamp.html")
        self.assertEqual(items[1].image_url, f"{SHOP}/img/lamp.png")

    def test_base_tag_is_used(self):
        body = (b'<html><head><base href="https://shop.example.com/sale/"></head><body>'
                b'<li class="offer"><h2><a href="bag.html">Bag</a></h2></li></body></html>')
        rules = make_rules()
        items, _ = s2f.parse_items(body, rules, PAGE_URL, NOW)
        self.assertEqual(items[0].link, "https://shop.example.com/sale/bag.html")


class RobotsTests(unittest.TestCase):
    def test_disallowed_path_is_refused_and_page_not_requested(self):
        routes = standard_routes()
        routes[f"{SHOP}/robots.txt"] = FakeResponse(
            200, read_fixture("robots_disallow.txt"), {"Content-Type": "text/plain"})
        fetcher, session = make_fetcher(routes)
        with self.assertRaises(s2f.RobotsRefused) as ctx:
            s2f.run(make_rules(), fetcher, now=NOW)
        self.assertIn("robots.txt", str(ctx.exception))
        self.assertNotIn(PAGE_URL, session.requested)

    def test_missing_robots_file_means_allowed(self):
        fetcher, _ = make_fetcher(standard_routes())
        routes_without = standard_routes()
        del routes_without[f"{SHOP}/robots.txt"]
        fetcher, _ = make_fetcher(routes_without)
        items, _, _ = s2f.run(make_rules(), fetcher, now=NOW)
        self.assertEqual(len(items), 3)

    def test_robots_server_error_refuses(self):
        routes = standard_routes()
        routes[f"{SHOP}/robots.txt"] = FakeResponse(500, b"oops", {}, f"{SHOP}/robots.txt")
        fetcher, session = make_fetcher(routes)
        with self.assertRaises(s2f.RobotsRefused):
            s2f.run(make_rules(), fetcher, now=NOW)
        self.assertNotIn(PAGE_URL, session.requested)


class BlockTests(unittest.TestCase):
    def test_403_stops_without_retry(self):
        routes = standard_routes()
        routes[PAGE_URL] = FakeResponse(403, b"Forbidden", {"Content-Type": "text/html"}, PAGE_URL)
        fetcher, session = make_fetcher(routes)
        with self.assertRaises(s2f.BlockedError):
            s2f.run(make_rules(), fetcher, now=NOW)
        self.assertEqual(session.requested.count(PAGE_URL), 1)

    def test_challenge_page_stops(self):
        routes = standard_routes(read_fixture("challenge_page.html"))
        fetcher, _ = make_fetcher(routes)
        with self.assertRaises(s2f.BlockedError) as ctx:
            s2f.run(make_rules(), fetcher, now=NOW)
        self.assertIn("check page", str(ctx.exception))

    def test_429_stops(self):
        routes = standard_routes()
        routes[PAGE_URL] = FakeResponse(429, b"slow down", {}, PAGE_URL)
        fetcher, _ = make_fetcher(routes)
        with self.assertRaises(s2f.BlockedError):
            s2f.run(make_rules(), fetcher, now=NOW)

    def test_403_on_image_stops_the_run(self):
        routes = standard_routes()
        routes[f"{SHOP}/img/lamp.png"] = FakeResponse(403, b"no", {}, f"{SHOP}/img/lamp.png")
        fetcher, _ = make_fetcher(routes)
        with self.assertRaises(s2f.BlockedError):
            s2f.run(make_rules(), fetcher, now=NOW)


class SizeLimitTests(unittest.TestCase):
    def test_page_over_limit_is_refused(self):
        big = b"<html>" + b"x" * 3_000_000 + b"</html>"
        routes = standard_routes(big)
        fetcher, _ = make_fetcher(routes, page_limit=1_000_000)
        with self.assertRaises(s2f.TooLarge):
            s2f.run(make_rules(), fetcher, now=NOW)

    def test_image_over_limit_is_skipped_and_item_kept(self):
        routes = standard_routes()
        routes[f"{SHOP}/img/kettle.jpg"] = FakeResponse(
            200, b"\xff\xd8\xff" + b"0" * 5000, {"Content-Type": "image/jpeg"}, f"{SHOP}/img/kettle.jpg")
        fetcher, _ = make_fetcher(routes, image_limit=1000)
        items, notes, data = s2f.run(make_rules(), fetcher, now=NOW)
        self.assertEqual(len(items), 3)
        self.assertEqual(items[0].image_url, "")
        self.assertTrue(any("size limit" in note for note in notes))


class ImageSafetyTests(unittest.TestCase):
    def test_image_on_other_host_is_not_fetched(self):
        routes = standard_routes()
        other = "https://cdn.other.example/kettle.jpg"
        routes[PAGE_URL] = html(read_fixture("good_page.html").replace(
            b"https://shop.example.com/img/kettle.jpg", other.encode()))
        fetcher, session = make_fetcher(routes)
        items, notes, _ = s2f.run(make_rules(), fetcher, now=NOW)
        self.assertNotIn(other, session.requested)
        self.assertEqual(items[0].image_url, "")
        self.assertTrue(any("not the site" in note for note in notes))

    def test_listed_cdn_host_is_fetched(self):
        cdn = "https://cdn.other.example"
        routes = standard_routes()
        routes[f"{cdn}/kettle.jpg"] = FakeResponse(
            200, read_fixture("images", "kettle.jpg"), {"Content-Type": "image/jpeg"}, f"{cdn}/kettle.jpg")
        routes[f"{cdn}/robots.txt"] = FakeResponse(404, b"", {}, f"{cdn}/robots.txt")
        routes[PAGE_URL] = html(read_fixture("good_page.html").replace(
            b"https://shop.example.com/img/kettle.jpg", f"{cdn}/kettle.jpg".encode()))
        fetcher, _ = make_fetcher(routes)
        rules = make_rules(image_hosts=["cdn.other.example"])
        items, _, _ = s2f.run(rules, fetcher, now=NOW)
        self.assertEqual(items[0].image_url, f"{cdn}/kettle.jpg")

    def test_non_image_content_is_skipped(self):
        routes = standard_routes()
        routes[f"{SHOP}/img/kettle.jpg"] = FakeResponse(
            200, b"<html>hi</html>", {"Content-Type": "text/html"}, f"{SHOP}/img/kettle.jpg")
        fetcher, _ = make_fetcher(routes)
        items, notes, _ = s2f.run(make_rules(), fetcher, now=NOW)
        self.assertEqual(items[0].image_url, "")

    def test_image_type_must_match_its_bytes(self):
        routes = standard_routes()
        routes[f"{SHOP}/img/kettle.jpg"] = FakeResponse(
            200, b"GIF89a-not-jpeg", {"Content-Type": "image/jpeg"}, f"{SHOP}/img/kettle.jpg")
        fetcher, _ = make_fetcher(routes)
        items, notes, _ = s2f.run(make_rules(), fetcher, now=NOW)
        self.assertEqual(items[0].image_url, "")
        self.assertTrue(any("did not match" in note for note in notes))

    def test_image_redirect_is_not_followed(self):
        routes = standard_routes()
        routes[f"{SHOP}/img/kettle.jpg"] = FakeResponse(
            302, b"", {"Location": "https://evil.example/x.jpg"}, f"{SHOP}/img/kettle.jpg")
        fetcher, session = make_fetcher(routes)
        items, _, _ = s2f.run(make_rules(), fetcher, now=NOW)
        self.assertEqual(items[0].image_url, "")
        self.assertNotIn("https://evil.example/x.jpg", session.requested)

    def test_unsafe_scheme_is_not_fetched(self):
        routes = standard_routes()
        routes[PAGE_URL] = html(read_fixture("good_page.html").replace(
            b"https://shop.example.com/img/kettle.jpg", b"file:///etc/passwd"))
        fetcher, session = make_fetcher(routes)
        items, _, _ = s2f.run(make_rules(), fetcher, now=NOW)
        self.assertEqual(items[0].image_url, "")
        self.assertFalse(any(url.startswith("file:") for url in session.requested))


class DelayTests(unittest.TestCase):
    def test_requests_to_same_host_wait_for_the_delay(self):
        sleeps = []
        clock_values = iter([0.0, 0.0, 0.5, 0.5, 0.5, 0.5, 0.5])
        session = FakeSession(standard_routes())
        fetcher = s2f.Fetcher("tester@example.com", session=session, min_delay=2.0,
                              sleep=sleeps.append, clock=lambda: next(clock_values))
        fetcher.fetch_page(PAGE_URL)
        self.assertTrue(sleeps)
        self.assertGreater(sleeps[0], 1.0)
        self.assertLessEqual(sleeps[0], 2.0)

    def test_delay_never_below_floor(self):
        rules = make_rules(min_delay_seconds=0)
        self.assertGreaterEqual(rules.min_delay_seconds, s2f.MIN_DELAY_FLOOR)


class ContactAndRulesTests(unittest.TestCase):
    def test_placeholder_contact_is_refused(self):
        with self.assertRaises(s2f.SiteToFeedError):
            s2f.Fetcher("REPLACE-WITH-YOUR-EMAIL")

    def test_missing_rules_keys_are_named(self):
        path = tempfile.mktemp(suffix=".json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"page_url": PAGE_URL, "contact": "tester@example.com"}, fh)
        try:
            with self.assertRaises(s2f.SiteToFeedError) as ctx:
                s2f.load_rules(path)
        finally:
            os.remove(path)
        self.assertIn("item_selector", str(ctx.exception))

    def test_bad_selector_is_reported(self):
        with self.assertRaises(s2f.SiteToFeedError) as ctx:
            make_rules(item_selector="li.offer[[")
        self.assertIn("item_selector", str(ctx.exception))

    def test_no_items_is_an_error(self):
        fetcher, _ = make_fetcher(standard_routes(b"<html><body><p>Nothing here</p></body></html>"))
        with self.assertRaises(s2f.SiteToFeedError) as ctx:
            s2f.run(make_rules(), fetcher, now=NOW)
        self.assertIn("No items", str(ctx.exception))


class CookieTests(unittest.TestCase):
    def test_real_session_stores_and_sends_no_cookies(self):
        seen_cookie_headers = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                seen_cookie_headers.append(self.headers.get("Cookie"))
                if self.path == "/robots.txt":
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Set-Cookie", "session=abc123; Path=/")
                self.end_headers()
                self.wfile.write(read_fixture("good_page.html"))

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_address[1]}/offers"
            fetcher = s2f.Fetcher("tester@example.com", sleep=lambda seconds: None)
            fetcher.fetch_page(url)
            fetcher.fetch_page(url)
            self.assertEqual(len(fetcher.session.cookies), 0)
            self.assertTrue(all(value is None for value in seen_cookie_headers))
        finally:
            server.shutdown()
            server.server_close()


class OutputValidityTests(unittest.TestCase):
    def setUp(self):
        fetcher, _ = make_fetcher(standard_routes())
        self.items, self.notes, self.data = s2f.run(make_rules(), fetcher, now=NOW)
        self.root = ET.fromstring(self.data)

    def test_parses_back_as_rss_2(self):
        self.assertEqual(self.root.tag, "rss")
        self.assertEqual(self.root.get("version"), "2.0")

    def test_channel_has_required_tags(self):
        channel = self.root.find("channel")
        for tag in ("title", "link", "description"):
            self.assertIsNotNone(channel.find(tag), tag)
            self.assertTrue(channel.find(tag).text)

    def test_each_item_has_required_tags(self):
        for item in self.root.findall("./channel/item"):
            for tag in ("title", "link", "description", "pubDate", "guid"):
                self.assertIsNotNone(item.find(tag), tag)
                self.assertTrue(item.find(tag).text, tag)
            self.assertTrue(item.find("pubDate").text.endswith("+0000"))

    def test_enclosure_and_media_have_image_type(self):
        items = self.root.findall("./channel/item")
        for item in items:
            enclosure = item.find("enclosure")
            media = item.find(MEDIA + "content")
            self.assertIn(enclosure.get("type"), ("image/jpeg", "image/png"))
            self.assertTrue(enclosure.get("length").isdigit())
            self.assertGreater(int(enclosure.get("length")), 0)
            self.assertEqual(enclosure.get("url"), media.get("url"))
            self.assertEqual(enclosure.get("type"), media.get("type"))

    def test_pubdate_and_guid_values(self):
        first = self.root.find("./channel/item").find("pubDate").text
        self.assertEqual(first, "Tue, 01 Dec 2026 09:00:00 +0000")
        guid = self.root.find("./channel/item/guid")
        self.assertEqual(guid.text, "https://shop.example.com/offers/kettle-2000")

    def test_write_atomic_creates_readable_file(self):
        with tempfile.TemporaryDirectory() as folder:
            out = os.path.join(folder, "feed.xml")
            s2f.write_atomic(out, self.data)
            with open(out, "rb") as fh:
                self.assertEqual(ET.fromstring(fh.read()).tag, "rss")

    def test_cli_refuses_missing_contact_without_network(self):
        path = tempfile.mktemp(suffix=".json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(rules_dict(contact="REPLACE-WITH-YOUR-EMAIL"), fh)
        try:
            with mock.patch.object(s2f.requests.Session, "get") as get, \
                    mock.patch.object(sys, "stderr", io.StringIO()):
                code = s2f.main([path, "-o", os.path.join(tempfile.gettempdir(), "x.xml")])
            get.assert_not_called()
        finally:
            os.remove(path)
        self.assertEqual(code, 2)


class BoxSelectionTests(unittest.TestCase):
    def box_rules(self, **overrides):
        values = dict(page_url=PAGE_URL, container_selector="section#latest-news",
                      item_selector="article.item", title_selector="a", link_selector="a",
                      date_selector="time", date_attr="datetime", description_selector="",
                      image_selector="")
        values.update(overrides)
        return make_rules(**values)

    def test_only_the_chosen_box_is_read(self):
        items, _ = s2f.parse_items(read_fixture("front_page_box.html"), self.box_rules(), PAGE_URL, NOW)
        self.assertEqual([item.title for item in items], [
            "Library opens late during exams",
            "New lab building wins design prize",
            "Winter graduation dates announced",
        ])
        self.assertEqual(items[0].link, f"{SHOP}/news/library-opens-late")

    def test_without_a_box_every_matching_item_is_read(self):
        rules = self.box_rules(container_selector="")
        items, _ = s2f.parse_items(read_fixture("front_page_box.html"), rules, PAGE_URL, NOW)
        self.assertEqual(len(items), 5)

    def test_box_selector_matching_two_boxes_is_refused(self):
        rules = self.box_rules(container_selector="section.news-box")
        with self.assertRaises(s2f.SiteToFeedError) as ctx:
            s2f.parse_items(read_fixture("front_page_box.html"), rules, PAGE_URL, NOW)
        self.assertIn("matched 2 boxes", str(ctx.exception))

    def test_box_selector_matching_nothing_is_refused(self):
        rules = self.box_rules(container_selector="section#missing")
        with self.assertRaises(s2f.SiteToFeedError) as ctx:
            s2f.parse_items(read_fixture("front_page_box.html"), rules, PAGE_URL, NOW)
        self.assertIn("matched 0 boxes", str(ctx.exception))

    def test_box_run_writes_only_the_box_items(self):
        fetcher, _ = make_fetcher(standard_routes(read_fixture("front_page_box.html")))
        items, _, data = s2f.run(self.box_rules(), fetcher, now=NOW)
        self.assertEqual(len(items), 3)
        self.assertEqual(len(ET.fromstring(data).findall("./channel/item")), 3)

    def test_bad_container_selector_is_reported(self):
        with self.assertRaises(s2f.SiteToFeedError) as ctx:
            make_rules(container_selector="section#[[")
        self.assertIn("container_selector", str(ctx.exception))


class LazyImageTests(unittest.TestCase):
    def lazy_rules(self):
        return make_rules(item_selector="li.offer", title_selector="h2 a", link_selector="h2 a",
                          date_selector="time", date_attr="datetime", description_selector="",
                          image_selector="img", image_attr="src")

    def test_data_src_is_used_when_src_is_a_placeholder(self):
        items, _ = s2f.parse_items(read_fixture("lazy_images_page.html"), self.lazy_rules(), PAGE_URL, NOW)
        self.assertEqual(items[0].image_url, f"{SHOP}/img/kettle.jpg")

    def test_data_srcset_first_address_is_used(self):
        items, _ = s2f.parse_items(read_fixture("lazy_images_page.html"), self.lazy_rules(), PAGE_URL, NOW)
        self.assertEqual(items[1].image_url, f"{SHOP}/img/lamp.png")

    def test_srcset_first_address_is_used(self):
        items, _ = s2f.parse_items(read_fixture("lazy_images_page.html"), self.lazy_rules(), PAGE_URL, NOW)
        self.assertEqual(items[2].image_url, f"{SHOP}/img/backpack.jpg")

    def test_placeholder_only_gives_no_image_and_the_item_stays(self):
        items, _ = s2f.parse_items(read_fixture("lazy_images_page.html"), self.lazy_rules(), PAGE_URL, NOW)
        self.assertEqual(len(items), 4)
        self.assertEqual(items[3].image_url, "")

    def test_lazy_images_are_downloaded_and_checked(self):
        fetcher, _ = make_fetcher(standard_routes(read_fixture("lazy_images_page.html")))
        items, notes, data = s2f.run(self.lazy_rules(), fetcher, now=NOW)
        self.assertEqual(items[0].image_type, "image/jpeg")
        self.assertEqual(items[1].image_type, "image/png")
        self.assertEqual(items[2].image_type, "image/jpeg")
        self.assertEqual(notes, [])


class ImageTypeTests(unittest.TestCase):
    def test_gif_and_webp_are_refused_and_the_item_stays(self):
        cases = ((b"GIF89a-not-kept", "image/gif"), (b"RIFF0000WEBPVP8 ", "image/webp"))
        for body, ctype in cases:
            routes = standard_routes()
            routes[f"{SHOP}/img/kettle.jpg"] = FakeResponse(200, body, {"Content-Type": ctype},
                                                            f"{SHOP}/img/kettle.jpg")
            fetcher, _ = make_fetcher(routes)
            items, notes, _ = s2f.run(make_rules(), fetcher, now=NOW)
            self.assertEqual(len(items), 3, ctype)
            self.assertEqual(items[0].image_url, "", ctype)


class RobotsReadFailureTests(unittest.TestCase):
    def test_unreachable_robots_file_is_not_reported_as_a_robots_rule(self):
        def unreachable(url):
            raise s2f.requests.ConnectionError("no route to host")

        routes = standard_routes()
        routes[f"{SHOP}/robots.txt"] = unreachable
        fetcher, session = make_fetcher(routes)
        with self.assertRaises(s2f.RobotsRefused) as ctx:
            s2f.run(make_rules(), fetcher, now=NOW)
        self.assertIn("Could not read the robots.txt", str(ctx.exception))
        self.assertNotIn(PAGE_URL, session.requested)


if __name__ == "__main__":
    unittest.main()
