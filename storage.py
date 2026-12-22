"""Validated, thread-safe JSON configuration with atomic writes and automatic backup.

Every value is checked on the way in. An invalid value never reaches disk or the renderer: it is
replaced by the previous value (on update) or the default (on load).
"""

from __future__ import annotations

import copy
import json
import os
import re
import sys
import shutil
import threading
import time
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

BASE_DIR = Path(__file__).resolve().parent
PACKAGED = bool(getattr(sys, "frozen", False))  # running as the downloaded one-file app


def data_dir() -> Path:
    """Where settings live: beside the code, or in the user's own folder for the packaged app, which unpacks itself to a temporary one."""
    if not PACKAGED:
        return BASE_DIR
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Kindle Dash"
    if os.name == "nt":
        return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "Kindle Dash"
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "kindle-dash"


CONFIG_PATH = Path(os.environ.get("KD_CONFIG_PATH") or data_dir() / "config.json")
PHOTOS_DIR = Path(os.environ.get("KD_PHOTOS_DIR") or data_dir() / "photos")
CACHE_DIR = Path(os.environ.get("KD_CACHE_DIR") or data_dir() / "cache")

VALID_SCREENS = ("dashboard", "clock", "weather", "agenda", "todos", "habits", "focus",
                 "stocks", "news", "daily", "note", "world", "photo")
VALID_MODES = ("auto", "smart", *VALID_SCREENS)
VALID_CLOCK_STYLES = ("bold", "serif", "minimal", "words")
VALID_WIDGETS = ("weather", "agenda", "todos", "habits", "stocks", "news", "note")

DEFAULT_CONFIG: dict[str, Any] = {
    # place & formats
    "city": "London",
    "latitude": 51.5085,
    "longitude": -0.1257,
    "timezone": "Europe/London",
    "units": "C",
    "time_format": "12h",
    "display_title": "KINDLE DASH",
    # what is on screen
    "mode": "auto",
    "playlist": ["dashboard", "clock", "weather", "stocks", "todos", "photo"],
    "refresh_seconds": 60,
    "durations": {},
    "skip_empty": True,
    "dayparts": [
        {"name": "Morning", "start": "06:00", "screens": ["dashboard", "agenda", "weather"]},
        {"name": "Day", "start": "09:30", "screens": ["dashboard", "stocks", "todos"]},
        {"name": "Evening", "start": "18:00", "screens": ["photo", "dashboard", "daily"]},
        {"name": "Night", "start": "22:00", "screens": ["clock"]},
    ],
    "dashboard_widgets": ["weather", "agenda", "todos", "stocks"],
    "clock_style": "bold",
    # look
    "theme": "light",
    "dark_start": "19:00",
    "dark_end": "07:00",
    "flash_every": 10,
    # quiet hours
    "quiet_enabled": False,
    "quiet_start": "23:00",
    "quiet_end": "06:30",
    "quiet_light_off": True,
    # refuse everyone but this computer, the owner's Tailscale devices and paired Kindles
    "only_my_devices": False,
    # front light: set to `level` percent at `start`, put back as it was at `end`
    "light_schedule": [],
    # content
    "stocks": ["^GSPC", "AAPL", "GOOGL", "MSFT", "NVDA"],
    "todos": [],
    "habits": [],
    "calendars": [],
    "feeds": [],
    "who_wins": "latest",  # the web page and the Kindle disagree on the screen: "latest" choice, "web" or "kindle"
    "news_layout": "page",  # or "single": one story at a time, large enough to read across a room
    "note_title": "",
    "note_text": "",
    "world_clocks": [],
    "countdowns": [],
    "daily_history": True,
    "focus_work": 25,
    "focus_break": 5,
    "focus_long_break": 15,
    "focus_rounds": 4,
    # photos
    "photo_overlay": True,
    "photo_overlay_tone": "auto",
    "photo_captions": True,
    "photo_caption_text": {},
    "photo_order": "sequential",
    "photo_dither": True,
    "photo_tone": "auto",
    "photo_fit": "fill",
    "photo_source": "auto",
    "pexels_api_key": "",
    "pexels_query": "minimalist nature landscape",
    "art_query": "Hokusai",
    "gphotos_album_url": "",
    "unsplash_urls": [],
    "unsplash_access_key": "",
}

