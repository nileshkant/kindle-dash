import unittest
from datetime import timedelta
from unittest import mock

from PIL import Image, ImageChops

from common import NOW, TMP, config, day, picture, rich_config, sample_data
import photo
import qr
import renderer
from storage import VALID_CLOCK_STYLES

EMPTY = dict(weather=None, stocks=[], news=[], agenda=[], agenda_ready=False, history=[])
URL = "http://192.168.1.10:8080"


def draw(screen, cfg=None, data=None, now=NOW, **kw):
    return renderer.render(screen, cfg or rich_config(), sample_data() if data is None else data, now, server_url=URL, **kw)


class Rendering(unittest.TestCase):
    def check(self, img, meta, orientation):
        self.assertEqual(img.size, (1072, 1448) if orientation == "portrait" else (1448, 1072))
        for t in meta["touch"]:
            self.assertTrue(0 <= t["x1"] < t["x2"] <= img.width and 0 <= t["y1"] < t["y2"] <= img.height, t)
            self.assertNotRegex(t["action"], r"[,;\s]")

    def test_every_screen_full_and_empty(self):
        shot = {"path": str(picture(TMP / "r.jpg")), "caption": "A place"}
        for screen in renderer.SCREENS:
            for orientation in ("portrait", "landscape"):
                for cfg, data, pic in ((rich_config(), sample_data(), shot), (config(stocks=[]), EMPTY, None)):
                    with self.subTest(screen=screen, orientation=orientation, empty=pic is None):
                        img, meta = draw(screen, cfg, data, orientation=orientation, photo=pic, device={"battery": 9, "charging": True})
                        self.check(img, meta, orientation)
                        levels = {v for _, v in img.convert("L").getcolors(256)}
                        self.assertGreater(len(levels), 1)
                        self.assertTrue(all(v % 17 == 0 for v in levels), "the panel has 16 greys")

    def test_every_hour_and_clock_style(self):
        for style in VALID_CLOCK_STYLES:
            for hour, minute, fmt in ((0, 0, "12h"), (0, 58, "24h"), (11, 45, "12h"), (12, 1, "12h"), (20, 28, "24h"), (22, 22, "12h")):
                draw("clock", config(clock_style=style, time_format=fmt), EMPTY, NOW.replace(hour=hour, minute=minute))

    def test_dashboard_clock_never_touches_the_date(self):
        real = renderer.Canvas.text
        for orientation in ("portrait", "landscape"):
            for when in (NOW.replace(hour=10, minute=8), NOW.replace(day=23, hour=22, minute=20), NOW.replace(month=9, day=30, hour=10, minute=48), NOW):
                for fmt in ("12h", "24h"):
                    left, right = [], []

                    def text(c, x, y, s, *a, **kw):
                        w = real(c, x, y, s, *a, **kw)
                        if 130 < y < 330:
                            (right if kw.get("align") == "r" else left).append((x - w, y) if kw.get("align") == "r" else (x + w, y))
                        return w

                    with self.subTest(orientation=orientation, when=when, fmt=fmt), mock.patch.object(renderer.Canvas, "text", text):
                        draw("dashboard", rich_config(time_format=fmt), now=when, orientation=orientation)
                        digits = left[0][0]
                        if orientation == "portrait":
                            self.assertGreater(min(x for x, _ in right), digits + 15)
                            self.assertGreater(min((x for x, y in right if y == left[0][1]), default=9999), left[1][0] + 15 if fmt == "12h" else 0)
                        else:
                            self.assertLess(left[1][0] if fmt == "12h" else digits, 54 + 640 + 24)

    def test_news_pictures(self):
        data = sample_data()
        for i, it in enumerate(data["news"]):
            it["title"] = "केंद्रीय मंत्री ने विद्यार्थियों को पुरस्कार दिए और नई किताबें भी बाँटीं" if i % 2 else it["title"]
            if i % 3 != 1:
                it["picture"] = str(picture(TMP / f"news{i}.jpg", (800, 450)))
        data["news"][2]["picture"] = str(TMP / "missing.jpg")
        for orientation, box in (("portrait", (60, 250, 1012, 620)), ("landscape", (60, 250, 700, 580))):
            for page in (0, 1):
                light, meta = draw("news", data=data, orientation=orientation, page=page)
                self.check(light, meta, orientation)
            light, dark = (draw("news", data=data, orientation=orientation, dark=d)[0] for d in (False, True))
            self.assertIsNone(ImageChops.difference(light.crop(box), dark.crop(box)).getbbox(), "photographs are not negatives in dark mode")
            draw("dashboard", rich_config(dashboard_widgets=["news"]), data, orientation=orientation)

    def test_one_big_story_fits(self):
        real, cfg, base = renderer.Canvas.text, rich_config(news_layout="single"), sample_data()["news"][0]
        titles = ("Rain", "A headline of ordinary length about a town and its new library", "केंद्रीय मंत्री ने विद्यार्थियों को पुरस्कार दिए और नई किताबें भी बाँटीं",
                  "Internationalisierungsbestrebungen are " + "long " * 50, "")
        for orientation, w, h in (("portrait", 1072, 1448), ("landscape", 1448, 1072)):
            for title in titles:
                for pic in (None, str(picture(TMP / "big.jpg", (800, 450)))):
                    sizes = []

                    def text(c, x, y, s, style="regular", size=36, **kw):
                        if style in ("serif", "serif_bold"):
                            sizes.append(size)
                            self.assertLessEqual(x + renderer.text_width(s, style, size), w - 50)
                            self.assertLess(y, h - 80)
                        return real(c, x, y, s, style, size, **kw)

                    with self.subTest(orientation=orientation, title=title[:12], pic=bool(pic)), mock.patch.object(renderer.Canvas, "text", text):
                        self.check(*draw("news", cfg, {**sample_data(), "news": [{**base, "title": title, "summary": "More words. " * 30, "picture": pic}]}, orientation=orientation), orientation)
                        if title in titles[:3]:
                            self.assertGreaterEqual(sizes[0], 92)

    def test_news_lines_do_not_overlap(self):
        real, data = renderer.Canvas.text, sample_data()
        for title in ("केंद्रीय मंत्री ने विद्यार्थियों को पुरस्कार दिए और नई किताबें भी बाँटीं", "A headline that is long enough to need two whole lines on the page"):
            for pictures in (False, True):
                for orientation in ("portrait", "landscape"):
                    news = [{**it, "title": title, **({"picture": str(picture(TMP / "n.jpg", (800, 450)))} if pictures else {})} for it in data["news"]]
                    rows = []

                    def text(c, x, y, s, style="regular", size=36, **kw):
                        if y > 330:
                            rows.append((x, y, size))
                        return real(c, x, y, s, style, size, **kw)

                    with self.subTest(title=title[:9], pictures=pictures, orientation=orientation), mock.patch.object(renderer.Canvas, "text", text):
                        draw("news", data={**data, "news": news}, orientation=orientation)
                        for x in {r[0] for r in rows}:
                            column = sorted(r[1:] for r in rows if r[0] == x)
                            for (y1, _), (y2, size) in zip(column, column[1:]):
                                self.assertGreaterEqual(y2 - y1, size * 0.9)

    def test_time_in_words(self):
        for hm, want in {(16, 8): ["It’s", "ten past", "four"], (23, 58): ["It’s", "midnight"], (12, 1): ["It’s", "noon"], (11, 45): ["It’s", "quarter to", "twelve"], (3, 0): ["It’s", "three", "o’clock"]}.items():
            self.assertEqual(renderer.time_in_words(NOW.replace(hour=hm[0], minute=hm[1])), want)

    def test_margins_stay_clear(self):
        for screen in ("dashboard", "weather", "agenda", "todos", "habits", "stocks", "news", "daily", "world"):
            for orientation in ("portrait", "landscape"):
                img, _ = draw(screen, orientation=orientation, device={"battery": 100, "charging": True})
                ink = ImageChops.invert(img.convert("L")).getbbox()
                with self.subTest(screen=screen, orientation=orientation):
                    self.assertGreaterEqual(ink[0], 40)
                    self.assertLessEqual(ink[2], img.width - 40)
                    self.assertLessEqual(ink[3], img.height - 20)

    def test_dark_is_the_exact_inverse(self):
        light, dark = draw("dashboard")[0].convert("L"), draw("dashboard", dark=True)[0].convert("L")
        self.assertIsNone(ImageChops.difference(ImageChops.invert(light), dark).getbbox())

    def test_tasks_page_and_stay_reachable(self):
        cfg = rich_config(todos=[dict(id=f"t{i}", text=f"Task {i}", done=False, priority="normal", due="") for i in range(40)])
        seen, pages = set(), draw("todos", cfg)[1]["pages"]
        for page in range(pages):
            seen |= {t["action"] for t in draw("todos", cfg, page=page)[1]["touch"]}
        self.assertEqual(len(seen), 40)
        self.assertEqual(draw("todos", cfg, page=-1)[1]["page"], pages - 1)

    def test_urgent_tasks_first(self):
        order = [t["id"] for t in renderer.sort_todos(rich_config()["todos"], NOW.date())]
        self.assertEqual(order, ["t0", "t1", "t2", "t3"])

    def test_todo_rows_beat_the_section_they_sit_in(self):
        touch = draw("dashboard")[1]["touch"]
        for t in (t for t in touch if t["action"].startswith("todo:")):
            cx, cy = (t["x1"] + t["x2"]) / 2, (t["y1"] + t["y2"]) / 2
            hit = [z["action"] for z in touch if z["x1"] <= cx <= z["x2"] and z["y1"] <= cy <= z["y2"]]
            self.assertEqual(hit[-1], t["action"])

    def test_hostile_text(self):
        for text in ("\x00\x1b[31m\u202e", "W" * 200, "👨‍👩‍👧‍👦 🇮🇳 ❤️", "ಕನ್ನಡ हिन्दी 日本語 العربية", " "):
            cfg = rich_config(note_text=text, note_title=text, display_title=text[:40], todos=[dict(id="x", text=text or "x", done=False, priority="high", due=day(-9))])
            for screen in ("dashboard", "todos", "note", "focus"):
                draw(screen, cfg)

    def test_next_change(self):
        self.assertEqual(draw("clock")[1]["next_change"], 40)
        timer = dict(phase="work", running=True, remaining=125, total=1500, round=1, ends_at=0)
        self.assertEqual(draw("focus", focus=timer)[1]["next_change"], 6)

    def test_old_weather_never_shows_the_past(self):
        later = NOW + timedelta(hours=5)
        first = renderer.upcoming_hours(sample_data()["weather"], later)[0]
        self.assertTrue(first["at"].startswith(f"{later:%Y-%m-%dT%H}"))


