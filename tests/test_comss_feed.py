"""Offline tests for the COMSS free-offer feed: real saved page, real robots.txt, no network."""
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
from fakeweb import FakeResponse, FakeSession, read_fixture  # noqa: E402

PAGE_URL = "https://www.comss.ru/list.php?c=club"
CDN = "https://cdn.comss.ru"
RULES = os.path.join(ROOT, "rules", "comss-club.json")
NOW = dt.datetime(2026, 12, 7, 12, 0, tzinfo=dt.timezone.utc)
MINITOOL = "MiniTool Video Converter для Windows – бесплатная лицензия"
MINITOOL_IMAGE = "https://cdn.comss.ru/logo/MiniTool-Video-Converter.png?class=thumbnails"
PAGE_TYPE = "text/html;charset=windows-1251"
MEDIA = "{http://search.yahoo.com/mrss/}"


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


class ComssSession(FakeSession):
    """Serves the saved list page and robots files; thumbnails are small fake PNG or JPEG bytes."""

    def get(self, url, timeout=None, stream=False, allow_redirects=True):
        if url.startswith(CDN + "/") and url != CDN + "/robots.txt":
            self.requested.append(url)
            if url.split("?")[0].lower().endswith(".png"):
                return FakeResponse(200, b"\x89PNG\r\n\x1a\n" + b"0" * 64, {"Content-Type": "image/png"}, url)
            return FakeResponse(200, b"\xff\xd8\xff" + b"0" * 64, {"Content-Type": "image/jpeg"}, url)
        return super().get(url, timeout=timeout, stream=stream, allow_redirects=allow_redirects)


def comss_session(page=None, comss_robots=None):
    routes = {
        "https://www.comss.ru/robots.txt": FakeResponse(
            200, comss_robots if comss_robots is not None else read_fixture("comss_robots.txt"),
            {"Content-Type": "text/plain"}, "https://www.comss.ru/robots.txt"),
        f"{CDN}/robots.txt": FakeResponse(
            200, read_fixture("comss_cdn_robots.txt"), {"Content-Type": "text/plain"}, f"{CDN}/robots.txt"),
        PAGE_URL: FakeResponse(
            200, page if page is not None else read_fixture("comss_list_club_cp1251.html"),
            {"Content-Type": PAGE_TYPE}, PAGE_URL),
    }
    return ComssSession(routes)


def fetcher_for(session, rules):
    return s2f.Fetcher(rules.contact, session=session, sleep=lambda seconds: None)


def page_items(rules):
    items, _ = s2f.parse_items(read_fixture("comss_list_club_cp1251.html"), rules, PAGE_URL, NOW, PAGE_TYPE)
    return items


class RulesAndRobotsTests(unittest.TestCase):
    def test_rules_file_loads_with_the_list_page(self):
        rules = s2f.load_rules(RULES)
        self.assertEqual(rules.page_url, PAGE_URL)
        self.assertEqual(rules.max_items, 15)
        self.assertEqual(rules.image_hosts, ["cdn.comss.ru"])
        self.assertEqual(rules.keep_items, 500)
        self.assertNotIn("REPLACE", rules.contact.upper())

    def test_saved_robots_allow_the_list_page_and_the_offer_page(self):
        parser = urllib.robotparser.RobotFileParser()
        parser.parse(read_fixture("comss_robots.txt").decode("utf-8").splitlines())
        self.assertTrue(parser.can_fetch("SiteToFeed", PAGE_URL))
        self.assertTrue(parser.can_fetch("SiteToFeed", "https://www.comss.ru/page.php?id=16682"))
        self.assertFalse(parser.can_fetch("SiteToFeed", "https://www.comss.ru/cgi-bin/x"))

    def test_saved_cdn_robots_allow_the_thumbnails(self):
        parser = urllib.robotparser.RobotFileParser()
        parser.parse(read_fixture("comss_cdn_robots.txt").decode("utf-8").splitlines())
        self.assertTrue(parser.can_fetch("SiteToFeed", MINITOOL_IMAGE))

    def test_list_page_disallowed_by_robots_is_refused(self):
        rules = s2f.load_rules(RULES)
        session = comss_session(comss_robots=b"User-agent: *\nDisallow: /list.php\n")
        with self.assertRaises(s2f.RobotsRefused):
            s2f.run(rules, fetcher_for(session, rules), now=NOW)
        self.assertNotIn(PAGE_URL, session.requested)


class CharsetAndParseTests(unittest.TestCase):
    def setUp(self):
        self.body = read_fixture("comss_list_club_cp1251.html")
        self.rules = s2f.load_rules(RULES)

    def test_declared_windows_1251_is_decoded_without_garbling(self):
        text = s2f.decode_page(self.body, PAGE_TYPE)
        self.assertIn(MINITOOL, text)
        self.assertNotIn("�", text)
        self.assertNotIn("Ð", text)

    def test_page_tag_charset_is_used_when_header_says_nothing(self):
        self.assertEqual(s2f.decode_page(self.body, ""), s2f.decode_page(self.body, PAGE_TYPE))

    def test_first_fifteen_items_start_with_minitool(self):
        items = page_items(self.rules)
        self.assertEqual(len(items), 15)
        first = items[0]
        self.assertEqual(first.title, MINITOOL)
        self.assertEqual(first.link, "https://www.comss.ru/page.php?id=16682")
        self.assertEqual(first.guid, "comss-16682")
        self.assertEqual(first.pub_date.date(), dt.date(2026, 12, 7))
        self.assertEqual(first.image_url, MINITOOL_IMAGE)
        self.assertTrue(first.description.startswith("Получите бесплатную лицензию MiniTool"))

    def test_guids_are_unique_ids_and_dates_do_not_go_up_down_the_page(self):
        items = page_items(self.rules)
        guids = [item.guid for item in items]
        self.assertEqual(len(set(guids)), 15)
        self.assertTrue(all(g.startswith("comss-") and g[6:].isdigit() for g in guids))
        dates = [item.pub_date for item in items]
        self.assertTrue(all(dates[i] >= dates[i + 1] for i in range(len(dates) - 1)))

    def test_guid_pattern_that_matches_nothing_leaves_items_out(self):
        rules = rules_with(guid_regex="zzz=(\\d+)")
        items, notes = s2f.parse_items(self.body, rules, PAGE_URL, NOW, PAGE_TYPE)
        self.assertEqual(items, [])
        self.assertTrue(notes)

    def test_guid_pattern_without_a_group_is_refused(self):
        with self.assertRaises(s2f.SiteToFeedError):
            rules_with(guid_regex="id=\\d+")


