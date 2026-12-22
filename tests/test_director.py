import unittest
from datetime import timedelta

from PIL import Image

from common import NOW, TMP, FakeHub, picture, rich_config
from director import Director, dirty_rects
from storage import ConfigStore

LIST = ["dashboard", "clock", "weather"]


class Directing(unittest.TestCase):
    def setUp(self):
        self.now = NOW
        self.state = TMP / f"{self.id()}.state"
        self.store = ConfigStore(TMP / f"{self.id()}.json")
        self.store.update(rich_config(playlist=LIST, mode="auto", refresh_seconds=60))
        self.photos = [picture(TMP / f"p{i}.jpg", shade=60 + 50 * i) for i in range(3)]
        self.d = Director(self.store, FakeHub(self.photos), self.state)

    def go(self, nav="tick", after=0, dev="k1", **kw):
        self.now += timedelta(seconds=after)
        return self.d.frame(dev, nav, now=self.now, **kw)

    def screen(self, *a, **kw):
        return self.go(*a, **kw).meta["screen"]

    def test_rotation_by_dwell(self):
        self.store.update({"durations": {"clock": 300}})
        self.assertEqual([self.screen(), self.screen(after=20), self.screen(after=45)], ["dashboard", "dashboard", "clock"])
        self.assertEqual([self.screen(after=120), self.screen(after=200)], ["clock", "weather"])

    def test_devices_rotate_independently(self):
        self.go()
        self.go(after=61)
        self.assertEqual(self.screen(dev="k2"), "dashboard")
        self.assertEqual(self.d.devices["k1"].screen, "clock")

    def test_next_moves_even_when_pinned_then_returns(self):
        self.store.update({"mode": "photo"})
        self.assertEqual(self.screen(), "photo")
        self.assertEqual([self.screen("next"), self.screen("next"), self.screen("prev")], ["dashboard", "clock", "dashboard"])
        self.assertEqual(self.screen(after=60), "dashboard")
        self.assertEqual(self.screen("stay", after=5), "dashboard")
        self.assertEqual(self.screen(after=130), "photo")

    def test_big_stories_turn_by_themselves(self):
        page = lambda *a, **kw: self.go(*a, **kw).meta["page"]
        self.store.update({"mode": "news", "news_layout": "single"})
        first = self.go()
        self.assertEqual((first.meta["page"], first.meta["pages"]), (0, 20))
        self.assertLess(first.wait, 62)
        self.assertEqual([page(after=20), page(after=45), page(after=61)], [0, 1, 2])
        self.assertEqual([page("down"), page(after=60), page(after=65)], [3, 3, 4], "a swipe holds the story for two minutes")
        self.assertEqual(page("goto:news"), 0)
        self.store.update({"news_layout": "page"})
        self.assertEqual([page("goto:news"), page(after=200), page(after=61)], [0, 0, 0])

    def test_each_visit_brings_the_next_story(self):
        self.store.update({"playlist": ["news", "clock"], "news_layout": "single"})
        seen = [(r.meta["screen"], r.meta["page"]) for r in [self.go()] + [self.go(after=61) for _ in range(4)]]
        self.assertEqual([p for s, p in seen if s == "news"], [0, 1, 2])

    def test_previous_wraps(self):
        self.go()
        self.assertEqual(self.screen("prev"), "weather")

    def test_pin_from_the_menu_and_back_to_auto(self):
        self.store.update({"mode": "photo"})
        self.assertEqual(self.screen("pin:clock"), "clock")
        self.assertEqual(self.screen(after=5000), "clock")
        self.assertIn(self.screen("auto"), LIST)
        self.assertNotEqual(self.screen(after=61), "photo")
        self.d.follow_web()
        self.assertEqual(self.screen("stay"), "photo")

    def test_an_empty_screen_never_stays(self):
        self.store.update({"mode": "photo", "note_text": ""})
        self.assertEqual(self.screen("pin:note"), "note")
        self.assertEqual(self.screen(after=130), "photo")
        self.d.devices["k1"].pin = "note"  # saved by an older version
        self.assertEqual(self.screen(after=61), "photo")
        self.assertIsNone(self.d.devices["k1"].pin)

    def test_who_wins(self):
        pin = lambda: self.d.devices["k1"].pin
        self.store.update({"mode": "photo", "who_wins": "web"})
        self.assertEqual([self.screen("pin:clock"), self.screen(after=130)], ["clock", "photo"])
        self.assertEqual([self.screen("auto"), pin()], ["photo", None])
        self.store.update({"who_wins": "kindle"})
        self.go("pin:clock")
        self.d.push("weather")
        self.assertEqual((pin(), self.d.devices["k1"].screen), ("clock", "weather"))
        self.d.devices["k1"].hold_until = 0.0  # "Show now" goes by the real clock
        self.store.update({"who_wins": "web"})
        self.assertEqual([self.screen(after=900), pin()], ["photo", None])

    def test_show_now_replaces_a_pin(self):
        self.store.update({"mode": "photo"})
        self.go("pin:clock")
        self.d.push("weather")
        self.assertIsNone(self.d.devices["k1"].pin)

    def test_each_visit_and_dwell_brings_a_new_photo(self):
        self.store.update({"mode": "photo", "photo_overlay": False})
        tags = [self.go(after=0 if i == 0 else 61).etag for i in range(4)]
        self.assertEqual(len(set(tags[:3])), 3)
        self.assertEqual(tags[0], tags[3])
        self.assertEqual(self.go("up").etag, tags[2])

    def test_pages_and_reset(self):
        self.go("goto:agenda")
        first = self.go("stay").etag
        self.assertNotEqual(self.go("down").etag, first)
        self.go("goto:clock")
        self.assertEqual(self.go("goto:agenda").meta["page"], 0)

    def light(self, clock, day=22, nav="tick"):
        h, m = map(int, clock.split(":"))
        self.now = NOW.replace(day=day, hour=h, minute=m, second=0, microsecond=0)
        return self.go(nav).light

    def test_light_schedule_starts_and_ends_on_time(self):
        self.store.update({"light_schedule": [{"start": "18:00", "end": "23:00", "level": 52}]})
        self.assertEqual(self.light("17:59"), "back=back")
        self.assertLess(self.go("stay").wait, 61)
        evening = self.light("18:00")
        self.assertEqual((evening, self.light("22:59")), ("on-202612221800-52=52", evening))
        self.assertLess(self.go("stay").wait, 61)
        self.assertEqual(self.light("23:00"), "back=back")
        self.assertEqual(self.light("18:00", day=23), "on-202612231800-52=52")
        self.store.update({"light_schedule": [{"on": False, "start": "18:00", "end": "23:00", "level": 52}]})
        self.assertEqual(self.light("20:00"), "back=back")

    def test_light_schedule_across_midnight_and_overlapping(self):
        self.store.update({"light_schedule": [{"start": "20:00", "end": "01:00", "level": 40}, {"start": "22:00", "end": "23:00", "level": 8}]})
        got = [self.light(t, d) for t, d in (("21:00", 22), ("22:30", 22), ("23:30", 22), ("00:30", 23), ("01:00", 23))]
        self.assertEqual([g.split("=")[1] for g in got], ["40", "8", "40", "40", "back"])
        self.assertEqual(got[0], got[3])

    def test_light_slider_lasts_until_the_schedule_next_speaks(self):
        self.store.update({"light_schedule": [{"start": "18:00", "end": "23:00", "level": 52}]})
        self.go()
        self.d.set_light("k1", 20)
        self.d.devices["k1"].light_at = NOW.replace(hour=19, minute=0).timestamp()
        self.assertTrue(self.light("20:00").endswith("=20"))
        self.assertEqual(self.light("23:00"), "back=back")
        self.d.devices["k1"].light_at = NOW.replace(hour=19, minute=0).timestamp()
        self.d.follow_light_schedule()
        self.assertTrue(self.light("20:00").endswith("=52"))
        self.assertFalse(self.d.set_light("nobody", 5))

    def test_empty_screens_are_skipped(self):
        self.store.update({"playlist": ["note", "clock"], "note_text": ""})
        self.assertEqual({self.screen(after=61) for _ in range(4)}, {"clock"})
        self.store.update({"playlist": ["note"]})
        self.assertEqual(self.screen("next"), "note")

    def test_parts_of_the_day(self):
        self.store.update({"mode": "smart", "dayparts": [{"name": "D", "start": "06:00", "screens": ["weather"]}, {"name": "N", "start": "20:00", "screens": ["clock"]}]})
        self.assertEqual(self.screen(), "weather")
        self.now = NOW.replace(hour=21)
        self.assertEqual(self.screen(), "clock")
        self.now = NOW.replace(hour=3)
        self.assertEqual(self.screen(), "clock")

    def test_quiet_hours(self):
        self.store.update({"quiet_enabled": True, "quiet_start": "23:00", "quiet_end": "06:00"})
        self.go()
        self.now = NOW.replace(hour=23, minute=30)
        r = self.go()
        self.assertEqual((r.meta["screen"], r.light_off), ("sleep", True))
        self.assertGreater(r.wait, 600)
        self.assertEqual(self.screen("next"), "dashboard")  # the first tap only wakes it
        self.assertEqual(self.screen("next"), "clock")
        self.assertEqual(self.screen(after=400), "sleep")
        self.now = NOW.replace(day=23, hour=6, minute=1)
        self.assertEqual(self.screen(), "clock")

    def test_push(self):
        self.go()
        v = self.d.version
        self.assertEqual(self.d.push("note"), 1)
        self.assertNotEqual(v, self.d.version)
        self.assertEqual(self.d.devices["k1"].screen, "note")

    def test_focus_timer(self):
        cfg, ts = self.store.get(), self.now.timestamp()
        self.go()
        self.assertTrue(self.d.focus_action("toggle", cfg, ts))
        self.assertEqual(self.screen(after=1), "focus")
        self.assertEqual(self.d.focus_view(cfg, ts + 60)["remaining"], 24 * 60)
        self.d.focus_action("toggle", cfg, ts + 60)
        self.assertEqual(self.d.focus_view(cfg, ts + 600)["remaining"], 24 * 60)
        self.d.focus_action("toggle", cfg, ts + 600)
        rest = self.d.focus_view(cfg, ts + 600 + 24 * 60 + 5)
        self.assertEqual((rest["phase"], rest["running"]), ("break", True))
        done = self.d.focus_view(cfg, ts + 99999)
        self.assertEqual((done["phase"], done["running"], done["round"]), ("work", False, 2))
        self.assertFalse(self.d.focus_action("nope", cfg, ts))

    def test_unchanged_and_partial_frames(self):
        a = self.go("goto:clock")
        b = self.go("stay", have=a.etag)
        self.assertEqual((a.etag == b.etag, b.dirty), (True, []))
        c = self.go("stay", after=60, have=a.etag)
        self.assertTrue(c.dirty is None or c.dirty)
        self.assertIsNone(self.go("stay", have="something else").dirty)

    def test_minute_aligned_wait(self):
        r = self.go("pin:clock")
        self.assertAlmostEqual(r.wait, 40.3, delta=0.6)

    def test_theme(self):
        self.store.update({"theme": "schedule", "dark_start": "16:00", "dark_end": "07:00"})
        self.assertLess(self.go("goto:weather").image.convert("L").getpixel((5, 5)), 20)
        weather = {"days": [{"date": "2026-12-22", "sunrise": "06:40", "sunset": "17:59"}]}
        cfg = {**self.store.get(), "theme": "sunset"}
        self.assertFalse(Director.is_dark(cfg, NOW, weather))
        self.assertTrue(Director.is_dark(cfg, NOW.replace(hour=18), weather))
        self.assertTrue(Director.is_dark(cfg, NOW.replace(hour=5), None))

    def test_state_survives_a_restart(self):
        self.go("pin:clock")
        self.go("rotate:landscape")
        self.d.save(force=True)
        again = Director(self.store, FakeHub(), self.state)
        self.assertEqual(again.server_id, self.d.server_id)
        self.assertNotEqual((again.boot, 0), (self.d.boot, 1))
        r = again.frame("k1", "tick", now=self.now)
        self.assertEqual((r.meta["screen"], r.meta["orientation"]), ("clock", "landscape"))

    def test_damaged_state_file(self):
        self.state.write_text('{"devices": {"k": 5}, "focus": []}')
        Director(self.store, FakeHub(), self.state).frame("k", now=self.now)

    def test_bad_device_id(self):
        with self.assertRaises(ValueError):
            self.d.device("a b\r\n")


class Dirty(unittest.TestCase):
    def test_rects_cover_every_change(self):
        a = Image.new("L", (1072, 1448), 255)
        b = a.copy()
        spots = [(3, 5), (1070, 700), (500, 1446), (501, 20), (10, 1000), (900, 300)]
        for p in spots:
            b.putpixel(p, 0)
        rects = dirty_rects(a, b)
        self.assertLessEqual(len(rects), 4)
        for x, y in spots:
            self.assertTrue(any(rx <= x < rx + w and ry <= y < ry + h for rx, ry, w, h in rects))
        for rx, ry, w, h in rects:
            self.assertTrue(rx + w <= 1072 and ry + h <= 1448)

    def test_whole_screen_and_none(self):
        a = Image.new("L", (100, 100), 255)
        self.assertIsNone(dirty_rects(a, Image.new("L", (100, 100), 0)))
        self.assertEqual(dirty_rects(a, a.copy()), [])
        self.assertIsNone(dirty_rects(a, Image.new("L", (10, 10), 0)))


if __name__ == "__main__":
    unittest.main()