_ENV_OVERRIDES = {"pexels_api_key": "PEXELS_API_KEY", "unsplash_access_key": "UNSPLASH_ACCESS_KEY", "gphotos_album_url": "GPHOTOS_ALBUM_URL"}
_SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
_BAD = object()


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _safe_id(value: Any, prefix: str) -> str:
    # Ids travel in HTTP headers and URL paths, so anything unusual is replaced.
    return value if isinstance(value, str) and _SAFE_ID.match(value) else new_id(prefix)


# --- validators: return the cleaned value, or _BAD -----------------------------

def _enum(*allowed: Any) -> Callable[[Any], Any]:
    return lambda v: v if isinstance(v, str) and v in allowed else _BAD


def _int(lo: int, hi: int) -> Callable[[Any], Any]:
    def check(v: Any) -> Any:
        if isinstance(v, bool):
            return _BAD
        try:
            return max(lo, min(hi, int(float(v))))
        except (TypeError, ValueError, OverflowError):
            return _BAD
    return check


def _float(lo: float, hi: float) -> Callable[[Any], Any]:
    def check(v: Any) -> Any:
        try:
            f = float(v)
        except (TypeError, ValueError):
            return _BAD
        return f if lo <= f <= hi else _BAD
    return check


def _bool(v: Any) -> Any:
    return v if isinstance(v, bool) else _BAD


def _str(limit: int, required: bool = False) -> Callable[[Any], Any]:
    def check(v: Any) -> Any:
        if not isinstance(v, str):
            return _BAD
        v = v.strip()[:limit]
        return _BAD if required and not v else v
    return check


def _url(v: Any) -> Any:
    if not isinstance(v, str):
        return _BAD
    v = v.strip()[:2000]
    if v.startswith("webcal://"):
        v = "https://" + v[len("webcal://"):]
    if any(c.isspace() for c in v):
        return _BAD
    return v if not v or v.startswith(("http://", "https://")) else _BAD


def _hhmm(v: Any) -> Any:
    m = re.match(r"^(\d{1,2}):(\d{2})$", v.strip()) if isinstance(v, str) else None
    if not m or int(m[1]) > 23 or int(m[2]) > 59:
        return _BAD
    return f"{int(m[1]):02d}:{m[2]}"


def _timezone(v: Any) -> Any:
    if v == "auto":
        return v
    try:
        ZoneInfo(v)
        return v
    except Exception:
        return _BAD


def _iso_date(v: Any) -> Any:
    try:
        return date.fromisoformat(v).isoformat()
    except (TypeError, ValueError):
        return _BAD


def _subset(allowed: tuple[str, ...], allow_empty: bool = False) -> Callable[[Any], Any]:
    def check(v: Any) -> Any:
        if not isinstance(v, list):
            return _BAD
        out = list(dict.fromkeys(s for s in v if isinstance(s, str) and s in allowed))
        return out if out or allow_empty else _BAD
    return check


def _stocks(v: Any) -> Any:
    if isinstance(v, str):
        v = re.split(r"[,\s]+", v)
    if not isinstance(v, list):
        return _BAD
    out = [str(s).strip().upper()[:24] for s in v if str(s).strip()]
    return list(dict.fromkeys(out))[:12]


def _urls(v: Any) -> Any:
    if isinstance(v, str):
        v = v.splitlines()
    if not isinstance(v, list):
        return _BAD
    out = [u for u in (_url(x) for x in v) if u is not _BAD and u]
    return list(dict.fromkeys(out))[:50]


def _items(prefix: str, limit: int, fields: dict[str, tuple[Callable[[Any], Any], Any]], required: str) -> Callable[[Any], Any]:
    """Validate a list of {id, ...fields}. Bad optional fields take their default; bad `required` drops the item."""
    def check(v: Any) -> Any:
        if not isinstance(v, list):
            return _BAD
        out, seen = [], set()
        for raw in v:
            if not isinstance(raw, dict):
                continue
            item: dict[str, Any] = {"id": _safe_id(raw.get("id"), prefix)}
            if item["id"] in seen:
                item["id"] = new_id(prefix)
            for name, (fn, default) in fields.items():
                got = fn(raw[name]) if name in raw else _BAD
                item[name] = copy.deepcopy(default) if got is _BAD else got
            if not item[required]:
                continue
            seen.add(item["id"])
            out.append(item)
        return out[:limit]
    return check


