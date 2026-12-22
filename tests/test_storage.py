import contextlib
import io
import json
import os
import threading
import unittest
from unittest import mock

from common import NOW, TMP, day, storage
from storage import ConfigStore, habit_streak, in_window, parse_quick_todo


class Storage(unittest.TestCase):
    def setUp(self):
        self.path = TMP / f"{self.id()}.json"
        self.store = ConfigStore(self.path)

    def test_packaged_app_keeps_settings_outside_the_program(self):
        self.assertEqual(storage.data_dir(), storage.BASE_DIR)
        with mock.patch.object(storage, "PACKAGED", True):
            self.assertNotIn(storage.BASE_DIR, [storage.data_dir(), *storage.data_dir().parents])
            self.assertEqual(storage.data_dir().name.lower().replace(" ", "-"), "kindle-dash")

    def test_old_config_keeps_every_value(self):
        old = {"city": "Pune", "mode": "photo", "todos": [{"id": "todo-1", "text": "x", "done": True, "priority": "high"}], "unsplash_urls": ["https://e.org/a.jpg"], "stocks": ["^NSEI"]}
        self.path.write_text(json.dumps(old))
        cfg = ConfigStore(self.path).get()
        self.assertEqual({k: cfg[k] for k in ("city", "mode", "unsplash_urls", "stocks")}, {k: old[k] for k in ("city", "mode", "unsplash_urls", "stocks")})
        self.assertEqual(cfg["todos"], [{**old["todos"][0], "due": ""}])
        self.assertEqual(cfg["theme"], "light")

    def test_bad_values_never_replace_good_ones(self):
        bad = {"latitude": "abc", "units": "K", "mode": "nope", "playlist": ["nope"], "timezone": "Mars/Base", "photo_overlay": "yes", "dark_start": "25:00", "theme": None, "todos": "x"}
        before = self.store.get()
        self.assertEqual(self.store.update(bad), before)
        self.assertEqual(set(ConfigStore.rejected(bad)), set(bad))

    def test_nan_and_infinity_are_refused(self):
        for v in (float("nan"), float("inf")):
            self.assertEqual(self.store.update({"latitude": v})["latitude"], 51.5085)
            self.assertEqual(self.store.update({"refresh_seconds": v})["refresh_seconds"], 60)

    def test_unreadable_file_is_kept_and_backup_restored(self):
        self.store.update({"city": "Pune"})
        self.store.update({"city": "Delhi"})
        self.path.write_text("{broken")
        with contextlib.redirect_stdout(io.StringIO()):
            cfg = ConfigStore(self.path).get()
        self.assertEqual(cfg["city"], "Pune")
        self.assertTrue(list(self.path.parent.glob(f"{self.path.stem}.corrupt-*.json")))

    def test_environment_secret_is_used_but_not_saved(self):
        with mock.patch.dict(os.environ, {"PEXELS_API_KEY": "sekrit"}):
            self.assertEqual(self.store.get()["pexels_api_key"], "sekrit")
            self.store.update({"city": "Pune"})
        self.assertNotIn("sekrit", self.path.read_text())

    def test_parallel_writes_lose_nothing(self):
        threads = [threading.Thread(target=self.store.add_todo, args=(f"task {i}",)) for i in range(30)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(len(ConfigStore(self.path).get()["todos"]), 30)

    def test_todo_life_cycle(self):
        t = self.store.add_todo("  Buy milk ")
        self.assertEqual(t["text"], "Buy milk")
        self.assertTrue(self.store.toggle_todo(t["id"])["done"])
        self.assertEqual(self.store.update_todo(t["id"], {"due": "garbage", "priority": "high"})["priority"], "high")
        self.assertEqual(self.store.clear_done(), 1)
        self.assertIsNone(self.store.toggle_todo(t["id"]))
        self.assertIsNone(self.store.add_todo("   "))

    def test_ids_are_safe_in_headers(self):
        self.store.update({"todos": [{"id": "a;b,c\r\nX: y", "text": "x"}, {"id": "dup", "text": "1"}, {"id": "dup", "text": "2"}]})
        ids = [t["id"] for t in self.store.get()["todos"]]
        self.assertEqual(len(set(ids)), 3)
        self.assertTrue(all(i.replace("-", "").isalnum() for i in ids))

    def test_quick_add(self):
        today = NOW.date()  # a Tuesday
        for text, want in {
            "Call mom tomorrow": {"text": "Call mom", "due": day(1)}, "Pay rent friday !": {"text": "Pay rent", "due": day(3), "priority": "high"},
            "Buy milk": {"text": "Buy milk"}, "File it by 2027-01-05": {"text": "File it", "due": "2027-01-05"}, "Plan tuesday": {"text": "Plan", "due": day(7)}, "tomorrow": {"text": "tomorrow"},
        }.items():
            self.assertEqual(parse_quick_todo(text, today), want, text)

    def test_streak_and_windows(self):
        self.assertEqual(habit_streak([day(-2), day(-1)], NOW.date()), 2)
        self.assertEqual(habit_streak([day(-2), day(0)], NOW.date()), 1)
        self.assertTrue(in_window(NOW.replace(hour=23), "22:00", "06:00"))
        self.assertTrue(in_window(NOW.replace(hour=5), "22:00", "06:00"))
        self.assertFalse(in_window(NOW, "22:00", "06:00"))
        self.assertFalse(in_window(NOW, "16:00", "16:00"))

    def test_webcal_and_script_urls(self):
        self.assertEqual(self.store.add_item("calendars", {"name": "a", "url": "webcal://e.org/x.ics"})["url"], "https://e.org/x.ics")
        self.assertIsNone(self.store.add_item("feeds", {"name": "a", "url": "file:///etc/passwd"}))


if __name__ == "__main__":
    unittest.main()
