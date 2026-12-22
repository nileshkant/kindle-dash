"""Kindle Dash HTTP server: frames for Kindles, a JSON API and the web admin. Stdlib only."""

from __future__ import annotations

import base64
import binascii
import contextlib
import hashlib
import hmac
import io
import ipaddress
import json
import mimetypes
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.parse
import urllib.request
import webbrowser
import zipfile
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps, UnidentifiedImageError

import qr
import renderer
from access import KINDLE_ROUTES, KINDLE_SETTINGS, Access
from director import PAIRING, Director, Result
from fetchers import IMAGE_EXTS, DataHub, explain, geocode_city
from storage import (BASE_DIR, PACKAGED, PHOTOS_DIR, VALID_CLOCK_STYLES, VALID_MODES, VALID_SCREENS, VALID_WIDGETS, ConfigStore, local_now,
                     parse_quick_todo)

VERSION = "2.4.0"
WEB_DIR = BASE_DIR / "web"
PLUGIN_DIR = BASE_DIR / "kindle-client" / "kindledash.koplugin"
MAX_JSON = 1024 * 1024
MAX_UPLOAD = 40 * 1024 * 1024
LIST_LIMITS = {"habits": 12, "calendars": 10, "feeds": 10, "world_clocks": 6, "countdowns": 8}
ITEM_KINDS = tuple(LIST_LIMITS)
SECRETS = {"pexels_api_key": "pexels_key", "unsplash_access_key": "unsplash_key"}  # setting: its name in <name>_set and clear_<name>


_PAGE = """<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Kindle Dash</title>
<style>body{font:17px/1.5 system-ui,sans-serif;max-width:24em;margin:18vh auto;padding:0 24px;color:#1a1a1a;background:#fff}label{display:block}
input,button{font:inherit;box-sizing:border-box;width:100%;padding:12px;margin-top:10px;border-radius:10px;border:1px solid #8888;background:transparent;color:inherit}
button{background:#1a1a1a;color:#fff;border:0;font-weight:600}.bad{color:#b3261e}
@media(prefers-color-scheme:dark){body{color:#eee;background:#111}button{background:#eee;color:#111}.bad{color:#ff8a80}}</style>
"""
LOGIN_PAGE = _PAGE + """<h1>Kindle Dash</h1><!--problem--><form method="post" action="/login"><label>Access token
<input type="password" name="token" autocomplete="current-password" required autofocus></label><button>Open</button></form></html>"""
PRIVATE_PAGE = (_PAGE + """<h1>This dashboard is private</h1><p>If it is yours, turn on Tailscale on this device, signed in to the same account as the computer, and use the Tailscale address. You can find it on the computer, in the Kindle tab.</p></html>""").encode()


class ApiError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def local_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 80))  # no packet is sent; this only asks which interface would be used
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def host_allowed(host: str) -> bool:
    """Refuse unfamiliar host names, so a website cannot reach this server through DNS rebinding."""
    name = urllib.parse.urlsplit(f"//{host}").hostname or ""
    if not name:
        return True
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        pass
    extra = [h.strip().lower() for h in os.environ.get("KD_ALLOWED_HOSTS", "").split(",") if h.strip()]
    extra.append(urllib.parse.urlsplit(os.environ.get("KD_PUBLIC_URL", "")).hostname or "")
    return "." not in name or name.endswith((".local", ".lan", ".home", ".internal", ".ts.net")) or name in extra


def safe_config(cfg: dict[str, Any]) -> dict[str, Any]:
    """Config for the browser, without values that grant access to something."""
    out = dict(cfg)
    for key, name in SECRETS.items():
        out[f"{name}_set"] = bool(cfg[key])
        out[key] = ""
    out["calendars"] = [{"id": c["id"], "name": c["name"], "host": urllib.parse.urlsplit(c["url"]).hostname or ""} for c in cfg["calendars"]]
    return out


def save_photo(raw: bytes, name: str) -> str:
    """Re-encode an upload: proves it is an image, strips location metadata, fixes rotation, bounds the size."""
    try:
        img = Image.open(io.BytesIO(raw))
        img.load()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError, ValueError):
        img = _open_heic(raw)
        if img is None:
            raise ApiError(415, "That file is not an image this server can read") from None
    img = ImageOps.exif_transpose(img)
    if img.mode in ("RGBA", "LA", "P"):
        rgba = img.convert("RGBA")
        img = Image.new("RGB", img.size, "white")
        img.paste(rgba, mask=rgba.getchannel("A"))
    img = img.convert("RGB")
    img.thumbnail((2600, 2600), Image.Resampling.LANCZOS)
    stem = re.sub(r"[^A-Za-z0-9_-]+", "-", Path(name).stem).strip("-")[:60] or "photo"
    PHOTOS_DIR.mkdir(parents=True, exist_ok=True)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=90)
    n = 1
    while True:
        dest = PHOTOS_DIR / (f"{stem}.jpg" if n == 1 else f"{stem}-{n}.jpg")
        try:
            with open(dest, "xb") as fh:
                fh.write(buf.getvalue())
            return dest.name
        except FileExistsError:
            n += 1