def _dayparts(v: Any) -> Any:
    if not isinstance(v, list):
        return _BAD
    out = []
    for raw in v[:8]:
        if not isinstance(raw, dict):
            continue
        start, screens = _hhmm(raw.get("start")), _subset(VALID_SCREENS)(raw.get("screens"))
        if start is _BAD or screens is _BAD:
            continue
        name = raw.get("name")
        out.append({"name": name.strip()[:20] if isinstance(name, str) and name.strip() else start, "start": start, "screens": screens})
    out.sort(key=lambda p: p["start"])
    return out or _BAD


def _durations(v: Any) -> Any:
    if not isinstance(v, dict):
        return _BAD
    out = {}
    for screen, secs in v.items():
        got = _int(0, 86400)(secs)
        if screen in VALID_SCREENS and got is not _BAD and got > 0:
            out[screen] = max(10, got)
    return out


def _captions(v: Any) -> Any:
    if not isinstance(v, dict):
        return _BAD
    return {str(k)[:200]: str(t).strip()[:120] for k, t in list(v.items())[:1000] if str(t).strip()}


def _habit_log(v: Any) -> Any:
    if not isinstance(v, list):
        return _BAD
    return sorted({d for d in (_iso_date(x) for x in v) if d is not _BAD})[-400:]


def _optional_date(v: Any) -> Any:
    return "" if v in ("", None) else _iso_date(v)


VALIDATORS: dict[str, Callable[[Any], Any]] = {
    "city": _str(80, required=True),
    "latitude": _float(-90, 90),
    "longitude": _float(-180, 180),
    "timezone": _timezone,
    "units": _enum("C", "F"),
    "time_format": _enum("12h", "24h"),
    "display_title": _str(40),
    "mode": _enum(*VALID_MODES),
    "playlist": _subset(VALID_SCREENS),
    "refresh_seconds": _int(10, 86400),
    "durations": _durations,
    "skip_empty": _bool,
    "dayparts": _dayparts,
    "dashboard_widgets": _subset(VALID_WIDGETS, allow_empty=True),
    "clock_style": _enum(*VALID_CLOCK_STYLES),
    "theme": _enum("light", "dark", "sunset", "schedule"),
    "dark_start": _hhmm,
    "dark_end": _hhmm,
    "flash_every": _int(1, 100),
    "quiet_enabled": _bool,
    "quiet_start": _hhmm,
    "quiet_end": _hhmm,
    "quiet_light_off": _bool,
    "only_my_devices": _bool,
    "light_schedule": _items("light", 6, {"on": (_bool, True), "start": (_hhmm, "18:00"), "end": (_hhmm, "23:00"), "level": (_int(0, 100), 52)}, "start"),
    "stocks": _stocks,
    "todos": _items("todo", 200, {
        "text": (_str(200), ""),
        "done": (_bool, False),
        "priority": (_enum("high", "normal", "low"), "normal"),
        "due": (_optional_date, ""),
    }, "text"),
    "habits": _items("habit", 12, {"text": (_str(60), ""), "log": (_habit_log, [])}, "text"),
    "calendars": _items("cal", 10, {"name": (_str(40), ""), "url": (_url, "")}, "url"),
    "feeds": _items("feed", 10, {"name": (_str(40), ""), "url": (_url, "")}, "url"),
    "who_wins": _enum("latest", "web", "kindle"),
    "news_layout": _enum("page", "single"),
    "note_title": _str(60),
    "note_text": _str(2000),
    "world_clocks": _items("tz", 6, {"label": (_str(30), ""), "tz": (_timezone, "")}, "tz"),
    "countdowns": _items("count", 8, {"label": (_str(60), ""), "date": (_iso_date, "")}, "date"),
    "daily_history": _bool,
    "focus_work": _int(1, 180),
    "focus_break": _int(1, 60),
    "focus_long_break": _int(1, 120),
    "focus_rounds": _int(1, 12),
    "photo_overlay": _bool,
    "photo_overlay_tone": _enum("auto", "light", "dark"),
    "photo_captions": _bool,
    "photo_caption_text": _captions,
    "photo_order": _enum("sequential", "random"),
    "photo_dither": _bool,
    "photo_tone": _enum("auto", "crisp", "contrast", "soft"),
    "photo_fit": _enum("fill", "fit"),
    "photo_source": _enum("auto", "local", "gphotos", "pexels", "urls", "art", "picsum"),
    "pexels_api_key": _str(200),
    "pexels_query": _str(120),
    "art_query": _str(80),
    "gphotos_album_url": _url,
    "unsplash_urls": _urls,
    "unsplash_access_key": _str(200),
}
assert VALIDATORS.keys() == DEFAULT_CONFIG.keys()

_WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def parse_quick_todo(text: str, today: date) -> dict[str, Any]:
    """'Pay rent friday !' → {text: 'Pay rent', due: <next friday>, priority: 'high'}."""
    text = " ".join(text.split())
    out: dict[str, Any] = {}
    stripped = re.sub(r"(^!+\s*|\s+!+$)", "", text)
    if stripped != text and stripped:
        text, out["priority"] = stripped, "high"
    m = re.search(r"\s+(?:(?:by|on|due)\s+)?(today|tonight|tomorrow|tmrw|\d{4}-\d{2}-\d{2}|"
                  r"mon(?:day)?|tue(?:s(?:day)?)?|wed(?:nesday)?|thu(?:rs(?:day)?)?|fri(?:day)?|sat(?:urday)?|sun(?:day)?)$", text, re.I)
    if m:
        word = m[1].lower()
        due: date | None = None
        if word in ("today", "tonight"):
            due = today
        elif word in ("tomorrow", "tmrw"):
            due = today + timedelta(days=1)
        elif word[0].isdigit():
            parsed = _iso_date(word)
            due = None if parsed is _BAD else date.fromisoformat(parsed)
        else:
            idx = next(i for i, d in enumerate(_WEEKDAYS) if d.startswith(word[:3]))
            due = today + timedelta(days=((idx - today.weekday() - 1) % 7) + 1)
        if due:
            out["due"] = due.isoformat()
            text = text[: m.start()]
    out["text"] = text
    return out


def local_now(cfg: dict[str, Any]) -> datetime:
    tz = cfg.get("timezone")
    if tz and tz != "auto":
        try:
            return datetime.now(ZoneInfo(tz))
        except Exception:
            pass
    return datetime.now().astimezone()


def in_window(now: datetime, start: str, end: str) -> bool:
    """True when the wall-clock time lies in [start, end), including windows that wrap midnight."""
    cur = f"{now:%H:%M}"
    if start == end:
        return False
    return start <= cur < end if start < end else cur >= start or cur < end


def write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as fh:  # may hold API keys
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


