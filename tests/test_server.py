import base64
import hashlib
import http.client
import io
import json
import os
import threading
import time
import unittest
from unittest import mock

from PIL import Image

from common import TMP, FakeHub, picture, rich_config, storage
import server
from access import Access
from server import App, serve


class Http(unittest.TestCase):
    def setUp(self):
        store = storage.ConfigStore(TMP / f"{self.id()}.json")
        store.update(rich_config(mode="auto", playlist=["dashboard", "clock", "photo"]))
        self.app = App(store, FakeHub([picture(TMP / "srv.jpg")]), TMP / f"{self.id()}.state", Access(lambda: {}))
        self.srv = serve(self.app, "127.0.0.1", 0)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.app.stop()
        self.srv.shutdown()
        self.srv.server_close()

    def test_the_web_page_wins_over_a_choice_on_the_kindle(self):
        device = lambda: next(d for d in self.api("GET", "/api/state")[1]["devices"] if d["id"] == "pinned")
        playlist = self.api("GET", "/api/state")[1]["config"]["playlist"]
        for path, change in (("/api/devices/pinned", {"follow": True}), ("/api/config", {"playlist": playlist[::-1]})):
            self.call("GET", "/frame.png?dev=pinned&nav=pin:clock")
            self.assertEqual(device()["pin"], "clock")
            self.assertEqual(self.api("POST", path, change)[0], 200)
            self.assertIsNone(device()["pin"])
        for winner, left in (("kindle", "clock"), ("web", None)):
            self.call("GET", "/frame.png?dev=pinned&nav=pin:clock")
            self.api("POST", "/api/config", {"who_wins": winner})
            self.api("POST", "/api/config", {"playlist": playlist if left else playlist[::-1]})
            self.assertEqual(device()["pin"], left)
        self.api("POST", "/api/config", {"who_wins": "latest", "playlist": playlist})
        self.api("DELETE", "/api/devices/pinned")

    def call(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.app.port, timeout=15)
        c.request(method, path, body if body is None or isinstance(body, (bytes, str)) else json.dumps(body), headers or {})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, dict(r.getheaders()), data

    def api(self, method, path, body=None):
        status, _, data = self.call(method, path, body)
        return status, json.loads(data)

    def test_basic_pages(self):
        for path in ("/", "/api/health", "/api/version", "/api/state", "/frame.png", "/view", "/api/layout", "/api/layout.txt", "/qr.png", "/plugin/manifest"):
            self.assertEqual(self.call("GET", path)[0], 200, path)
        self.assertEqual(self.call("HEAD", "/api/health")[2], b"")
        self.assertEqual(self.call("GET", "/nope")[0], 404)
        self.assertEqual(self.call("GET", "/photos/..%2f..%2fconfig.json")[0], 404)

    def test_first_plugin_still_works(self):
        s, h, png = self.call("GET", "/frame.png?advance=0&orient=portrait")
        self.assertEqual((s, h["X-Kindle-Screen"], Image.open(io.BytesIO(png)).size), (200, "dashboard", (1072, 1448)))
        self.assertRegex(h["X-Kindle-Todo-Map"], r"^[\w-]+,\d+,\d+,\d+,\d+")
        self.assertEqual(h["X-Kindle-Version"], self.call("GET", "/api/version")[2].decode())
        self.assertEqual(self.call("GET", "/frame.png?advance=1")[1]["X-Kindle-Screen"], "clock")
        self.assertEqual(self.call("GET", "/frame.png?advance=-1")[1]["X-Kindle-Screen"], "dashboard")
        h = self.call("GET", "/frame.png?mode=weather&orient=landscape")[1]
        self.assertEqual((h["X-Kindle-Screen"], h["X-Kindle-Orientation"]), ("weather", "landscape"))

    def test_new_plugin_flow(self):
        s, h, _ = self.call("GET", "/frame.png?dev=k1&nav=tick&bat=81&chg=1&pv=2.0.0")
        s2, h2, body = self.call("GET", f"/frame.png?dev=k1&nav=stay&have={h['X-Kindle-Frame']}")
        self.assertEqual((s, s2, body, h2["X-Kindle-Dirty"]), (200, 204, b"", "none"))
        row = [z for z in h["X-Kindle-Touch-Map"].split(";") if z.startswith("todo:")][0].split(",")[0]
        s, h3, png = self.call("POST", f"/api/touch?dev=k1&action={row}&have={h['X-Kindle-Frame']}")
        self.assertEqual((s, png[:4]), (200, b"\x89PNG"))
        self.assertNotEqual(h3["X-Kindle-Dirty"], "none")
        self.assertEqual(h3["X-Kindle-Version"], self.call("GET", "/api/version")[2].decode())
        dev = self.api("GET", "/api/state")[1]["devices"][0]
        self.assertEqual((dev["battery"], dev["charging"], dev["plugin"], dev["online"]), (81, True, "2.0.0", True))
        self.assertEqual(self.call("POST", "/api/touch?dev=k1&action=todo:gone")[0], 404)
        self.assertEqual(self.call("POST", "/api/touch?dev=k1&action=rm:x")[0], 400)

    def test_poll_answers_at_once_when_something_changes(self):
        v = self.call("GET", "/api/version")[2].decode()
        threading.Timer(0.3, lambda: self.api("POST", "/api/todos", {"text": "x"})).start()
        t = time.time()
        got = self.call("GET", f"/api/poll?since={v}&wait=10&dev=k1&bat=5")[2].decode()
        self.assertNotEqual(got, v)
        self.assertLess(time.time() - t, 3)
        t = time.time()
        self.assertEqual(self.call("GET", f"/api/poll?since={got}&wait=0.3")[2].decode(), got)
        self.assertGreater(time.time() - t, 0.25)

    def test_preview_leaves_the_kindle_alone(self):
        self.call("GET", "/frame.png?dev=k1&nav=goto:clock")
        for q in ("screen=weather&dark=1&orient=landscape", "screen=clock&clock=words&w=200", "", "screen=bogus&page=99&photo=-5"):
            self.assertEqual(self.call("GET", "/frame.png?preview=1&" + q)[0], 200)
        self.assertEqual(self.app.director.devices["k1"].screen, "clock")
        self.assertEqual(self.call("GET", "/frame.png?mirror=k1")[0], 200)
        self.assertEqual(self.call("GET", "/frame.png?mirror=zz")[0], 404)

    def test_config_reports_what_was_refused(self):
        s, r = self.api("POST", "/api/config", {"units": "F", "latitude": "abc"})
        self.assertEqual((s, r["ok"], r["rejected"], r["config"]["units"]), (200, False, ["latitude"], "F"))
        self.assertEqual(self.call("POST", "/api/config", "[1,2]")[0], 400)
        self.assertEqual(self.call("POST", "/api/config", "{oops")[0], 400)

    def test_failed_city_lookup_keeps_the_old_place(self):
        with mock.patch.object(server, "geocode_city", side_effect=OSError("offline")):
            r = self.api("POST", "/api/config", {"city": "Paris", "units": "F"})[1]
        self.assertEqual((r["config"]["city"], r["config"]["units"], len(r["warnings"])), ("London", "F", 1))
        with mock.patch.object(server, "geocode_city", return_value={"city": "Paris", "latitude": 48.85, "longitude": 2.35, "timezone": "Europe/Paris"}):
            r = self.api("POST", "/api/config", {"city": "Paris"})[1]
        self.assertEqual((r["config"]["city"], r["config"]["timezone"]), ("Paris", "Europe/Paris"))

    def test_secrets_are_masked_and_survive_saving(self):
        self.api("POST", "/api/config", {"pexels_api_key": "sekrit", "unsplash_access_key": "sekrit2"})
        self.api("POST", "/api/config", {"pexels_api_key": "", "unsplash_access_key": "", "calendars": [{"id": "c", "name": "Renamed"}]})
        s, _, raw = self.call("GET", "/api/state")
        self.assertNotIn(b"sekrit", raw)
        self.assertNotIn(b"a.ics", raw)
        cfg = self.app.store.get()
        self.assertEqual((cfg["pexels_api_key"], cfg["calendars"][0]["name"], cfg["calendars"][0]["url"]), ("sekrit", "Renamed", "https://example.org/a.ics"))
        self.api("POST", "/api/config", {"clear_pexels_key": True})
        cfg = self.app.store.get()
        self.assertEqual((cfg["pexels_api_key"], cfg["unsplash_access_key"]), ("", "sekrit2"))
        self.assertTrue(self.api("POST", "/api/config", {"units": "C"})[1]["config"]["unsplash_key_set"])
        self.api("POST", "/api/config", {"clear_unsplash_key": True})
        self.assertEqual(self.app.store.get()["unsplash_access_key"], "")

    def test_unpacked_files_stay_in_use(self):
        folder = TMP / self.id()
        (folder / "web").mkdir(parents=True)
        page = folder / "web/index.html"
        page.write_text("x")
        os.utime(page, (0, 0))
        done = threading.Event()
        done.set()
        server.keep_unpacked(folder, done)
        self.assertGreater(page.stat().st_atime, 1e9)

    def test_token_login(self):
        self.app.token = "a-long-enough-token"
        s, _, page = self.call("GET", "/")
        self.assertEqual((s, b'action="/login"' in page), (401, True))
        for path in ("/api/state", "/frame.png", "/photos/srv.jpg"):
            self.assertEqual(self.call("GET", path)[0], 401, path)
        form = {"Content-Type": "application/x-www-form-urlencoded"}
        s, h, page = self.call("POST", "/login", "token=wrong", form)
        self.assertEqual((s, b"not the right token" in page, "Set-Cookie" in h), (401, True, False))
        s, h, _ = self.call("POST", "/login", "token=a-long-enough-token", {**form, "X-Forwarded-Proto": "https"})
        self.assertEqual((s, h["Location"]), (303, "/"))
        self.assertIn("HttpOnly", h["Set-Cookie"])
        self.assertIn("Secure", h["Set-Cookie"])
        self.assertEqual(self.call("GET", "/api/state", headers={"Cookie": h["Set-Cookie"].split(";")[0]})[0], 200)
        s, h, _ = self.call("GET", "/?token=a-long-enough-token")
        self.assertEqual((s, h["Location"]), (303, "/"))
        self.assertEqual(self.call("GET", "/frame.png?dev=k", headers={"X-Kindle-Token": "a-long-enough-token", "X-Forwarded-For": "8.8.8.8"})[0], 200)

    def test_internet_access_needs_a_token(self):
        s, body = self.call("GET", "/api/state", headers={"X-Forwarded-For": "8.8.8.8"})[::2]
        self.assertEqual((s, b"KD_TOKEN" in body), (403, True))
        self.assertEqual(self.call("GET", "/api/health", headers={"X-Forwarded-For": "8.8.8.8"})[0], 200)
        self.assertEqual(self.call("POST", "/login", "token=")[0], 400)
        with mock.patch.dict("os.environ", {"KD_PUBLIC_URL": "https://dash.example.org"}):
            self.assertEqual(self.call("GET", "/api/version", headers={"Host": "dash.example.org"})[0], 200)
        self.assertEqual(self.call("GET", "/api/version", headers={"Host": "dash.example.org"})[0], 403)

    def lock_as_stranger(self):
        self.assertEqual(self.api("POST", "/api/config", {"only_my_devices": True})[0], 200)
        self.app.access.trusted = lambda *a: False  # from here on, requests come from someone else's device

    def test_strangers_get_nothing(self):
        self.call("GET", "/frame.png?dev=browser")
        self.app.director.devices.clear()
        self.lock_as_stranger()
        for path in ("/", "/api/state", "/api/version", "/api/poll", "/frame.png", "/frame.png?dev=x", "/frame.png?preview=1", "/view", "/api/layout",
                     "/qr.png", "/photos/srv.jpg", "/plugin/manifest", "/plugin/file?name=main.lua", "/nope"):
            s, h, body = self.call("GET", path)
            self.assertEqual(s, 403, path)
            self.assertNotIn("X-Kindle-Grant", h)
        for method, path in (("POST", "/api/config"), ("POST", "/api/pair"), ("POST", "/api/upload"), ("POST", "/api/todos"), ("PATCH", "/api/todos/t0"), ("DELETE", "/api/todos/t0")):
            self.assertEqual(self.call(method, path, {"only_my_devices": False})[0], 403, path)
        for key in ("", "x", "' or 1=1"):
            self.assertEqual(self.call("GET", "/frame.png?dev=x", headers={"X-Kindle-Token": key, "X-Kindle-Pair": "1"})[0], 403)
        self.assertEqual(self.app.director.devices, {})
        self.assertTrue(self.app.store.get()["only_my_devices"])
        self.assertIn(b"private", self.call("GET", "/")[2])

    def test_known_kindle_collects_its_key_once(self):
        self.assertNotIn("X-Kindle-Grant", self.call("GET", "/frame.png?dev=k1&pv=2.1.0", headers={"X-Kindle-Pair": "1"})[1])
        self.lock_as_stranger()
        self.assertEqual(self.call("GET", "/plugin/file?name=main.lua")[0], 200)  # so that it can update itself
        self.assertEqual(self.call("GET", "/frame.png?dev=k2", headers={"X-Kindle-Pair": "1"})[0], 403)
        s, h, _ = self.call("GET", "/frame.png?dev=k1", headers={"X-Kindle-Pair": "1"})
        key = {"X-Kindle-Token": h["X-Kindle-Grant"]}
        self.assertEqual(self.call("GET", "/frame.png?dev=k1", headers=key)[0], 200)
        self.assertEqual(self.call("GET", "/frame.png?dev=k1", headers={"X-Kindle-Pair": "1"})[0], 403)  # the address alone no longer helps
        self.assertNotIn(key["X-Kindle-Token"], self.app.director.path.read_text())
        # the key opens only what the plugin needs
        for path, want in (("/api/poll?dev=k1&wait=0", 200), ("/plugin/manifest", 200), ("/frame.png?dev=k2", 403), ("/frame.png?dev=k1&mirror=k1", 403),
                           ("/frame.png?preview=1&dev=k1", 403), ("/api/state", 403), ("/", 403), ("/photos/srv.jpg", 403)):
            self.assertEqual(self.call("GET", path, headers=key)[0], want, path)
        self.assertEqual(self.call("POST", "/api/config", {"theme": "dark"}, key)[0], 200)
        self.assertEqual(self.call("POST", "/api/config", {"only_my_devices": False}, key)[0], 403)
        self.assertEqual(self.call("POST", "/api/pair", {}, key)[0], 403)
        self.app.director.forget("k1")
        self.assertEqual(self.call("GET", "/frame.png?dev=k1", headers=key)[0], 403)

    def test_adding_a_kindle_later(self):
        self.api("POST", "/api/config", {"only_my_devices": True})
        self.api("POST", "/api/pair", {})
        self.app.access.trusted = lambda *a: False
        self.assertEqual(self.call("GET", "/frame.png?dev=new")[0], 403)
        h = self.call("GET", "/frame.png?dev=new", headers={"X-Kindle-Token": "old", "X-Kindle-Pair": "1"})[1]
        self.assertEqual(self.call("GET", "/frame.png?dev=new", headers={"X-Kindle-Token": h["X-Kindle-Grant"]})[0], 200)
        self.assertEqual(self.call("GET", "/frame.png?dev=other", headers={"X-Kindle-Pair": "1"})[0], 403)  # one Kindle per press

    def test_locking_from_an_outside_device_is_refused(self):
        self.app.access.trusted = lambda *a: False
        self.assertEqual(self.api("POST", "/api/config", {"only_my_devices": True})[0], 409)
        self.assertFalse(self.app.store.get()["only_my_devices"])

    def test_who_is_trusted(self):
        peer = lambda user, ip, **kw: {"UserID": user, "HostName": f"h{ip}", "TailscaleIPs": [ip], **kw}
        a = Access(lambda: {"Self": {"UserID": 1, "DNSName": "mac.x.ts.net.", "TailscaleIPs": ["100.64.0.1"]},
                            "Peer": {"a": peer(1, "100.64.0.2"), "b": peer(2, "100.64.0.3"), "c": peer(1, "100.64.0.4", Tags=["tag:x"]), "d": peer(1, "100.64.0.5", Expired=True)}})
        a.refresh()
        self.assertEqual(a.name, "mac.x.ts.net")
        for client, local, proxied, want in (
                ("127.0.0.1", "127.0.0.1", False, True), ("192.168.1.10", "192.168.1.10", False, True), ("100.64.0.2", "100.64.0.1", False, True),
                ("192.168.1.9", "192.168.1.10", False, False), ("100.64.0.3", "100.64.0.1", False, False), ("100.64.0.4", "100.64.0.1", False, False),
                ("100.64.0.5", "100.64.0.1", False, False), ("100.64.0.2", "100.64.9.9", False, False), ("127.0.0.1", "127.0.0.1", True, False), ("", "", False, False)):
            self.assertEqual(a.trusted(client, local, proxied), want, (client, local, proxied))
        gone = Access(lambda: {})
        self.assertFalse(gone.trusted("100.64.0.2", "100.64.0.1"))

    def test_files_with_secrets_are_private(self):
        self.app.store.update({"city": "Pune"})
        if os.name != "nt":
            self.assertEqual(self.app.store.path.stat().st_mode & 0o777, 0o600)

    def test_brightness(self):
        s, h, _ = self.call("GET", "/frame.png?dev=lamp&light=40")
        self.assertEqual((s, h["X-Kindle-Brightness"]), (200, "back=back"))
        lamp = lambda: next(d for d in self.api("GET", "/api/state")[1]["devices"] if d["id"] == "lamp")
        self.assertEqual(lamp()["light"], 40)
        self.assertEqual(self.api("POST", "/api/devices/lamp", {"light": 72})[0], 200)
        _, h, _ = self.call("GET", "/frame.png?dev=lamp&light=40")
        self.assertRegex(h["X-Kindle-Brightness"], r"^set-\d+=72$")
        self.assertEqual(lamp()["light"], 72)  # not the stale 40
        for bad in (101, -1, "50", True, None):
            self.assertEqual(self.api("POST", "/api/devices/lamp", {"light": bad})[0], 400)
        r = self.api("POST", "/api/config", {"light_schedule": [{"start": "00:00", "end": "23:59", "level": 12}, {"start": "bad", "level": 900}]})[1]
        self.assertEqual([(x["start"], x["end"], x["level"], x["on"]) for x in r["config"]["light_schedule"]], [("00:00", "23:59", 12, True), ("18:00", "23:00", 100, True)])
        self.api("POST", "/api/config", {"light_schedule": []})
        self.api("DELETE", "/api/devices/lamp")

    def test_todo_and_item_routes(self):
        s, r = self.api("POST", "/api/todos", {"text": "Call mom tomorrow"})
        self.assertEqual((s, r["todo"]["text"], bool(r["todo"]["due"])), (201, "Call mom", True))
        tid = r["todo"]["id"]
        self.assertTrue(self.api("POST", f"/api/todos/{tid}/toggle")[1]["todo"]["done"])
        self.assertEqual(self.api("PATCH", f"/api/todos/{tid}", {"text": "New"})[1]["todo"]["text"], "New")
        self.assertEqual(self.api("DELETE", f"/api/todos/{tid}")[0], 200)
        self.assertEqual(self.api("DELETE", f"/api/todos/{tid}")[0], 404)
        self.assertEqual(self.api("POST", "/api/todos", {"text": " "})[0], 400)
        for kind, body in {"habits": {"text": "Read"}, "feeds": {"url": "https://e.org/r"}, "countdowns": {"label": "x", "date": "2027-01-01"}, "world_clocks": {"label": "Rome", "tz": "Europe/Rome"}}.items():
            s, r = self.api("POST", f"/api/items/{kind}", body)
            self.assertEqual(s, 201, kind)
            self.assertEqual(self.api("DELETE", f"/api/items/{kind}/{r['item']['id']}")[0], 200)
        self.assertNotIn("url", self.api("POST", "/api/items/calendars", {"url": "https://e.org/secret.ics"})[1]["item"])
        self.assertEqual(self.api("POST", "/api/items/feeds", {"url": "javascript:alert(1)"})[0], 400)
        self.assertEqual(self.api("POST", "/api/items/nope", {})[0], 404)
        self.assertEqual(self.api("POST", "/api/habits/h2/toggle", {"day": "bad"})[0], 400)
        self.assertEqual(len(self.api("POST", "/api/habits/h2/toggle", {})[1]["habit"]["log"]), 1)

    def test_push_focus_devices(self):
        self.call("GET", "/frame.png?dev=k1&nav=tick")
        self.assertEqual(self.api("POST", "/api/push", {"screen": "note"})[1]["devices"], 1)
        self.assertEqual(self.api("POST", "/api/push", {"screen": "x"})[0], 400)
        self.assertEqual(self.api("POST", "/api/action", {"action": "focus:toggle"})[0], 200)
        self.assertTrue(self.api("GET", "/api/state")[1]["focus"]["running"])
        self.assertEqual(self.api("POST", "/api/devices/k1", {"name": "Desk", "orientation": "landscape"})[0], 200)
        self.assertEqual(self.call("GET", "/frame.png?dev=k1&nav=stay&orient=portrait")[1]["X-Kindle-Orientation"], "landscape")
        self.assertEqual(self.api("DELETE", "/api/devices/k1")[0], 200)

    def test_uploads(self):
        exif = Image.Exif()
        exif[0x010F] = "SecretCamera"
        raw = picture(TMP / "up.jpg", exif=exif).read_bytes()
        names = [json.loads(self.call("POST", "/api/upload?name=My%20cat.jpg", raw, {"Content-Type": "image/jpeg"})[2])["filename"] for _ in range(2)]
        self.assertEqual(names, ["My-cat.jpg", "My-cat-2.jpg"])
        self.assertNotIn(b"SecretCamera", (storage.PHOTOS_DIR / names[0]).read_bytes())
        s, r = self.api("POST", "/api/upload", {"filename": "../../evil.png", "data": "data:image/png;base64," + base64.b64encode(raw).decode()})
        self.assertEqual((s, r["filename"]), (201, "evil.jpg"))
        self.assertEqual(self.call("POST", "/api/upload?name=a.jpg", b"<html>", {"Content-Type": "image/jpeg"})[0], 415)
        self.assertEqual(self.api("PATCH", "/api/photos/My-cat.jpg", {"caption": "Cat"})[0], 200)
        self.assertIn({"name": "My-cat.jpg", "caption": "Cat"}, self.api("GET", "/api/state")[1]["photos"])
        self.assertEqual(self.call("GET", "/photos/My-cat.jpg?w=100")[0], 200)
        for n in (*names, "evil.jpg"):
            self.assertEqual(self.api("DELETE", f"/api/photos/{n}")[0], 200)
        self.assertEqual(self.app.store.get()["photo_caption_text"], {})

    def test_other_websites_are_kept_out(self):
        self.assertEqual(self.call("POST", "/api/refresh", "{}", {"Origin": "http://evil.example"})[0], 403)
        self.assertEqual(self.call("GET", "/api/state", headers={"Host": "evil.example"})[0], 403)
        self.assertEqual(self.call("POST", "/api/refresh", "{}", {"Origin": f"http://127.0.0.1:{self.app.port}"})[0], 200)
        for host in ("localhost", "mymac.local:8080", "192.168.1.10:8080", "[::1]:8080"):
            self.assertTrue(server.host_allowed(host), host)

    def test_access_token(self):
        self.app.token = "abc"
        self.assertEqual(self.call("GET", "/api/state")[0], 401)
        self.assertEqual(self.call("GET", "/api/health")[0], 200)
        self.assertEqual(self.call("GET", "/frame.png?dev=k", headers={"X-Kindle-Token": "abc"})[0], 200)
        cookie = self.call("GET", "/?token=abc")[1]["Set-Cookie"].split(";")[0]
        self.assertEqual(self.call("GET", "/api/state", headers={"Cookie": cookie})[0], 200)

    def test_oversized_body(self):
        self.assertEqual(self.call("POST", "/api/config", headers={"Content-Length": "99999999"})[0], 413)

    def test_plugin_download_matches_manifest(self):
        rows = [r.split() for r in self.call("GET", "/plugin/manifest")[2].decode().splitlines()]
        files = {r[1]: r[2] for r in rows if r[0] == "FILE"}
        self.assertLessEqual({"main.lua", "_meta.lua", "VERSION", "kindledash_net.lua", "kindledash_view.lua"}, set(files))
        for name, digest in files.items():
            self.assertEqual(hashlib.md5(self.call("GET", f"/plugin/file?name={name}")[2]).hexdigest(), digest)
        self.assertEqual(self.call("GET", "/plugin/file?name=../kindle-dash.conf")[0], 404)

    def test_many_clients_at_once(self):
        codes = []
        threads = [threading.Thread(target=lambda i=i: codes.append(self.call("GET", f"/frame.png?dev=k{i % 4}&nav=next")[0])) for i in range(24)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(codes, [200] * 24)


if __name__ == "__main__":
    unittest.main()