def _open_heic(raw: bytes) -> Image.Image | None:
    if raw[4:8] != b"ftyp" or not shutil.which("sips"):
        return None
    with tempfile.TemporaryDirectory() as tmp:
        src, dst = Path(tmp) / "in.heic", Path(tmp) / "out.jpg"
        src.write_bytes(raw)
        done = subprocess.run(["sips", "-s", "format", "jpeg", str(src), "--out", str(dst)], capture_output=True, timeout=40)
        if done.returncode != 0 or not dst.exists():
            return None
        img = Image.open(dst)
        img.load()
        return img


def plugin_files() -> list[tuple[str, Path]]:
    return [(p.name, p) for p in sorted(PLUGIN_DIR.iterdir()) if p.is_file() and not p.name.startswith(".")] if PLUGIN_DIR.exists() else []


def plugin_version() -> str:
    try:
        return (PLUGIN_DIR / "VERSION").read_text().strip()
    except OSError:
        return ""


def kindle_zip(url: str = "", token: str = "") -> bytes:
    """The plugin, ready to copy to a Kindle by hand, with the server's address filled in when it is known.

    There is deliberately no "koreader" folder inside: dragging one onto the Kindle could replace KOReader itself.
    """
    steps = ["Kindle Dash for KOReader", "",
             "1. Plug the Kindle into this computer.",
             '2. Copy the folder "kindledash.koplugin" into koreader/plugins/ on the Kindle.']
    if url:
        steps.append('3. Copy "kindle-dash.conf" to the top level of the Kindle, next to its "documents" folder.')
    steps += [f"{len(steps) - 1}. Eject the Kindle, restart KOReader and choose Tools > Kindle Dash > Open the dashboard.", "",
              "The Kindle finds a Kindle Dash server on the same Wi-Fi by itself, after a few seconds. For any other server,",
              "enter its address in the same menu, under Computer."]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("READ ME FIRST.txt", "\r\n".join(steps) + "\r\n")
        for name, path in plugin_files():
            z.writestr(f"kindledash.koplugin/{name}", path.read_bytes())
        if url:
            z.writestr("kindle-dash.conf", f'SERVER_URL="{url}"\n' + (f'TOKEN="{token}"\n' if token else ""))
    return buf.getvalue()