class ConfigStore:
    def __init__(self, path: Path = CONFIG_PATH) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()
        self._data: dict[str, Any] = {}
        self.load()

    @property
    def _backup(self) -> Path:
        return self.path.with_name(self.path.name + ".bak")

    def _read(self, path: Path) -> dict[str, Any] | None:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            return raw if isinstance(raw, dict) else None
        except (OSError, ValueError):
            return None

    def load(self) -> dict[str, Any]:
        with self._lock:
            raw = self._read(self.path)
            if raw is None and self.path.exists():
                # Never let the next save silently overwrite a file we failed to understand.
                keep = self.path.with_name(f"{self.path.stem}.corrupt-{int(time.time())}.json")
                shutil.copy2(self.path, keep)
                raw = self._read(self._backup)
                print(f"config.json was unreadable; kept a copy as {keep.name}, "
                      f"{'restored the last good backup' if raw is not None else 'started from defaults'}")
            self._data = self._merge(copy.deepcopy(DEFAULT_CONFIG), raw or {})
            return self.get()

    @staticmethod
    def _merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
        for key, value in patch.items():
            check = VALIDATORS.get(key)
            if check is None:
                continue
            got = check(value)
            if got is not _BAD:
                base[key] = got
        return base

    @staticmethod
    def rejected(patch: dict[str, Any]) -> list[str]:
        """Names of the keys in `patch` whose values would be refused."""
        return [k for k, v in patch.items() if k in VALIDATORS and VALIDATORS[k](v) is _BAD]

    def get(self) -> dict[str, Any]:
        with self._lock:
            cfg = copy.deepcopy(self._data)
        # Environment secrets are overlaid on read so they are never written to config.json.
        for key, env in _ENV_OVERRIDES.items():
            if not cfg[key] and os.environ.get(env):
                cfg[key] = os.environ[env].strip()
        return cfg

    def _save_locked(self) -> None:
        if self._read(self.path) is not None:
            shutil.copy2(self.path, self._backup)
        write_atomic(self.path, json.dumps(self._data, indent=2, ensure_ascii=False) + "\n")

    def update(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            candidate = self._merge(copy.deepcopy(self._data), patch)
            if candidate != self._data:
                self._data = candidate
                self._save_locked()
            return self.get()

    # --- list items (todos, habits, …) ------------------------------------------
    def add_item(self, key: str, raw: dict[str, Any]) -> dict[str, Any] | None:
        with self._lock:
            before = {i["id"] for i in self._data[key]}
            got = VALIDATORS[key]([*self._data[key], {k: v for k, v in raw.items() if k != "id"}])
            added = [i for i in got if i["id"] not in before]
            if not added:
                return None
            self._data[key] = got
            self._save_locked()
            return copy.deepcopy(added[0])

    def update_item(self, key: str, item_id: str, patch: dict[str, Any]) -> dict[str, Any] | None:
        with self._lock:
            for i, item in enumerate(self._data[key]):
                if item["id"] != item_id:
                    continue
                got = dict(item)
                for name, value in patch.items():  # a bad field keeps its old value
                    if name in item and name != "id":
                        trial = VALIDATORS[key]([{**got, name: value}])
                        if trial and (trial[0][name] == value or name in ("text", "log", "name", "label")):
                            got = trial[0]
                self._data[key][i] = got
                self._save_locked()
                return copy.deepcopy(got)
            return None

    def delete_item(self, key: str, item_id: str) -> bool:
        with self._lock:
            kept = [i for i in self._data[key] if i["id"] != item_id]
            changed = len(kept) != len(self._data[key])
            if changed:
                self._data[key] = kept
                self._save_locked()
            return changed

    def add_todo(self, text: str, priority: str = "normal", due: str = "") -> dict[str, Any] | None:
        return self.add_item("todos", {"text": text, "priority": priority, "due": due})

    def update_todo(self, todo_id: str, patch: dict[str, Any]) -> dict[str, Any] | None:
        return self.update_item("todos", todo_id, patch)

    def delete_todo(self, todo_id: str) -> bool:
        return self.delete_item("todos", todo_id)

    def toggle_todo(self, todo_id: str) -> dict[str, Any] | None:
        with self._lock:
            item = next((t for t in self._data["todos"] if t["id"] == todo_id), None)
            return self.update_item("todos", todo_id, {"done": not item["done"]}) if item else None

    def clear_done(self) -> int:
        with self._lock:
            kept = [t for t in self._data["todos"] if not t["done"]]
            removed = len(self._data["todos"]) - len(kept)
            if removed:
                self._data["todos"] = kept
                self._save_locked()
            return removed

    def toggle_habit(self, habit_id: str, day: str) -> dict[str, Any] | None:
        with self._lock:
            item = next((h for h in self._data["habits"] if h["id"] == habit_id), None)
            if not item:
                return None
            log = set(item["log"]) ^ {day}
            return self.update_item("habits", habit_id, {"log": sorted(log)})


def habit_streak(log: list[str], today: date) -> int:
    """Consecutive days up to today; an unticked today does not break the streak yet."""
    days = set(log)
    cur = today if today.isoformat() in days else today - timedelta(days=1)
    count = 0
    while cur.isoformat() in days:
        count += 1
        cur -= timedelta(days=1)
    return count
