"""Decides what each Kindle shows, and when it should look again.

The server owns all of this state so the plugin can stay simple: it asks for a frame, shows it, and
comes back after `next` seconds or when the version changes. Each device rotates independently.

What wins, highest first: quiet hours, a manual choice still on hold, a running focus timer, a pin
made on the Kindle, the mode set in the web admin.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops

import photo as photos
import renderer
from storage import CACHE_DIR, VALID_SCREENS, ConfigStore, in_window, local_now, write_atomic

HOLD = 120          # seconds a manual choice stays before the schedule resumes
AWAKE = 300         # seconds a tap keeps the screen awake during quiet hours
MAX_WAIT = 600      # a device checks in at least this often
MAX_DEVICES = 20
PAIRING = 600       # seconds "Add a Kindle" stays open
_DEV_ID = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
_KEPT = ("name", "ip", "plugin", "battery", "charging", "orientation", "last_seen", "screen", "page", "photo", "pin",
         "light", "light_set", "light_at", "key", "paired")


@dataclass
class Device:
    id: str
    name: str = ""
    ip: str = ""
    plugin: str = ""
    battery: int | None = None
    charging: bool = False
    orientation: str = ""
    last_seen: float = 0.0
    screen: str = ""
    page: int = 0
    photo: int = 0
    story: int = 0
    pin: str | None = None          # "auto", "smart" or a screen, chosen on the Kindle; None follows the web admin
    light: int | None = None        # front light in percent, as the Kindle last reported it
    light_set: int = 0              # the level asked for with the slider in the web admin,
    light_at: float = 0.0           # and when; 0 = not in force
    key: str = ""                   # SHA-256 of this Kindle's own access key
    paired: bool = False            # it has used that key at least once
    since: float = 0.0              # when the current screen (or photo) appeared
    hold_until: float = 0.0
    awake_until: float = 0.0
    resume: str = ""                # what was showing before quiet hours
    flash: bool = False             # ask for one full refresh with the next frame
    etag: str = ""
    image: Image.Image | None = None
    dark: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)


@dataclass
class Result:
    image: Image.Image
    meta: dict[str, Any]
    etag: str
    version: str
    wait: float
    dirty: list[tuple[int, int, int, int]] | None  # None = everything
    flash: bool
    light_off: bool
    light: str = "back=back"
    _png: bytes | None = None

    def png(self) -> bytes:
        if self._png is None:
            self._png = renderer.encode_png(self.image)
        return self._png


def dirty_rects(old: Image.Image, new: Image.Image, limit: int = 4) -> list[tuple[int, int, int, int]] | None:
    """Changed areas as (x, y, w, h). None when most of the screen changed, [] when nothing did."""
    if old.size != new.size:
        return None
    diff = ImageChops.difference(old.convert("L"), new.convert("L"))
    box = diff.getbbox()
    if not box:
        return []
    w, h = new.size
    bands: list[list[int]] = []
    step = 16
    for y in range(box[1] // step * step, box[3], step):
        b = diff.crop((0, y, w, min(h, y + step))).getbbox()
        if not b:
            continue
        if bands and y - bands[-1][3] <= 32:
            last = bands[-1]
            last[0], last[2], last[3] = min(last[0], b[0]), max(last[2], b[2]), min(h, y + step)
        else:
            bands.append([b[0], y, b[2], min(h, y + step)])
    while len(bands) > limit:  # join the pair with the smallest gap
        i = min(range(len(bands) - 1), key=lambda k: bands[k + 1][1] - bands[k][3])
        a, b2 = bands[i], bands.pop(i + 1)
        bands[i] = [min(a[0], b2[0]), a[1], max(a[2], b2[2]), b2[3]]
    out = []
    for x1, y1, x2, y2 in bands:  # e-ink controllers want 8-pixel alignment
        x1, x2 = x1 // 8 * 8, min(w, (x2 + 7) // 8 * 8)
        out.append((x1, y1, x2 - x1, y2 - y1))
    if sum(r[2] * r[3] for r in out) > 0.6 * w * h:
        return None
    return out


class Director:
    def __init__(self, store: ConfigStore, hub: Any, state_path: Path | None = None) -> None:
        self.store, self.hub = store, hub
        self.path = state_path or CACHE_DIR / "state.json"
        self.lock = threading.RLock()
        self.cond = threading.Condition(self.lock)
        self.boot = f"{int(time.time()):x}"
        self.counter = 1
        self.server_id = uuid.uuid4().hex[:12]
        self.server_url = ""
        self.devices: dict[str, Device] = {}
        self.focus: dict[str, Any] = {"phase": "work", "running": False, "remaining": 0.0, "ends_at": 0.0, "round": 1, "fresh": True}
        self.pair_until = 0.0
        self._saved_at = 0.0
        self._load()

    # --- persistence -----------------------------------------------------------------
    def _load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            self.server_id = str(raw.get("server_id") or self.server_id)
            for key, row in (raw.get("devices") or {}).items():
                if _DEV_ID.match(key):
                    self.devices[key] = Device(id=key, since=time.time(), **{k: row[k] for k in _KEPT if k in row})
            saved = raw.get("focus") or {}
            if saved.keys() == self.focus.keys() and saved["phase"] in ("work", "break", "long"):
                self.focus = saved
        except (OSError, ValueError, TypeError, AttributeError):
            pass

    def save(self, force: bool = False) -> None:
        with self.lock:
            if not force and time.time() - self._saved_at < 60:
                return
            self._saved_at = time.time()
            cutoff = time.time() - 30 * 86400
            for key in [d.id for d in sorted(self.devices.values(), key=lambda d: -d.last_seen)][MAX_DEVICES:]:
                del self.devices[key]
            self.devices = {k: d for k, d in self.devices.items() if d.last_seen > cutoff}
            text = json.dumps({"server_id": self.server_id, "focus": self.focus,
                               "devices": {k: {f: getattr(d, f) for f in _KEPT} for k, d in self.devices.items()}}, indent=1)
        try:
            write_atomic(self.path, text)
        except OSError:
            pass

    # --- change notification -------------------------------------------------------------
    @property
    def version(self) -> str:
        return f"{self.boot}.{self.counter}"

    def bump(self) -> str:
        with self.cond:
            self.counter += 1
            self.cond.notify_all()
            return self.version

    def wait(self, since: str, timeout: float) -> str:
        """Block until the version differs from `since`, or the timeout passes."""
        with self.cond:
            self.cond.wait_for(lambda: self.version != since, timeout=max(0.0, min(55.0, timeout)))
            return self.version

    # --- devices ---------------------------------------------------------------------------
    def device(self, dev_id: str) -> Device:
        if not _DEV_ID.match(dev_id):
            raise ValueError("bad device id")
        with self.lock:
            if dev_id not in self.devices:
                self.devices[dev_id] = Device(id=dev_id, last_seen=time.time())
            return self.devices[dev_id]

    def seen(self, d: Device, ip: str = "", battery: int | None = None, charging: bool | None = None, plugin: str = "", light: int | None = None) -> None:
        d.last_seen, d.ip = time.time(), ip or d.ip
        if battery is not None:
            d.battery = max(0, min(100, battery))
        if charging is not None:
            d.charging = charging
        if plugin:
            d.plugin = plugin[:24]
        if light is not None and time.time() - d.light_at > 5:  # a report sent before the slider moved is out of date
            d.light = max(0, min(100, light))
        self.save()

    def list_devices(self) -> list[dict[str, Any]]:
        with self.lock:
            now = time.time()
            rows = [{"id": d.id, "name": d.name, "ip": d.ip, "plugin": d.plugin, "battery": d.battery, "charging": d.charging,
                     "orientation": d.orientation or "portrait", "last_seen": d.last_seen, "online": now - d.last_seen < MAX_WAIT + 60,
                     "screen": d.screen, "pin": d.pin, "etag": d.etag, "light": d.light, "paired": d.paired} for d in self.devices.values() if d.last_seen]
        return sorted(rows, key=lambda r: -r["last_seen"])

    def forget(self, dev_id: str) -> bool:
        with self.lock:
            gone = self.devices.pop(dev_id, None) is not None
        self.save(force=True)
        return gone

    # --- pairing -----------------------------------------------------------------------------
    def grant(self, dev_id: str) -> str:
        """A new access key for a Kindle. Only its hash is kept."""
        key = secrets.token_urlsafe(24)
        with self.lock:
            d = self.device(dev_id)
            d.key, d.paired = hashlib.sha256(key.encode()).hexdigest(), False
        self.save(force=True)
        return key

    def by_key(self, key: str) -> Device | None:
        digest = hashlib.sha256(key.encode()).hexdigest()
        with self.lock:
            found = next((d for d in self.devices.values() if d.key and secrets.compare_digest(d.key, digest)), None)
            first = found is not None and not found.paired
            if first:
                found.paired, self.pair_until = True, 0.0
        if first:
            self.save(force=True)
            self.bump()
        return found

    def awaiting(self, ip: str, dev_id: str = "") -> bool:
        """A Kindle that was already in use here but has not collected its key yet, at its usual address."""
        with self.lock:
            return any(not d.paired and d.ip == ip and dev_id in ("", d.id) and not d.id.startswith(("ip-", "view-")) for d in self.devices.values())

    # --- what to show ------------------------------------------------------------------------
    @staticmethod
    def ring(cfg: dict[str, Any], now: datetime, mode: str) -> list[str]:
        """The rotation in force right now, without screens that have nothing to say."""
        screens = cfg["playlist"]
        if mode == "smart":
            cur = f"{now:%H:%M}"
            parts = cfg["dayparts"]
            screens = next((p["screens"] for p in reversed(parts) if p["start"] <= cur), parts[-1]["screens"])
        if cfg["skip_empty"]:
            screens = [s for s in screens if not renderer.is_empty(s, cfg)] or screens
        return screens

    @staticmethod
    def dwell(cfg: dict[str, Any], screen: str) -> int:
        return cfg["durations"].get(screen, cfg["refresh_seconds"])

    @staticmethod
    def quiet(cfg: dict[str, Any], now: datetime) -> bool:
        return cfg["quiet_enabled"] and in_window(now, cfg["quiet_start"], cfg["quiet_end"])

    @staticmethod
    def turns(cfg: dict[str, Any], screen: str) -> bool:
        """Screens that bring something new by themselves when their time is up."""
        return screen == "photo" or screen == "news" and cfg["news_layout"] == "single"

    @staticmethod
    def _turn(d: Device) -> None:
        if d.screen == "photo":
            d.photo += 1
        else:
            d.page += 1

    def _show(self, d: Device, screen: str, ts: float) -> None:
        if screen != d.screen:
            if screen == "photo" and d.etag:
                d.photo += 1  # every visit brings the next photo
            if d.screen == "news":
                d.story = d.page + 1
            d.page = d.story if screen == "news" and self.store.get()["news_layout"] == "single" else 0  # and the next story
        d.screen, d.since = screen, ts

    def advance(self, d: Device, nav: str, cfg: dict[str, Any], now: datetime) -> None:
        """Apply one navigation request to a device."""
        ts = now.timestamp()
        verb, _, arg = nav.partition(":")
        manual = verb not in ("tick", "stay")
        mode = d.pin or cfg["mode"]
        ring = self.ring(cfg, now, "smart" if mode == "smart" else "auto")

        web_wins = cfg["who_wins"] == "web"
        if d.pin and web_wins or d.pin in VALID_SCREENS and renderer.is_empty(d.pin, cfg):
            d.pin, mode = None, cfg["mode"]  # never get stuck on a screen with nothing to show
            ring = self.ring(cfg, now, "smart" if mode == "smart" else "auto")
        if verb == "pin" and arg in VALID_SCREENS and (web_wins or renderer.is_empty(arg, cfg)):
            verb = "goto"  # a look, not a stay
        elif verb == "auto" and web_wins:
            verb = "follow"

        if self.quiet(cfg, now):
            if manual:
                waking = d.screen == "sleep"
                d.awake_until = ts + AWAKE
                if waking and verb != "goto" and verb != "pin":
                    self._show(d, d.resume or ring[0], ts)  # the first tap only wakes the screen
                    d.hold_until = ts + AWAKE
                    return
            elif ts >= d.awake_until and verb == "tick" or d.screen == "sleep" and ts >= d.awake_until:
                if d.screen != "sleep":
                    d.resume = d.screen
                    self._show(d, "sleep", ts)
                return
        elif d.screen == "sleep":
            self._show(d, d.resume or ring[0], ts)
            d.hold_until = 0.0

        if verb == "auto":
            d.pin = None if cfg["mode"] in ("auto", "smart") else "auto"
            d.hold_until = 0.0
            self._show(d, d.screen if d.screen in ring else ring[0], ts)
            return
        if verb == "follow":
            d.pin, d.hold_until = None, 0.0
            mode = cfg["mode"]
            verb = "tick"
        if verb in ("goto", "pin") and arg in VALID_SCREENS:
            self._show(d, arg, ts)
            if arg == "news":
                d.page = 0  # asked for by hand: start with the latest
            d.pin = arg if verb == "pin" else d.pin
            d.hold_until = 0.0 if verb == "pin" else ts + max(HOLD, self.dwell(cfg, arg))
            return
        if verb in ("next", "prev"):
            step = 1 if verb == "next" else -1
            i = ring.index(d.screen) + step if d.screen in ring else (0 if step > 0 else -1)
            self._show(d, ring[i % len(ring)], ts)
            d.hold_until = ts + max(HOLD, self.dwell(cfg, d.screen))
            return
        if verb in ("up", "down"):
            step = 1 if verb == "down" else -1
            if d.screen == "photo":
                d.photo += step
            else:
                d.page += step
            d.since = ts
            d.hold_until = max(d.hold_until, ts + max(HOLD, self.dwell(cfg, d.screen)))
            return
        if verb == "stay" and d.screen:
            # Data or settings changed. Do not move, unless the new settings put something else here.
            if ts < d.hold_until or mode in ("auto", "smart") and d.screen in ring:
                return

        # tick
        if ts < d.hold_until and d.screen:
            return
        if self.focus["running"]:
            if d.screen != "focus":
                self._show(d, "focus", ts)
            return
        due = ts - d.since >= self.dwell(cfg, d.screen) - 1.5
        if mode in VALID_SCREENS:
            if d.screen != mode:
                self._show(d, mode, ts)
            elif self.turns(cfg, mode) and due:
                self._turn(d)
                d.since = ts
        elif d.screen not in ring:
            self._show(d, ring[0], ts)
        elif due and verb == "tick":
            nxt = ring[(ring.index(d.screen) + 1) % len(ring)]
            if nxt == d.screen and self.turns(cfg, nxt):
                self._turn(d)
            self._show(d, nxt, ts)

    def push(self, screen: str | None, dev_id: str | None = None, minutes: int = 10) -> int:
        """Show something on the Kindles right now. Returns how many devices will get it."""
        cfg = self.store.get()
        now = local_now(cfg)
        with self.lock:
            targets = [d for d in self.devices.values() if dev_id in (None, "", d.id)]
            for d in targets:
                if screen:
                    if cfg["who_wins"] != "kindle":
                        d.pin = None
                    self._show(d, screen, now.timestamp())
                    d.hold_until = now.timestamp() + minutes * 60
                if self.quiet(cfg, now):
                    d.awake_until = now.timestamp() + minutes * 60
                d.flash = True
        self.bump()
        return len(targets)

    def follow_web(self, dev_id: str | None = None) -> None:
        """The web admin said what to show: that is the latest instruction, so drop pins and holds."""
        with self.lock:
            for d in self.devices.values():
                if dev_id in (None, d.id):
                    d.pin, d.hold_until = None, 0.0
        self.save(force=True)

    def set_orientation(self, dev_id: str, orientation: str) -> bool:
        with self.lock:
            d = self.devices.get(dev_id)
            if not d or orientation not in ("portrait", "landscape"):
                return False
            d.orientation = orientation
        self.save(force=True)
        self.bump()
        return True

    # --- front light ------------------------------------------------------------------------------
    def set_light(self, dev_id: str, level: int) -> bool:
        with self.lock:
            d = self.devices.get(dev_id)
            if not d:
                return False
            d.light = d.light_set = max(0, min(100, level))
            d.light_at = time.time()
        self.save(force=True)
        return True

    def follow_light_schedule(self) -> None:
        """The schedule was edited: that is the latest instruction, so drop levels set with the slider."""
        with self.lock:
            for d in self.devices.values():
                d.light_at = 0.0

    @staticmethod
    def _light_rows(cfg: dict[str, Any]) -> list[dict[str, Any]]:
        return [r for r in cfg["light_schedule"] if r["on"] and r["start"] != r["end"]]

    def light_order(self, d: Device, cfg: dict[str, Any], now: datetime) -> str:
        """The front light instruction in force, as `key=percent`, or `back=back` to undo the schedule.

        The Kindle obeys each key once, so a level set by hand on the Kindle lasts until the next instruction.
        The slider and the schedule outrank each other by time: whichever spoke last.
        """
        ts, rows = now.timestamp(), self._light_rows(cfg)
        if d.light_at and all(ts - _since(now, r[edge]) <= d.light_at for r in rows for edge in ("start", "end")):
            return f"set-{int(d.light_at * 10)}={d.light_set}"
        active = [r for r in rows if in_window(now, r["start"], r["end"])]
        if not active:
            return "back=back"
        row = min(active, key=lambda r: _since(now, r["start"]))
        began = now - timedelta(seconds=_since(now, row["start"]))
        return f"on-{began:%Y%m%d%H%M}-{row['level']}={row['level']}"

    # --- focus timer ----------------------------------------------------------------------------
    @staticmethod
    def _length(cfg: dict[str, Any], phase: str) -> int:
        return cfg[{"work": "focus_work", "break": "focus_break", "long": "focus_long_break"}[phase]] * 60

    def _next_phase(self, cfg: dict[str, Any], start: float | None) -> None:
        """Move on to the next phase. Breaks start by themselves; work waits for a tap."""
        st = self.focus
        if st["phase"] == "work":
            st["phase"] = "long" if st["round"] >= cfg["focus_rounds"] else "break"
        else:
            st["round"] = 1 if st["phase"] == "long" else st["round"] + 1
            st["phase"] = "work"
        st["running"] = start is not None and st["phase"] != "work"
        st["fresh"] = True
        if st["running"]:
            st["fresh"] = False
            st["ends_at"] = start + self._length(cfg, st["phase"])

    def focus_view(self, cfg: dict[str, Any], ts: float) -> dict[str, Any]:
        """Current timer, rolling over any phase that has ended."""
        with self.lock:
            st = self.focus
            changed = False
            while st["running"] and ts >= st["ends_at"]:
                self._next_phase(cfg, st["ends_at"])
                changed = True
            if changed:
                for d in self.devices.values():
                    d.flash = True  # a full flash is the only 'bell' an e-reader has
                    if not st["running"]:
                        d.hold_until = max(d.hold_until, ts + 600) if d.screen == "focus" else d.hold_until
                self.save(force=True)
            total = self._length(cfg, st["phase"])
            left = st["ends_at"] - ts if st["running"] else total if st["fresh"] else st["remaining"]
            return {"phase": st["phase"], "running": st["running"], "remaining": max(0, round(left)), "total": total, "round": st["round"], "ends_at": st["ends_at"]}

    def focus_action(self, action: str, cfg: dict[str, Any], ts: float) -> bool:
        with self.lock:
            view, st = self.focus_view(cfg, ts), self.focus
            if action == "toggle":
                if st["running"]:
                    st["running"], st["fresh"], st["remaining"] = False, False, float(view["remaining"])
                else:
                    st["running"], st["fresh"], st["ends_at"] = True, False, ts + view["remaining"]
            elif action == "reset":
                st.update(phase="work", running=False, fresh=True, round=1)
            elif action == "skip":
                self._next_phase(cfg, ts if st["running"] else None)
            else:
                return False
            for d in self.devices.values():
                if d.screen == "focus":
                    d.hold_until = ts + 600
        self.save(force=True)
        return True

    # --- theme -------------------------------------------------------------------------------------
    @staticmethod
    def is_dark(cfg: dict[str, Any], now: datetime, weather: dict[str, Any] | None) -> bool:
        theme = cfg["theme"]
        if theme == "schedule":
            return in_window(now, cfg["dark_start"], cfg["dark_end"])
        if theme == "sunset":
            days = renderer.upcoming_days(weather or {}, now)
            rise, fall = (days[0]["sunrise"], days[0]["sunset"]) if days and days[0]["sunrise"] and days[0]["sunset"] else ("06:30", "18:30")
            return not in_window(now, rise, fall)
        return theme == "dark"

    # --- frames ---------------------------------------------------------------------------------------
    def compose(self, screen: str, cfg: dict[str, Any], now: datetime, orientation: str, page: int = 0, photo_index: int = 0,
                device: dict[str, Any] | None = None, dark: bool | None = None, timeout: float = 3.5) -> tuple[Image.Image, dict[str, Any], bool]:
        need = renderer.screen_needs(screen, cfg)
        if cfg["theme"] == "sunset":
            need = need | {"weather"}
        data = self.hub.collect(need, cfg, timeout)
        pool = self.hub.photos(cfg) if screen == "photo" else []
        pick = pool[photo_index % len(pool)] if pool else None
        if dark is None:
            dark = self.is_dark(cfg, now, data.get("weather"))
        img, meta = renderer.render(screen, cfg, data, now, orientation=orientation, dark=dark, page=page, device=device,
                                    focus=self.focus_view(cfg, now.timestamp()), photo=pick, server_url=self.server_url)
        if len(pool) > 1:
            following = pool[(photo_index + 1) % len(pool)]
            threading.Thread(target=photos.CACHE.get, daemon=True, args=(Path(following["path"]), *img.size, cfg["photo_tone"], cfg["photo_fit"], cfg["photo_dither"])).start()
        return img, meta, dark

    def _wait_for(self, d: Device, cfg: dict[str, Any], now: datetime, meta: dict[str, Any]) -> float:
        """Seconds until this device's screen could next look different."""
        ts = now.timestamp()
        light = [_until(now, r[edge]) for r in self._light_rows(cfg) for edge in ("start", "end")]
        waits = [float(MAX_WAIT), *light]
        if meta["next_change"]:
            waits.append(meta["next_change"] - now.microsecond / 1e6)
        if self.quiet(cfg, now):
            waits.append(_until(now, cfg["quiet_end"]))
            if d.screen == "sleep":
                return max(5.0, min(1800.0, waits[-1], *light)) + 0.3
            waits.append(d.awake_until - ts)
        elif cfg["quiet_enabled"]:
            waits.append(_until(now, cfg["quiet_start"]))
        mode = d.pin or cfg["mode"]
        rotating = mode not in VALID_SCREENS and len(self.ring(cfg, now, mode)) > 1
        leaving = rotating or mode in VALID_SCREENS and d.screen != mode
        if d.hold_until > ts:
            if leaving:
                waits.append(d.hold_until - ts)
        elif rotating or self.turns(cfg, d.screen):
            waits.append(d.since + self.dwell(cfg, d.screen) - ts)
        if cfg["theme"] == "schedule":
            waits += [_until(now, cfg["dark_start"]), _until(now, cfg["dark_end"])]
        return max(3.0, min(waits)) + 0.3

    def frame(self, dev_id: str, nav: str = "tick", *, orient: str = "", have: str = "", legacy_screen: str = "", now: datetime | None = None) -> Result:
        """Advance a device and draw its next frame."""
        version = self.version  # read first: a change during rendering must trigger another fetch
        d = self.device(dev_id)
        with d.lock:
            cfg = self.store.get()
            now = now or local_now(cfg)
            with self.lock:
                self.focus_view(cfg, now.timestamp())
                verb, _, arg = nav.partition(":")
                if verb == "rotate" and arg in ("portrait", "landscape"):
                    d.orientation, nav = arg, "stay"
                    d.flash = True
                elif not d.orientation or legacy_screen or dev_id.startswith("ip-"):
                    d.orientation = orient if orient in ("portrait", "landscape") else d.orientation or "portrait"
                before, was_dark, pin = d.screen, d.dark, d.pin
                if legacy_screen in VALID_SCREENS:
                    self._show(d, legacy_screen, now.timestamp())
                else:
                    self.advance(d, nav, cfg, now)
                screen, page, photo_index, orientation = d.screen, d.page, d.photo, d.orientation
            mode = d.pin or cfg["mode"]
            info = {"battery": d.battery, "charging": d.charging, "ring": self.ring(cfg, now, mode)}
            img, meta, dark = self.compose(screen, cfg, now, orientation, page, photo_index, info)
            etag = hashlib.sha1(img.tobytes() + f"{img.size}".encode()).hexdigest()[:16]
            dirty = dirty_rects(d.image, img) if d.image is not None and have and have == d.etag else None
            jump = before and screen != before and "photo" in (screen, before) or before and dark != was_dark
            flash = d.flash or bool(jump)
            d.flash = False
            d.page, d.dark, d.etag, d.image = meta["page"] if meta["pages"] > 1 else page, dark, etag, img
            if d.pin != pin:
                self.save(force=True)
            return Result(img, meta, etag, version, self._wait_for(d, cfg, now, meta), dirty, flash,
                          screen == "sleep" and cfg["quiet_light_off"], self.light_order(d, cfg, now))

    def mirror(self, dev_id: str) -> Image.Image | None:
        """What a device is showing, without disturbing it."""
        with self.lock:
            d = self.devices.get(dev_id)
        if not d:
            return None
        if d.image is None and d.screen:
            cfg = self.store.get()
            return self.compose(d.screen, cfg, local_now(cfg), d.orientation or "portrait", d.page, d.photo, {"battery": d.battery, "charging": d.charging})[0]
        return d.image

    def warm(self) -> None:
        """Keep the data behind the current rotation fresh so frames never wait on the network."""
        cfg = self.store.get()
        with self.lock:
            modes = {d.pin or cfg["mode"] for d in self.devices.values() if time.time() - d.last_seen < MAX_WAIT * 2} or {cfg["mode"]}
        now = local_now(cfg)
        screens = {s for m in modes for s in ([m] if m in VALID_SCREENS else self.ring(cfg, now, m))}
        need = set().union(*(renderer.screen_needs(s, cfg) for s in screens)) | ({"weather"} if cfg["theme"] == "sunset" else set())
        self.hub.collect(need, cfg, 0)


def _until(now: datetime, hhmm: str) -> float:
    target = now.replace(hour=int(hhmm[:2]), minute=int(hhmm[3:]), second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return (target - now).total_seconds()


def _since(now: datetime, hhmm: str) -> float:
    """Seconds since the clock last read `hhmm`: 0 at that very moment."""
    return 86400 - _until(now, hhmm)