class App:
    """Everything behind the HTTP layer. One instance per process; tests build their own."""

    def __init__(self, store: ConfigStore | None = None, hub: Any = None, state_path: Path | None = None, access: Access | None = None) -> None:
        self.access = access or Access()
        self.store = store or ConfigStore()
        self.director: Director | None = None
        self.hub = hub or DataHub(on_fill=self._filled)
        self.director = Director(self.store, self.hub, state_path)
        self.port = 8080
        self.token = os.environ.get("KD_TOKEN", "").strip()
        self.last_layout: dict[str, Any] = {"screen": "dashboard", "orientation": "portrait", "width": renderer.WIDTH, "height": renderer.HEIGHT, "touch": []}
        self._stop = threading.Event()

    def _filled(self, key: str) -> None:
        if self.director:
            self.director.bump()  # first data for a source has arrived, so open screens can improve

    def refresh_url(self) -> None:
        """The address phones should use. When locked, that is the Tailscale one: the Wi-Fi address would refuse them."""
        self.access.refresh(older_than=30)
        host = self.access.name if self.locked and self.access.name else local_ip()
        self.director.server_url = os.environ.get("KD_PUBLIC_URL", "").rstrip("/") or f"http://{host}:{self.port}"

    def kindle_url(self) -> str:
        """The address a Kindle should use: it is on the Wi-Fi, never on Tailscale."""
        return os.environ.get("KD_PUBLIC_URL", "").rstrip("/") or f"http://{local_ip()}:{self.port}"

    @property
    def locked(self) -> bool:
        return self.store.get()["only_my_devices"]

    def background(self) -> None:
        while not self._stop.is_set():
            try:
                self.refresh_url()
                self.director.warm()
            except Exception:
                traceback.print_exc()
            self._stop.wait(45)

    def stop(self) -> None:
        self._stop.set()
        self.director.save(force=True)

    # --- operations -----------------------------------------------------------------------
    def state(self) -> dict[str, Any]:
        cfg = self.store.get()
        now = local_now(cfg)
        ring = self.director.ring(cfg, now, cfg["mode"])
        return {
            "version": self.director.version, "app_version": VERSION, "plugin_version": plugin_version(), "packaged": PACKAGED, "config": safe_config(cfg),
            "status": self.hub.status(cfg), "devices": self.director.list_devices(), "focus": self.director.focus_view(cfg, now.timestamp()),
            "photos": [{"name": p.name, "caption": cfg["photo_caption_text"].get(p.name, "")} for p in self.hub.list_local_photos()],
            "server_url": self.director.server_url, "now": now.isoformat(timespec="seconds"), "today": now.date().isoformat(), "ring": ring,
            "empty": [s for s in VALID_SCREENS if renderer.is_empty(s, cfg)],
            "access": {"tailscale": self.access.name, "devices": sorted(set(self.access.peers.values())), "pairing": max(0, round(self.director.pair_until - time.time()))},
            "options": {"screens": VALID_SCREENS, "modes": VALID_MODES, "clock_styles": VALID_CLOCK_STYLES, "widgets": VALID_WIDGETS},
        }

    def update_config(self, body: dict[str, Any]) -> dict[str, Any]:
        patch = dict(body)
        warnings = []
        before = self.store.get()
        # The browser never receives the keys, so a blank one means "unchanged" unless it says otherwise.
        for key, name in SECRETS.items():
            clear = patch.pop(f"clear_{name}", False)
            if not str(patch.get(key) or "").strip():
                patch.pop(key, None)
                if clear:
                    patch[key] = ""
        if "calendars" in patch:  # addresses are masked in /api/state; restore them by id
            known = {c["id"]: c["url"] for c in before["calendars"]}
            if isinstance(patch["calendars"], list):
                patch["calendars"] = [{**c, "url": c.get("url") or known.get(c.get("id"), "")} for c in patch["calendars"] if isinstance(c, dict)]
        rejected = self.store.rejected(patch)
        place = None
        city = str(patch.get("city") or "").strip()
        if city and city.lower() != before["city"].lower() and "latitude" not in patch:
            try:
                place = geocode_city(city)
            except Exception as exc:
                warnings.append(f"Could not look up “{city}” ({explain(exc)}). Kept {before['city']}.")
            else:
                if not place:
                    warnings.append(f"No place called “{city}” was found. Kept {before['city']}.")
            patch.pop("city")
            if place:
                patch.update({k: place[k] for k in ("city", "latitude", "longitude")})
                if place.get("timezone"):
                    patch["timezone"] = place["timezone"]
        updated = self.store.update(patch)
        if patch.get("mode") in VALID_MODES:
            self.director.follow_web()
        if updated["only_my_devices"] != before["only_my_devices"]:
            self.refresh_url()
        if updated["light_schedule"] != before["light_schedule"]:
            self.director.follow_light_schedule()
        self.director.bump()
        return {"ok": not rejected and not warnings, "config": safe_config(updated), "rejected": rejected, "warnings": warnings, "geocoded": place}

    def add_todo(self, body: dict[str, Any]) -> dict[str, Any]:
        text = str(body.get("text") or "").strip()
        if not text:
            raise ApiError(400, "Write something first")
        fields = {"text": text}
        if "due" not in body and body.get("priority", "normal") == "normal":
            fields = parse_quick_todo(text, local_now(self.store.get()).date())
        else:
            fields.update({k: body[k] for k in ("due", "priority") if k in body})
        todo = self.store.add_item("todos", fields)
        if not todo:
            raise ApiError(409, "The list is full. Clear some finished tasks first")
        return todo

    def add_item(self, kind: str, body: dict[str, Any]) -> dict[str, Any]:
        if kind == "world_clocks" and not body.get("tz"):
            label = str(body.get("label") or "").strip()
            if not label:
                raise ApiError(400, "Type a city")
            try:
                place = geocode_city(label)
            except Exception as exc:
                raise ApiError(502, f"Could not look up that city: {explain(exc)}") from None
            if not place or not place.get("timezone"):
                raise ApiError(404, f"No place called “{label}” was found")
            body = {"label": place["city"], "tz": place["timezone"]}
        have = len(self.store.get()[kind])
        item = self.store.add_item(kind, body)
        if not item:
            if have >= LIST_LIMITS[kind]:
                raise ApiError(409, "The list is full. Remove one first")
            need = {"habits": "Give the habit a name", "countdowns": "Pick a date", "calendars": "That is not a web address", "feeds": "That is not a web address"}
            raise ApiError(400, need.get(kind, "That could not be added"))
        return {k: v for k, v in item.items() if not (kind == "calendars" and k == "url")}

    def act(self, action: str) -> str | None:
        """Perform a tap from a frame's touch map. Returns the navigation it implies."""
        verb, _, arg = action.partition(":")
        cfg = self.store.get()
        now = local_now(cfg)
        if verb == "todo":
            done = self.store.toggle_todo(arg)
        elif verb == "habit":
            done = self.store.toggle_habit(arg, now.date().isoformat())
        elif verb == "focus":
            done = self.director.focus_action(arg, cfg, now.timestamp())
        elif verb == "goto" and arg in VALID_SCREENS:
            return action
        else:
            raise ApiError(400, "Unknown action")
        if not done:
            raise ApiError(404, "That item no longer exists")
        self.director.bump()
        return None


