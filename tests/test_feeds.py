import io
import json
import tempfile
import time
import unittest
import urllib.error
from datetime import datetime
from pathlib import Path
from unittest import mock

from PIL import Image

from common import NOW, TZ, config
import feeds
import fetchers
from fetchers import SWRCache, http_get, parse_quote, parse_weather

ICS = """BEGIN:VCALENDAR\r\nVERSION:2.0\r\n{}\r\nEND:VCALENDAR\r\n"""


def event(body: str) -> str:
    return ICS.format("BEGIN:VEVENT\r\n" + body.strip().replace("\n", "\r\n") + "\r\nEND:VEVENT")


class Calendar(unittest.TestCase):
    def setUp(self):
        self.lo, self.hi = feeds.day_bounds(NOW, 14)

    def parse(self, text):
        return feeds.parse_ics(text, self.lo, self.hi, "Work")

    def test_time_zones(self):
        got = self.parse(event("UID:1\nSUMMARY:Call\\, urgent\nDTSTART:20261222T103000Z\nDTEND:20261222T110000Z"))
        self.assertEqual(got[0]["title"], "Call, urgent")
        self.assertEqual(datetime.fromisoformat(got[0]["start"]).astimezone(TZ).strftime("%H:%M"), "16:00")

    def test_weekly_rule_with_exception_and_override(self):
        text = ICS.format("""BEGIN:VEVENT
UID:a
SUMMARY:Standup
DTSTART;TZID=Asia/Kolkata:20261201T093000
DTEND;TZID=Asia/Kolkata:20261201T094500
RRULE:FREQ=WEEKLY;BYDAY=TU,TH
EXDATE;TZID=Asia/Kolkata:20261224T093000
END:VEVENT
BEGIN:VEVENT
UID:a
RECURRENCE-ID;TZID=Asia/Kolkata:20261229T093000
SUMMARY:Standup moved
DTSTART;TZID=Asia/Kolkata:20261229T110000
DTEND;TZID=Asia/Kolkata:20261229T111500
END:VEVENT""".replace("\n", "\r\n"))
        got = [(e["title"], e["start"][:16]) for e in self.parse(text)]
        self.assertIn(("Standup", "2026-12-22T09:30"), got)
        self.assertNotIn(("Standup", "2026-12-24T09:30"), got)
        self.assertIn(("Standup moved", "2026-12-29T11:00"), got)
        self.assertNotIn(("Standup", "2026-12-29T09:30"), got)

    def test_all_day_cancelled_and_garbage(self):
        self.assertTrue(self.parse(event("UID:1\nSUMMARY:Holiday\nDTSTART;VALUE=DATE:20261225\nDTEND;VALUE=DATE:20261226"))[0]["all_day"])
        self.assertEqual(self.parse(event("UID:1\nSUMMARY:No\nSTATUS:CANCELLED\nDTSTART:20261223T100000Z")), [])
        self.assertEqual(self.parse(event("UID:1\nSUMMARY:Broken\nDTSTART:garbage")), [])
        with self.assertRaises(ValueError):
            self.parse("<html>Sign in</html>")


class News(unittest.TestCase):
    def test_rss_and_atom(self):
        rss = b"<rss><channel><title>F</title><item><title>A &amp;amp; B</title><description>&lt;p&gt;Hi&lt;/p&gt;</description><pubDate>Tue, 22 Dec 2026 10:00:00 GMT</pubDate></item></channel></rss>"
        got = feeds.parse_feed(rss, "S")
        self.assertEqual((got[0]["title"], got[0]["summary"], got[0]["source"]), ("A & B", "Hi", "S"))
        atom = b"<feed xmlns='http://www.w3.org/2005/Atom'><entry><title>T</title><updated>2026-12-22T10:00:00Z</updated></entry></feed>"
        self.assertEqual(feeds.parse_feed(atom, "S")[0]["title"], "T")

    def test_entity_bomb_and_html_are_refused(self):
        for bad in (b'<!DOCTYPE x [<!ENTITY a "b">]><rss><channel><item><title>&a;</title></item></channel></rss>', b"<html><body>no</body></html>", b"nope"):
            with self.assertRaises(Exception):
                feeds.parse_feed(bad, "S")