class Photos(unittest.TestCase):
    def test_all_shapes_and_treatments(self):
        for i, size in enumerate(((900, 1200), (1600, 900), (50, 40), (3000, 400))):
            path = picture(TMP / f"shape{i}.png", size)
            for fit in ("fill", "fit"):
                for tone in ("auto", "crisp", "contrast", "soft") if i == 0 else ("auto",):
                    self.assertEqual(photo.CACHE.get(path, 1072, 1448, tone, fit, True).size, (1072, 1448))

    def test_broken_file_falls_back(self):
        bad = TMP / "bad.jpg"
        bad.write_bytes(b"not a picture")
        img, _ = draw("photo", photo={"path": str(bad), "caption": ""})
        self.assertEqual(img.size, (1072, 1448))

    def test_transparent_png(self):
        path = TMP / "alpha.png"
        Image.new("RGBA", (600, 600), (0, 0, 0, 0)).save(path)
        self.assertIsNotNone(photo.CACHE.get(path, 1072, 1448))


class QR(unittest.TestCase):
    def test_shape(self):
        for text in (URL, URL + "/#sources", "x" * 200):
            grid = qr.matrix(text)
            self.assertEqual((len(grid) - 17) % 4, 0)
            self.assertTrue(all(grid[0][:7]) and all(grid[6][:7]) and not grid[1][1])
        with self.assertRaises(ValueError):
            qr.matrix("x" * 5000)


if __name__ == "__main__":
    unittest.main()