def make_handler(app: App) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = f"KindleDash/{VERSION}"
        sys_version = ""
        timeout = 75  # long polls answer within 55 s; anything slower is a dead connection

        # --- plumbing ---------------------------------------------------------------------
        def log_message(self, fmt: str, *args: Any) -> None:
            if os.environ.get("KD_DEBUG") == "1":
                super().log_message(fmt, *args)

        def send(self, body: bytes, ctype: str, status: int = 200, headers: dict[str, str] | None = None, cache: str = "no-store") -> None:
            self.send_response(status)
            if status != 204:
                self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            self.send_header("X-Content-Type-Options", "nosniff")
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def json(self, obj: Any, status: int = 200) -> None:
            self.send(json.dumps(obj, ensure_ascii=False).encode(), "application/json; charset=utf-8", status)

        def text(self, body: str, status: int = 200) -> None:
            self.send(body.encode(), "text/plain; charset=utf-8", status)

        def body(self, limit: int = MAX_JSON) -> bytes:
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                raise ApiError(400, "Bad Content-Length") from None
            if length < 0:
                raise ApiError(400, "Bad Content-Length")
            if length > limit:
                self.close_connection = True
                raise ApiError(413, f"Too large. The limit is {limit // (1024 * 1024)} MB")
            return self.rfile.read(length) if length else b""

        def payload(self, limit: int = MAX_JSON) -> dict[str, Any]:
            raw = self.body(limit)
            if not raw:
                return {}
            try:
                got = json.loads(raw)
            except ValueError:
                raise ApiError(400, "That is not valid JSON") from None
            if not isinstance(got, dict):
                raise ApiError(400, "Expected a JSON object")
            return got

        def arg(self, name: str, default: str = "") -> str:
            return (self.qs.get(name) or [default])[0]

        def guard(self) -> None:
            if not host_allowed(self.headers.get("Host", "")):
                raise ApiError(403, "Unknown host name. Add it to KD_ALLOWED_HOSTS to allow it")
            origin = self.headers.get("Origin")
            if self.command not in ("GET", "HEAD") and origin and urllib.parse.urlsplit(origin).netloc != self.headers.get("Host"):
                raise ApiError(403, "Requests from other websites are not allowed")
            self.limited = False
            if self.path_only == "/api/health" or self.path_only == "/login" and app.token:
                return
            if app.locked:
                if self.trusted() or app.token and self.has_token():
                    return
                if self.is_kindle():
                    self.limited = True
                    return
                raise ApiError(403, "This dashboard is private")
            if app.token and not self.has_token():
                raise ApiError(401, "This dashboard needs its access token")
            if not app.token and (self.proxied() or ipaddress.ip_address(self.client_address[0]).is_global):
                raise ApiError(403, "This server can be reached from the internet, so it needs a password first. Set KD_TOKEN and restart it")

        def proxied(self) -> bool:
            return any(self.headers.get(h) for h in ("X-Forwarded-For", "Forwarded", "X-Real-IP", "Via"))

        def trusted(self) -> bool:
            return app.access.trusted(self.client_address[0], self.connection.getsockname()[0], self.proxied())

        def is_kindle(self) -> bool:
            """A paired Kindle, one that is about to collect its key, or neither."""
            if self.path_only not in KINDLE_ROUTES or self.arg("mirror") or self.arg("preview") or self.path_only in ("/frame.png", "/api/touch") and not self.arg("dev"):
                return False
            dev, key = self.arg("dev"), self.headers.get("X-Kindle-Token")
            owner = app.director.by_key(key) if key else None
            if owner:
                return dev in ("", owner.id)
            return app.director.awaiting(self.client_address[0], dev) or bool(dev) and self.wants_key() and time.time() < app.director.pair_until

        def wants_key(self) -> bool:
            return self.headers.get("X-Kindle-Pair") == "1"

        def has_token(self) -> bool:
            cookie = re.search(r"(?:^|;\s*)kd=([^;]+)", self.headers.get("Cookie", ""))
            given = self.headers.get("X-Kindle-Token") or self.arg("token") or (urllib.parse.unquote(cookie[1]) if cookie else "")
            return self.token_matches(given)

        def token_matches(self, given: str) -> bool:
            right = hmac.compare_digest(given.encode(), app.token.encode())
            if given and not right:
                time.sleep(1)  # makes guessing hopeless
            return right

        def token_cookie(self) -> str:
            secure = "; Secure" if self.headers.get("X-Forwarded-Proto") == "https" else ""
            return f"kd={urllib.parse.quote(app.token)}; Path=/; Max-Age=31536000; HttpOnly; SameSite=Lax{secure}"

        def login(self) -> None:
            form = urllib.parse.parse_qs(self.body(4096).decode("utf-8", "replace"))
            if self.token_matches((form.get("token") or [""])[0].strip()):
                self.send(b"", "text/plain", 303, {"Location": "/", "Set-Cookie": self.token_cookie()})
            else:
                self.login_page('<p class="bad" role="alert">That is not the right token.</p>')

        def login_page(self, problem: str = "") -> None:
            self.send(LOGIN_PAGE.replace("<!--problem-->", problem).encode(), "text/html; charset=utf-8", 401)

        def handle_request(self) -> None:
            url = urllib.parse.urlsplit(self.path)
            self.path_only = url.path.rstrip("/") or "/"
            self.qs = urllib.parse.parse_qs(url.query)
            try:
                self.guard()
                route = getattr(self, f"route_{'GET' if self.command == 'HEAD' else self.command}")
                route(self.path_only)
            except ApiError as exc:
                if exc.status == 403 and self.path_only == "/" and app.locked:
                    self.send(PRIVATE_PAGE, "text/html; charset=utf-8", 403)
                elif exc.status == 401 and self.path_only == "/":
                    self.login_page()
                else:
                    self.fail(exc.status, str(exc))
            except (BrokenPipeError, ConnectionResetError, TimeoutError):
                self.close_connection = True
            except Exception:
                traceback.print_exc()
                self.fail(500, "Something went wrong on the server. The log has details")

        def fail(self, status: int, message: str) -> None:
            try:
                self.json({"error": message}, status)
            except OSError:
                self.close_connection = True

        do_GET = do_HEAD = do_POST = do_PATCH = do_DELETE = handle_request

        # --- GET ------------------------------------------------------------------------------
        def route_GET(self, path: str) -> None:
            d = app.director
            if path in ("/", "/index.html"):
                if app.token and self.arg("token"):  # keep the token out of the address bar and history
                    self.send(b"", "text/plain", 303, {"Location": "/", "Set-Cookie": self.token_cookie()})
                    return
                self.send((WEB_DIR / "index.html").read_bytes(), "text/html; charset=utf-8", cache="no-cache")
            elif path == "/api/health":
                self.json({"ok": True, "app": "kindle-dash", "id": d.server_id, "time": int(time.time()), "version": d.version, "app_version": VERSION})
            elif path == "/api/version":
                self.text(d.version)
            elif path == "/api/poll":
                self.poll()
            elif path == "/api/state":
                self.json(app.state())
            elif path == "/frame.png":
                self.frame()
            elif path == "/view":
                self.view()
            elif path == "/api/layout":
                self.json(app.last_layout)
            elif path == "/api/layout.txt":
                rows = [f"SCREEN|{app.last_layout['screen']}|{app.last_layout['orientation']}"]
                rows += ["|".join(["TODO", t["action"][5:], *(str(t[k]) for k in ("x1", "y1", "x2", "y2"))]) for t in app.last_layout["touch"] if t["action"].startswith("todo:")]
                self.text("\n".join(rows) + "\n")
            elif path == "/qr.png":
                self.qr()
            elif path.startswith("/photos/"):
                self.photo(path[len("/photos/"):])
            elif path == "/kindle.zip":
                self.send(kindle_zip(app.kindle_url(), app.token), "application/zip", headers={"Content-Disposition": 'attachment; filename="KindleDash-Kindle.zip"'})
            elif path == "/plugin/manifest":
                rows = [f"VERSION {plugin_version()}"]
                rows += [f"FILE {name} {hashlib.md5(p.read_bytes()).hexdigest()} {p.stat().st_size}" for name, p in plugin_files()]
                self.text("\n".join(rows) + "\n")
            elif path == "/plugin/file":
                target = dict(plugin_files()).get(self.arg("name"))
                if not target:
                    raise ApiError(404, "No such plugin file")
                self.send(target.read_bytes(), "application/octet-stream")
            else:
                raise ApiError(404, "Not found")

        def poll(self) -> None:
            dev = self.arg("dev")
            if dev:
                self.telemetry(dev)
            try:
                wait = float(self.arg("wait", "25"))
            except ValueError:
                wait = 25.0
            self.text(app.director.wait(self.arg("since"), wait))

        def telemetry(self, dev: str) -> None:
            try:
                device = app.director.device(dev)
            except ValueError:
                raise ApiError(400, "Bad device id") from None
            bat, chg = self.arg("bat"), self.arg("chg")
            app.director.seen(device, self.client_address[0], int(bat) if bat.isdigit() else None, chg == "1" if chg else None, self.arg("pv"),
                              int(self.arg("light")) if re.fullmatch(r"[0-9]{1,3}", self.arg("light")) else None)

        def frame(self, nav: str | None = None) -> None:
            d = app.director
            orient = self.arg("orient").lower()
            wanted = self.arg("screen") or self.arg("mode")
            if self.arg("mirror"):
                img = d.mirror(self.arg("mirror"))
                if img is None:
                    raise ApiError(404, "That Kindle has not shown anything yet")
                self.send(renderer.encode_png(img), "image/png")
                return
            if self.arg("preview") == "1":
                self.preview(wanted, orient)
                return
            dev = self.arg("dev")
            legacy = not dev
            if legacy:
                # Plugin 1.x and the shell client: identified by address, always sent a full frame.
                dev = f"ip-{self.client_address[0]}"
                step = {"1": "next", "true": "next", "yes": "next", "next": "next", "-1": "prev", "prev": "prev"}.get(self.arg("advance", "0").lower(), "stay")
                d.seen(d.device(dev), self.client_address[0], plugin="1.x")
                res = d.frame(dev, step, orient=orient, legacy_screen=wanted if wanted in VALID_SCREENS else "")
            else:
                self.telemetry(dev)
                res = d.frame(dev, nav or self.arg("nav", "tick"), orient=orient, have=self.arg("have"))
            app.last_layout = res.meta
            headers = self.frame_headers(res)
            if not legacy and self.wants_key() and app.locked and (not d.device(dev).paired or time.time() < d.pair_until):
                headers["X-Kindle-Grant"] = d.grant(dev)
            if not legacy and res.etag == self.arg("have") and not res.flash:
                self.send(b"", "", 204, headers)
            else:
                self.send(res.png(), "image/png", headers=headers)

        def frame_headers(self, res: Result) -> dict[str, str]:
            boxes = [(t["action"], t["x1"], t["y1"], t["x2"], t["y2"]) for t in res.meta["touch"]]
            cfg = app.store.get()
            headers = {
                "X-Kindle-Screen": res.meta["screen"],
                "X-Kindle-Orientation": res.meta["orientation"],
                "X-Kindle-Version": res.version,
                "X-Kindle-Todo-Map": ";".join(",".join(map(str, (a[5:], *xy))) for a, *xy in boxes if a.startswith("todo:")),
                "X-Kindle-Touch-Map": ";".join(",".join(map(str, b)) for b in boxes),
                "X-Kindle-Frame": res.etag,
                "X-Kindle-Next": f"{res.wait:.1f}",
                "X-Kindle-Flash": "1" if res.flash else "0",
                "X-Kindle-Flash-Every": str(cfg["flash_every"]),
                "X-Kindle-Light": "off" if res.light_off else "on",
                "X-Kindle-Brightness": res.light,
                "X-Kindle-Link": app.director.server_url,
                "X-Kindle-Plugin": plugin_version(),
                "X-Kindle-Theme": cfg["theme"],
                "X-Kindle-Mode": cfg["mode"],
                "X-Kindle-Pin": app.director.devices[self.arg("dev")].pin or "" if self.arg("dev") in app.director.devices else "",
            }
            if res.dirty is not None:
                headers["X-Kindle-Dirty"] = ";".join(",".join(map(str, r)) for r in res.dirty) or "none"
            return headers

        def preview(self, screen: str, orient: str) -> None:
            cfg = app.store.get()
            now = local_now(cfg)
            if screen not in renderer.SCREENS:
                screen = cfg["mode"] if cfg["mode"] in VALID_SCREENS else app.director.ring(cfg, now, cfg["mode"])[0]
            if self.arg("clock") in VALID_CLOCK_STYLES:
                cfg["clock_style"] = self.arg("clock")
            dark = {"1": True, "0": False}.get(self.arg("dark"))
            page, shot = (int(self.arg(k)) if re.fullmatch(r"-?\d{1,6}", self.arg(k)) else 0 for k in ("page", "photo"))
            img, meta, _ = app.director.compose(screen, cfg, now, "landscape" if orient == "landscape" else "portrait", page, shot,
                                                {"ring": app.director.ring(cfg, now, cfg["mode"])}, dark)
            width = self.arg("w")
            if width.isdigit() and 40 <= int(width) < img.width:
                img = img.convert("L").resize((int(width), round(img.height * int(width) / img.width)), Image.Resampling.LANCZOS)
            self.send(renderer.encode_png(img), "image/png", headers={"X-Kindle-Screen": screen, "X-Kindle-Pages": str(meta["pages"])})

        def view(self) -> None:
            """For Kindle's own browser, which is an ancient WebKit: plain HTML, no scripts."""
            land = self.arg("orient") == "landscape"
            w, h = (1448, 1072) if land else (1072, 1448)
            cfg = app.store.get()
            dev = f"view-{self.client_address[0]}"
            src = f"/frame.png?dev={urllib.parse.quote(dev)}&amp;nav=tick&amp;orient={'landscape' if land else 'portrait'}&amp;t={int(time.time())}"
            if app.token:
                src += f"&amp;token={urllib.parse.quote(app.token)}"
            page = (f'<!DOCTYPE html><html><head><meta charset="utf-8"><meta http-equiv="refresh" content="{max(30, cfg["refresh_seconds"])}">'
                    f'<meta name="viewport" content="width={w}, initial-scale=1, user-scalable=no"><title>Kindle Dash</title>'
                    f'<style>html,body{{margin:0;padding:0;background:#fff;overflow:hidden}}img{{display:block;width:{w}px;height:{h}px;border:0}}</style></head>'
                    f'<body><img src="{src}" alt="Kindle Dash" width="{w}" height="{h}"></body></html>')
            self.send(page.encode(), "text/html; charset=utf-8")

        def qr(self) -> None:
            text = self.arg("text") or f"{app.director.server_url}/#today"
            try:
                grid = qr.matrix(text)
            except ValueError:
                raise ApiError(400, "That text is too long for a QR code") from None
            n = len(grid)
            img = Image.new("L", (n + 8, n + 8), 255)
            for y, row in enumerate(grid):
                for x, dark in enumerate(row):
                    if dark:
                        img.putpixel((x + 4, y + 4), 0)
            buf = io.BytesIO()
            img.resize((img.width * 8, img.height * 8), Image.Resampling.NEAREST).save(buf, "PNG")
            self.send(buf.getvalue(), "image/png")

        def photo(self, raw_name: str) -> None:
            target = self.photo_path(raw_name)
            width = self.arg("w")
            if width.isdigit():
                with Image.open(target) as img:
                    img.draft("RGB", (int(width) * 2, int(width) * 2))
                    img = ImageOps.exif_transpose(img).convert("RGB")
                    img.thumbnail((max(40, min(1200, int(width))),) * 2)
                    buf = io.BytesIO()
                    img.save(buf, "JPEG", quality=82)
                self.send(buf.getvalue(), "image/jpeg", cache="max-age=3600")
                return
            self.send(target.read_bytes(), mimetypes.guess_type(target.name)[0] or "application/octet-stream")

        def photo_path(self, raw_name: str) -> Path:
            name = Path(urllib.parse.unquote(raw_name)).name
            target = PHOTOS_DIR / name
            if not name or name.startswith(".") or target.suffix.lower() not in IMAGE_EXTS or not target.is_file():
                raise ApiError(404, "No such photo")
            return target

        # --- writes -----------------------------------------------------------------------------
        def done(self, obj: dict[str, Any] | None = None, status: int = 200) -> None:
            self.json({"ok": True, "version": app.director.bump(), **(obj or {})}, status)

        def route_POST(self, path: str) -> None:
            d, store = app.director, app.store
            if path == "/login" and app.token:
                self.login()
                return
            if path == "/api/touch":
                self.body()
                self.frame(app.act(self.arg("action")) or "stay")
                return
            if path == "/api/upload":
                self.upload()
                return
            body = self.payload()
            parts = path.split("/")[2:]  # /api/<parts…>
            if path == "/api/config":
                if self.limited and set(body) - KINDLE_SETTINGS:
                    raise ApiError(403, "A Kindle cannot change that")
                if body.get("only_my_devices") is True and not app.locked and not self.trusted():
                    raise ApiError(409, "That would lock you out. Open this page on the computer itself, or through Tailscale, and turn it on there")
                self.json(app.update_config(body))
            elif path == "/api/pair":
                d.pair_until = time.time() + PAIRING
                self.done()
            elif path == "/api/push":
                screen = body.get("screen") or None
                if screen and screen not in VALID_SCREENS:
                    raise ApiError(400, "No such screen")
                count = d.push(screen, body.get("device") or None)
                self.json({"ok": True, "devices": count, "version": d.version})
            elif path == "/api/action":
                app.act(str(body.get("action") or ""))
                self.done()
            elif path == "/api/todos":
                self.done({"todo": app.add_todo(body)}, 201)
            elif path == "/api/todos/clear-done":
                self.done({"removed": store.clear_done()})
            elif len(parts) == 3 and parts[0] == "todos" and parts[2] == "toggle":
                todo = store.toggle_todo(parts[1])
                if not todo:
                    raise ApiError(404, "That task no longer exists")
                self.done({"todo": todo})
            elif len(parts) == 3 and parts[0] == "habits" and parts[2] == "toggle":
                day = str(body.get("day") or local_now(store.get()).date())
                try:
                    date.fromisoformat(day)
                except ValueError:
                    raise ApiError(400, "Bad date") from None
                habit = store.toggle_habit(parts[1], day)
                if not habit:
                    raise ApiError(404, "That habit no longer exists")
                self.done({"habit": habit})
            elif len(parts) == 2 and parts[0] == "items" and parts[1] in ITEM_KINDS:
                self.done({"item": app.add_item(parts[1], body)}, 201)
            elif len(parts) == 2 and parts[0] == "devices":
                known = d.devices.get(parts[1])
                if not known:
                    raise ApiError(404, "That Kindle is not known")
                if "name" in body:
                    known.name = str(body["name"]).strip()[:40]
                    d.save(force=True)
                if "orientation" in body and not d.set_orientation(parts[1], str(body["orientation"])):
                    raise ApiError(400, "Orientation must be portrait or landscape")
                if "light" in body:
                    level = body["light"]
                    if isinstance(level, bool) or not isinstance(level, int) or not 0 <= level <= 100:
                        raise ApiError(400, "Brightness goes from 0 to 100")
                    d.set_light(parts[1], level)
                self.done()
            elif path == "/api/refresh":
                app.hub.refresh_all()
                self.done()
            else:
                raise ApiError(404, "Not found")

        def upload(self) -> None:
            ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if ctype == "application/json" or not ctype:
                body = self.payload(MAX_UPLOAD)
                name, data = str(body.get("filename") or "photo.jpg"), str(body.get("data") or "")
                try:
                    raw = base64.b64decode(data.split(",", 1)[1] if data.startswith("data:") and "," in data else data, validate=True)
                except (binascii.Error, ValueError):
                    raise ApiError(400, "The image data is damaged") from None
            else:
                name, raw = self.arg("name", "photo.jpg"), self.body(MAX_UPLOAD)
            if not raw:
                raise ApiError(400, "The file is empty")
            self.done({"filename": save_photo(raw, name)}, 201)

        def route_PATCH(self, path: str) -> None:
            body, parts = self.payload(), path.split("/")[2:]
            if len(parts) == 2 and parts[0] == "todos":
                kind, item_id = "todos", parts[1]
            elif len(parts) == 3 and parts[0] == "items" and parts[1] in ITEM_KINDS:
                kind, item_id = parts[1], parts[2]
            elif len(parts) == 2 and parts[0] == "photos":
                name = self.photo_path(parts[1]).name
                captions = app.store.get()["photo_caption_text"]
                captions[name] = str(body.get("caption") or "")
                app.store.update({"photo_caption_text": captions})
                self.done()
                return
            else:
                raise ApiError(404, "Not found")
            item = app.store.update_item(kind, item_id, body)
            if not item:
                raise ApiError(404, "That item no longer exists")
            if kind == "calendars":
                item.pop("url", None)
            self.done({"todo" if kind == "todos" else "item": item})

        def route_DELETE(self, path: str) -> None:
            parts = path.split("/")[2:]
            if len(parts) == 2 and parts[0] == "todos":
                ok = app.store.delete_todo(parts[1])
            elif len(parts) == 3 and parts[0] == "items" and parts[1] in ITEM_KINDS:
                ok = app.store.delete_item(parts[1], parts[2])
            elif len(parts) == 2 and parts[0] == "devices":
                ok = app.director.forget(parts[1])
            elif len(parts) == 2 and parts[0] == "photos":
                target = self.photo_path(parts[1])
                target.unlink()
                captions = app.store.get()["photo_caption_text"]
                if captions.pop(target.name, None) is not None:
                    app.store.update({"photo_caption_text": captions})
                ok = True
            else:
                raise ApiError(404, "Not found")
            if not ok:
                raise ApiError(404, "That item no longer exists")
            self.done()

    return Handler


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = os.name != "nt"  # on Windows this would let two servers share one port
    request_queue_size = 64

    def handle_error(self, request: Any, client_address: Any) -> None:
        pass  # a client that hung up mid-request is not worth a stack trace