class Upstreams(unittest.TestCase):
    def test_day_change_uses_yesterdays_close(self):
        raw = {"chart": {"result": [{"meta": {"regularMarketPrice": 99.0, "chartPreviousClose": 90.0, "previousClose": 100.0, "currency": "USD", "symbol": "X", "regularMarketTime": int(NOW.timestamp()),
                                              "exchangeTimezoneName": "America/New_York"}, "timestamp": [], "indicators": {"quote": [{"close": []}]}}]}}
        self.assertAlmostEqual(parse_quote(raw, "X")["change_pct"], -1.0, places=3)

    def test_weather_with_missing_series(self):
        got = parse_weather({"current": {"temperature_2m": 20.0, "weather_code": 0, "is_day": 1}, "hourly": {}, "daily": {}}, "C")
        self.assertEqual((got["temp"], got["hours"], got["days"]), (20.0, [], []))

    def test_only_web_addresses_are_fetched(self):
        with self.assertRaises(Exception):
            http_get("file:///etc/hosts")

    def test_cache_serves_stale_and_backs_off(self):
        cache, calls = SWRCache(), []

        def load():
            calls.append(1)
            if len(calls) > 1:
                raise OSError("down")
            return "value"

        e = cache.get("k", load, 100)
        cache.settle([e], 2)
        self.assertEqual(e.value, "value")
        cache.expire()
        cache.get("k", load, 100)
        time.sleep(0.2)
        for _ in range(5):
            self.assertEqual(cache.get("k", load, 100).value, "value")
        self.assertEqual(len(calls), 2)
        self.assertTrue(e.error)


