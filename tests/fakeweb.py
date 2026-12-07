"""Offline stand-in for the network: serves saved fixtures by exact URL."""
import os

from requests.structures import CaseInsensitiveDict

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
SHOP = "https://shop.example.com"
PAGE_URL = f"{SHOP}/offers"


def read_fixture(*parts):
    with open(os.path.join(FIXTURES, *parts), "rb") as fh:
        return fh.read()


class FakeResponse:
    def __init__(self, status=200, body=b"", headers=None, url=""):
        self.status_code = status
        self._body = body
        self.headers = CaseInsensitiveDict(headers or {})
        self.url = url

    def iter_content(self, chunk_size=1):
        for start in range(0, len(self._body), chunk_size):
            yield self._body[start:start + chunk_size]

    def close(self):
        pass


class FakeSession:
    def __init__(self, routes):
        self.routes = routes
        self.requested = []

    def get(self, url, timeout=None, stream=False, allow_redirects=True):
        self.requested.append(url)
        route = self.routes.get(url)
        if route is None:
            return FakeResponse(404, b"Not found", {"Content-Type": "text/plain"}, url)
        if callable(route):
            return route(url)
        return route


def html(body, url=PAGE_URL):
    return FakeResponse(200, body, {"Content-Type": "text/html; charset=utf-8"}, url)


def image(name, url):
    ctype = "image/png" if name.endswith(".png") else "image/jpeg"
    return FakeResponse(200, read_fixture("images", name), {"Content-Type": ctype}, url)


def standard_routes(page_body=None):
    routes = {
        f"{SHOP}/robots.txt": FakeResponse(
            200, read_fixture("robots_allow_all.txt"), {"Content-Type": "text/plain"}, f"{SHOP}/robots.txt"),
        PAGE_URL: html(page_body if page_body is not None else read_fixture("good_page.html")),
        f"{SHOP}/img/kettle.jpg": image("kettle.jpg", f"{SHOP}/img/kettle.jpg"),
        f"{SHOP}/img/lamp.png": image("lamp.png", f"{SHOP}/img/lamp.png"),
        f"{SHOP}/img/backpack.jpg": image("backpack.jpg", f"{SHOP}/img/backpack.jpg"),
    }
    return routes


def rules_dict(**overrides):
    data = {
        "page_url": PAGE_URL,
        "contact": "tester@example.com",
        "feed_title": "Shop weekly offers",
        "feed_description": "Offers from the shop front page",
        "item_selector": "li.offer",
        "title_selector": "h2 a",
        "link_selector": "h2 a",
        "date_selector": "time",
        "date_attr": "datetime",
        "description_selector": "p.summary",
        "image_selector": "img",
        "image_attr": "src",
    }
    data.update(overrides)
    return data