def serve(app: App, host: str, port: int) -> Server:
    server = Server((host, port), make_handler(app))
    app.port = server.server_address[1]
    app.refresh_url()
    threading.Thread(target=app.background, daemon=True, name="warm").start()
    return server


def already_running(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=3) as r:
            return json.load(r).get("app") == "kindle-dash"
    except (OSError, ValueError):
        return False


def keep_unpacked(folder: Path, stop: threading.Event, every: float = 3600) -> None:
    """The one-file app unpacks to the system's temporary folder, where files unused for days are deleted. Keep ours in use."""
    while True:
        for path in folder.rglob("*"):
            with contextlib.suppress(OSError):
                os.utime(path)
        if stop.wait(every):
            return


def main() -> None:
    host, port = os.environ.get("HOST", "0.0.0.0"), int(os.environ.get("PORT", "8080"))
    browser = PACKAGED and os.environ.get("KD_NO_BROWSER") != "1"
    if PACKAGED and already_running(port):
        print(f"Kindle Dash is already running: http://localhost:{port}/")
        if browser:
            webbrowser.open(f"http://localhost:{port}/")
        return
    app = App()
    try:
        server = serve(app, host, port)
    except OSError as exc:
        problem = f"Cannot listen on port {port}: {exc.strerror}. Is Kindle Dash already running? Set PORT=8081 to use another port."
        if browser and sys.stdin and sys.stdin.isatty():  # started with a double click: keep the window open long enough to read
            input(problem + "\nPress Enter to close.")
        raise SystemExit(problem) from None

    def stop(*_: Any) -> None:
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    print(f"Kindle Dash {VERSION}")
    print(f"  On this computer : http://localhost:{app.port}/")
    print(f"  From your phone  : {app.director.server_url}/", flush=True)
    if PACKAGED:
        threading.Thread(target=keep_unpacked, args=(BASE_DIR, threading.Event()), daemon=True).start()
        print(f"  Your settings    : {app.store.path.parent}")
        print("Keep this window open. Close it to stop Kindle Dash.", flush=True)
    if browser:
        webbrowser.open(f"http://localhost:{app.port}/")
    if app.token and len(app.token) < 16:
        print("  KD_TOKEN is short. If this server is on the internet, use at least 16 characters: openssl rand -hex 24", flush=True)
    server.serve_forever()
    app.stop()
    server.server_close()


if __name__ == "__main__":
    main()