class Unsplash(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patch = mock.patch.object(fetchers, "CACHE_DIR", Path(tmp.name))
        patch.start()
        self.addCleanup(patch.stop)
        self.hub = object.__new__(fetchers.DataHub)
        self.calls = []

    def fake(self, rows):
        buf = io.BytesIO()
        Image.effect_noise((200, 200), 60).save(buf, "JPEG")

        def get(url, headers=None, timeout=12):
            self.calls.append((url, headers))
            if isinstance(rows, int) and "api.unsplash" in url:
                raise urllib.error.HTTPError(url, rows, "", {}, None)
            return json.dumps(rows).encode() if "/topics/" in url or "/search/" in url else buf.getvalue()
        return mock.patch.object(fetchers, "http_get", get)

    def test_page_links_map_to_the_api(self):
        path = fetchers.unsplash_api_path
        self.assertEqual(path("https://unsplash.com/t/nature"), "/topics/nature/photos")
        self.assertEqual(path("https://unsplash.com/collections/123/snow"), "/collections/123/photos")
        self.assertEqual(path("https://unsplash.com/s/photos/winter-forest?x=1"), "/search/photos?query=winter+forest")
        self.assertEqual(path("https://unsplash.com/photos/a-red-door-AbCd-fGhIjK"), "/photos/AbCd-fGhIjK")
        self.assertEqual(path("https://www.unsplash.com/@some_one"), "/users/some_one/photos")
        self.assertEqual(path("https://unsplash.com/t/..%2Fme"), "/topics/..%2Fme/photos")
        self.assertEqual(path("https://unsplash.com/"), "")
        self.assertIsNone(path("https://images.unsplash.com/photo-1?w=900"))
        self.assertIsNone(path("https://unsplash.com.example.org/t/x"))

    def test_topic_photos_are_credited_reported_once_and_key_stays_with_the_api(self):
        def row(n, host="images", ix="1"):
            return {"urls": {"raw": f"https://{host}.unsplash.com/photo-{n}?ixid={ix}"}, "user": {"name": f"P{n}"},
                    "links": {"download_location": f"https://api.unsplash.com/photos/{n}/download"}}
        with self.fake([row(1), row(2), row(3, "plus")]):
            got = self.hub._load_urls(["https://unsplash.com/t/x"], "sekrit")
        self.assertEqual([p["caption"] for p in got], ["P1 · Unsplash", "P2 · Unsplash"])
        self.assertEqual(sum("/download" in u for u, _ in self.calls), 2)
        self.assertTrue(all(("sekrit" in str(h)) == u.startswith("https://api.unsplash.com/") for u, h in self.calls))
        self.calls.clear()
        with self.fake([row(1, ix="2"), row(2, ix="2")]):
            again = self.hub._load_urls(["https://unsplash.com/t/x"], "sekrit")
        self.assertEqual((len(self.calls), [p["path"] for p in again]), (1, [p["path"] for p in got]))

    def test_problems_are_explained_and_other_links_still_work(self):
        page, direct = "https://unsplash.com/t/x", "https://example.org/a.jpg"
        with self.fake([]):
            with self.assertRaisesRegex(ValueError, "free access key"):
                self.hub._load_urls([page], "")
            self.assertEqual(len(self.hub._load_urls([page, direct], "")), 1)
            with self.assertRaisesRegex(ValueError, "no free photos"):
                self.hub._load_urls([page], "k")
        for code, text in ((401, "did not accept"), (403, "hourly limit"), (404, "no such page")):
            with self.fake(code), self.assertRaisesRegex(ValueError, text):
                self.hub._load_urls([page], "k")



class NewsPictures(unittest.TestCase):
    PAGE = b"<html><head><meta content='https://pics.example/%s.jpg?a=1&amp;b=2' property=\"og:image\"></head>"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for name, value in (("CACHE_DIR", Path(tmp.name)), ("_NO_PICTURE", {}), ("http_public", self.get)):
            patch = mock.patch.object(fetchers, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.hub = object.__new__(fetchers.DataHub)
        self.hub.cache = SWRCache()
        self.calls = []

    def get(self, url, limit, timeout=12):
        self.calls.append(url)
        if "news.example" in url:
            return self.PAGE % (b"logo" if "plain" in url else url[-1].encode())
        if "gone" in url:
            raise OSError
        buf = io.BytesIO()
        Image.effect_noise((40, 40) if "icon" in url else (640, 360), 60).save(buf, "JPEG")
        return buf.getvalue()

    def test_picture_in_the_feed(self):
        def first(inner, ns='xmlns:media="http://search.yahoo.com/mrss/"'):
            return feeds.parse_feed(f"<rss {ns}><channel><title>T</title><item><title>A</title><link>https://news.example/a</link>{inner}</item></channel></rss>".encode())[0]
        big, tiny = '<media:content url="https://p.example/b.jpg" medium="image" width="900"/>', '<media:thumbnail url="https://p.example/s.jpg" width="100"/>'
        self.assertEqual((first(tiny + big)["image"], first(tiny + big)["small"]), ("https://p.example/b.jpg", False))
        self.assertEqual((first(tiny)["image"], first(tiny)["small"]), ("https://p.example/s.jpg", True))
        self.assertEqual(first('<enclosure url="https://p.example/e.jpg" type="image/jpeg"/>')["image"], "https://p.example/e.jpg")
        self.assertEqual(first('<enclosure url="https://p.example/e.mp3" type="audio/mpeg"/>')["image"], "")
        self.assertEqual(first('<media:content url="https://p.example/v.mp4" type="video/mp4"/>')["image"], "")
        self.assertEqual(first("<description>&lt;img src='https://t.example/x.gif' width='1'&gt;&lt;img src='https://p.example/d.jpg'&gt;</description>")["image"], "https://p.example/d.jpg")
        self.assertEqual(first('<media:content url="file:///etc/passwd" medium="image"/>')["image"], "")
        self.assertEqual(first("")["link"], "https://news.example/a")

    def test_google_news_names_the_paper(self):
        got = feeds.parse_feed(b"<rss><channel><title>G</title><item><title>Rain - The Paper</title><source url='https://x'>The Paper</source>"
                         b"<description>&lt;a href='x'&gt;Rain&lt;/a&gt; The Paper</description></item></channel></rss>")[0]
        self.assertEqual((got["title"], got["source"], got["summary"]), ("Rain", "The Paper", ""))

    def fill(self, items):
        self.hub._with_pictures(items)
        self.hub.cache.settle(list(self.hub.cache._entries.values()), 10)
        return [Path(i["picture"]).exists() if i.get("picture") else False for i in self.hub._with_pictures(items)]

    def test_feed_first_then_the_article_and_never_a_logo(self):
        story = lambda link, image="", small=False: {"title": link, "link": "https://" + link, "image": image, "small": small}
        items = [story("news.example/1"), story("news.example/2", "https://pics.example/own.jpg"), story("news.example/3", "https://pics.example/thumb.jpg", True),
                 story("news.example/plain4"), story("news.example/plain5"), story("news.google.com/rss/articles/x"), story("news.example/7", "https://pics.example/icon.jpg"),
                 story("news.example/8", "https://pics.example/gone.jpg")]
        self.assertEqual(self.fill(items), [True, True, True, False, False, False, False, False])
        self.assertIn("https://pics.example/1.jpg?a=1&b=2", self.calls)
        self.assertNotIn("https://news.example/2", self.calls, "the feed already had a good picture")
        self.assertNotIn("https://pics.example/thumb.jpg", self.calls, "the article has a larger one")
        self.assertFalse([u for u in self.calls if "google" in u or "logo" in u])
        self.assertNotIn("picture", items[0], "cached stories must stay as they were")
        before = len(self.calls)
        self.fill(items)
        self.assertEqual(len(self.calls), before, "nothing is fetched twice")

    def test_feeds_cannot_reach_the_home_network(self):
        for url in ("http://127.0.0.1:8080/api/state", "http://192.168.1.1/", "http://[::1]/", "file:///etc/hosts", "http://169.254.169.254/x"):
            self.assertFalse(fetchers._public(url), url)
        with self.assertRaises(ValueError):
            fetchers._PublicRedirects().redirect_request(None, None, 302, "", {}, "http://192.168.1.1/")


if __name__ == "__main__":
    unittest.main()