class FeedRunTests(unittest.TestCase):
    def setUp(self):
        self.rules = s2f.load_rules(RULES)

    def test_first_run_writes_fifteen_entries_with_minitool_on_top(self):
        session = comss_session()
        items, notes, data = s2f.run(self.rules, fetcher_for(session, self.rules), now=NOW)
        self.assertEqual(len(items), 15)
        self.assertEqual(notes, [])
        root = ET.fromstring(data)
        self.assertEqual(root.get("version"), "2.0")
        entries = root.findall("./channel/item")
        self.assertEqual(len(entries), 15)
        self.assertEqual(entries[0].find("title").text, MINITOOL)
        guid = entries[0].find("guid")
        self.assertEqual(guid.text, "comss-16682")
        self.assertEqual(guid.get("isPermaLink"), "false")
        self.assertEqual(entries[0].find("pubDate").text, "Mon, 07 Dec 2026 00:00:00 +0000")
        self.assertEqual(entries[0].find("enclosure").get("type"), "image/png")
        self.assertEqual(entries[0].find(MEDIA + "content").get("url"), MINITOOL_IMAGE)
        self.assertEqual(len([u for u in session.requested if u.startswith(CDN + "/logo")]), 15)

    def test_history_keeps_gone_entries_and_adds_only_new_ones_on_top(self):
        items, _, _ = s2f.run(self.rules, fetcher_for(comss_session(), self.rules), now=NOW)
        gone = s2f.Item(title="Old free offer", link="https://www.comss.ru/page.php?id=1",
                        description="Left the list", pub_date=dt.datetime(2026, 11, 20, tzinfo=dt.timezone.utc),
                        guid="comss-1")
        # The earlier feed had everything except MiniTool, plus one entry that left the list.
        earlier = items[1:] + [gone]
        fd, path = tempfile.mkstemp(suffix=".xml")
        os.close(fd)
        try:
            s2f.write_atomic(path, s2f.build_feed(self.rules, earlier, NOW))
            history = s2f.read_history(path)
            self.assertEqual(len(history), 15)
            session = comss_session()
            merged, notes, data = s2f.run(self.rules, fetcher_for(session, self.rules), now=NOW, history=history)
            self.assertEqual(len(merged), 16)
            self.assertEqual(merged[0].guid, "comss-16682")
            guids = [item.guid for item in merged]
            self.assertEqual(len(set(guids)), len(guids))
            self.assertIn("comss-1", guids)
            entries = ET.fromstring(data).findall("./channel/item")
            self.assertEqual(entries[0].find("title").text, MINITOOL)
            self.assertEqual(entries[-1].find("title").text, "Old free offer")
            # Only the new item's thumbnail was checked; known items were not downloaded again.
            self.assertEqual([u for u in session.requested if u.startswith(CDN + "/logo")], [MINITOOL_IMAGE])
        finally:
            os.remove(path)

    def test_second_run_with_the_same_page_adds_nothing(self):
        session = comss_session()
        first, _, data = s2f.run(self.rules, fetcher_for(session, self.rules), now=NOW)
        fd, path = tempfile.mkstemp(suffix=".xml")
        os.close(fd)
        try:
            s2f.write_atomic(path, data)
            session2 = comss_session()
            again, _, _ = s2f.run(self.rules, fetcher_for(session2, self.rules), now=NOW,
                                  history=s2f.read_history(path))
            self.assertEqual([i.guid for i in again], [i.guid for i in first])
            self.assertEqual([u for u in session2.requested if u.startswith(CDN + "/logo")], [])
        finally:
            os.remove(path)

    def test_history_is_capped_at_keep_items(self):
        rules = rules_with(keep_items=10)
        items, _, _ = s2f.run(rules, fetcher_for(comss_session(), rules), now=NOW)
        self.assertEqual(len(items), 10)

    def test_missing_history_file_gives_no_items(self):
        self.assertEqual(s2f.read_history(os.path.join(tempfile.gettempdir(), "no-such-feed.xml")), [])

    def test_unreadable_history_is_refused_and_not_overwritten(self):
        fd, path = tempfile.mkstemp(suffix=".xml")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("<html><body>not a feed</body></html>")
        try:
            with self.assertRaises(s2f.SiteToFeedError):
                s2f.read_history(path)
            with open(path, encoding="utf-8") as fh:
                self.assertIn("not a feed", fh.read())
        finally:
            os.remove(path)

    def test_broken_xml_history_is_refused(self):
        fd, path = tempfile.mkstemp(suffix=".xml")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("<rss version='2.0'><channel><item>")
        try:
            with self.assertRaises(s2f.SiteToFeedError):
                s2f.read_history(path)
        finally:
            os.remove(path)


if __name__ == "__main__":
    unittest.main()
