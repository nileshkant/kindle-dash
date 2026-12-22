"""Network data with stale-while-revalidate caching.

A frame request never waits on a slow upstream once there is any data to show: the last good value is
returned at once, a background thread refreshes it, and failures back off while the old value stays up.
Values survive restarts through cache/data.json.
"""

from __future__ import annotations

import hashlib
import io
import json
import socket
import ipaddress
import random
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import Future, ThreadPoolExecutor, wait as wait_futures
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from PIL import Image

import feeds
from storage import CACHE_DIR, PHOTOS_DIR, local_now, write_atomic

USER_AGENT = "KindleDash/2.0 (personal e-ink dashboard)"
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
_HEIC_EXTS = {".heic", ".heif"}
MAX_DOWNLOAD = 25 * 1024 * 1024

WMO_CODES: dict[int, tuple[str, str]] = {
    0: ("Clear", "sun"), 1: ("Mostly clear", "sun"), 2: ("Partly cloudy", "partly"), 3: ("Overcast", "cloud"),
    45: ("Fog", "fog"), 48: ("Rime fog", "fog"),
    51: ("Light drizzle", "rain"), 53: ("Drizzle", "rain"), 55: ("Heavy drizzle", "rain"),
    56: ("Freezing drizzle", "rain"), 57: ("Freezing drizzle", "rain"),
    61: ("Light rain", "rain"), 63: ("Rain", "rain"), 65: ("Heavy rain", "rain"),
    66: ("Freezing rain", "rain"), 67: ("Freezing rain", "rain"),
    71: ("Light snow", "snow"), 73: ("Snow", "snow"), 75: ("Heavy snow", "snow"), 77: ("Snow grains", "snow"),
    80: ("Rain showers", "rain"), 81: ("Showers", "rain"), 82: ("Heavy showers", "rain"),
    85: ("Snow showers", "snow"), 86: ("Heavy snow", "snow"),
    95: ("Thunderstorm", "storm"), 96: ("Storm with hail", "storm"), 99: ("Severe storm", "storm"),
}
_NIGHT_ICON = {"sun": "moon", "partly": "partly-night"}

CURRENCY_SYMBOLS: dict[str, str] = {
    "USD": "$", "INR": "₹", "EUR": "€", "GBP": "£", "JPY": "¥", "CNY": "¥",
    "CAD": "CA$", "AUD": "A$", "HKD": "HK$", "SGD": "S$",
}
INDEX_NAMES = {
    "^NSEI": "NIFTY 50", "^BSESN": "SENSEX", "^NSEBANK": "BANK NIFTY", "^GSPC": "S&P 500", "^IXIC": "NASDAQ",
    "^DJI": "DOW", "^FTSE": "FTSE 100", "^N225": "NIKKEI", "^HSI": "HANG SENG", "^GDAXI": "DAX", "^VIX": "VIX",
}


def explain(exc: BaseException) -> str:
    """A short, human reason fit for the admin UI (never includes the URL, which may hold secrets)."""
    if isinstance(exc, urllib.error.HTTPError):
        reasons = {401: "access denied", 403: "access denied", 404: "address not found", 410: "no longer available", 429: "rate limited, will retry"}
        return reasons.get(exc.code, f"server answered HTTP {exc.code}")
    if isinstance(exc, (TimeoutError, urllib.error.URLError, ConnectionError, OSError)):
        return "timed out" if "timed out" in str(exc) else "could not connect"
    return str(exc)[:120] or type(exc).__name__


def http_get(url: str, headers: dict[str, str] | None = None, timeout: float = 12) -> bytes:
    if not url.startswith(("http://", "https://")):
        raise ValueError("only http(s) addresses are supported")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read(MAX_DOWNLOAD + 1)
    if len(data) > MAX_DOWNLOAD:
        raise ValueError("response too large")
    return data


def _public(url: str) -> bool:
    """Links inside a feed are written by strangers: never let them reach into the home network."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return False
    try:
        found = socket.getaddrinfo(parts.hostname, parts.port or 443, type=socket.SOCK_STREAM)
        return bool(found) and all(ipaddress.ip_address(a[4][0].split("%")[0]).is_global for a in found)
    except (OSError, ValueError):
        return False


class _PublicRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        if not _public(newurl):
            raise ValueError("redirected to a private address")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def http_public(url: str, limit: int, timeout: float = 12) -> bytes:
    """At most the first `limit` bytes of a page or picture on the public internet."""
    url = urllib.parse.quote(url, safe="%/:=&?~#+!$,;'@()*[]")
    if not _public(url):
        raise ValueError("not a public address")
    with urllib.request.build_opener(_PublicRedirects).open(urllib.request.Request(url, headers={"User-Agent": USER_AGENT}), timeout=timeout) as resp:
        return resp.read(limit)


_UNSPLASH_HOSTS = {"unsplash.com", "www.unsplash.com"}


def unsplash_api_path(url: str) -> str | None:
    """The Unsplash API path for a page on unsplash.com, "" for a page the API has no list for, None for any other address.

    Unsplash's web pages refuse automated readers, so they are read through the official API instead.
    """
    parts = urllib.parse.urlsplit(url)
    if (parts.hostname or "").lower() not in _UNSPLASH_HOSTS:
        return None
    path = [urllib.parse.unquote(p) for p in parts.path.split("/") if p]
    enc = lambda text: urllib.parse.quote(text, safe="")
    if len(path) >= 2 and path[0] in ("t", "collections"):
        return f"/{'topics' if path[0] == 't' else 'collections'}/{enc(path[1])}/photos"
    if len(path) >= 3 and path[:2] == ["s", "photos"]:
        return "/search/photos?" + urllib.parse.urlencode({"query": path[2].replace("-", " ")})
    if len(path) >= 2 and path[0] == "photos":
        return f"/photos/{enc(path[1][-11:])}"  # "a-red-door-AbCdEfGhIjK": the id is the last 11 characters
    if path and path[0].startswith("@"):
        return f"/users/{enc(path[0][1:])}/photos"
    return ""


def http_json(url: str, headers: dict[str, str] | None = None, timeout: float = 12) -> Any:
    return json.loads(http_get(url, headers, timeout).decode("utf-8", "replace"))


def geocode_city(city: str) -> dict[str, Any] | None:
    query = city.strip()
    if not query:
        return None
    url = "https://geocoding-api.open-meteo.com/v1/search?" + urllib.parse.urlencode({"name": query, "count": 1, "language": "en", "format": "json"})
    results = http_json(url, timeout=8).get("results") or []
    if not results:
        return None
    r = results[0]
    return {
        "city": r.get("name", query),
        "label": ", ".join(p for p in (r.get("name", query), r.get("admin1"), r.get("country")) if p),
        "latitude": float(r["latitude"]),
        "longitude": float(r["longitude"]),
        "timezone": r.get("timezone") or "auto",
    }


# --- cache ----------------------------------------------------------------------

class Entry:
    __slots__ = ("value", "fetched_at", "error", "retry_at", "fails", "future")

    def __init__(self) -> None:
        self.value: Any = None
        self.fetched_at = 0.0
        self.error = ""
        self.retry_at = 0.0
        self.fails = 0
        self.future: Future | None = None


class SWRCache:
    def __init__(self, path: Path | None = None, on_fill: Callable[[str], None] | None = None) -> None:
        self._lock = threading.RLock()
        self._entries: dict[str, Entry] = {}
        self._pool = ThreadPoolExecutor(max_workers=10, thread_name_prefix="fetch")
        self._path = path
        self._on_fill = on_fill
        self._load()

    def _load(self) -> None:
        if not self._path:
            return
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            for key, (value, at) in raw.items():
                e = self._entries[key] = Entry()
                e.value, e.fetched_at = value, float(at)
        except (OSError, ValueError, TypeError, AttributeError):
            pass

    def _save(self) -> None:
        if not self._path:
            return
        with self._lock:
            cutoff = time.time() - 7 * 86400
            rows = {k: [e.value, e.fetched_at] for k, e in self._entries.items() if e.value is not None and e.fetched_at > cutoff}
            for k in [k for k, e in self._entries.items() if k not in rows and e.future is None and e.retry_at < cutoff]:
                del self._entries[k]
            text = json.dumps(rows)
        try:
            write_atomic(self._path, text)
        except OSError:
            pass

    def get(self, key: str, loader: Callable[[], Any], ttl: float) -> Entry:
        """Return the entry immediately; start a refresh in the background if it is stale."""
        now = time.time()
        with self._lock:
            e = self._entries.setdefault(key, Entry())
            fresh = e.value is not None and now - e.fetched_at < ttl
            if not fresh and e.future is None and now >= e.retry_at:
                e.future = self._pool.submit(self._run, key, e, loader)
            return e

    def _run(self, key: str, e: Entry, loader: Callable[[], Any]) -> None:
        filled = False
        try:
            value = loader()
            if value is None:
                raise ValueError("no data returned")
            with self._lock:
                filled = e.value is None or bool(e.error)
                e.value, e.fetched_at, e.error, e.fails, e.retry_at = value, time.time(), "", 0, 0.0
        except Exception as exc:
            with self._lock:
                e.fails += 1
                e.error = explain(exc)
                e.retry_at = time.time() + min(600, 15 * 2 ** (e.fails - 1))
        finally:
            with self._lock:
                e.future = None
        if not e.error:
            self._save()
        if filled and self._on_fill:
            self._on_fill(key)

    def settle(self, entries: list[Entry], timeout: float) -> None:
        """Wait (bounded) for entries that have nothing to show yet."""
        with self._lock:
            pending = [e.future for e in entries if e.value is None and e.future is not None]
        if pending:
            wait_futures(pending, timeout=timeout)

    def expire(self) -> None:
        """Force a refetch without discarding what is on screen."""
        with self._lock:
            for e in self._entries.values():
                e.fetched_at, e.retry_at = min(e.fetched_at, 1.0), 0.0


# --- loaders ----------------------------------------------------------------------

def _at(seq: Any, i: int, default: Any = None) -> Any:
    return seq[i] if isinstance(seq, list) and i < len(seq) and seq[i] is not None else default


def parse_weather(raw: dict[str, Any], units: str) -> dict[str, Any]:
    cur, daily, hourly = raw.get("current") or {}, raw.get("daily") or {}, raw.get("hourly") or {}
    if cur.get("temperature_2m") is None:
        raise ValueError("weather service returned no current conditions")
    text, icon = WMO_CODES.get(int(cur.get("weather_code") or 0), ("—", "cloud"))
    is_day = bool(cur.get("is_day", 1))
    hours = []
    for i, t in enumerate(hourly.get("time") or []):
        _, h_icon = WMO_CODES.get(int(_at(hourly.get("weather_code"), i, 0)), ("", "cloud"))
        if not _at(hourly.get("is_day"), i, 1):
            h_icon = _NIGHT_ICON.get(h_icon, h_icon)
        hours.append({"at": t, "temp": _at(hourly.get("temperature_2m"), i), "pop": int(_at(hourly.get("precipitation_probability"), i, 0)), "icon": h_icon})
    days = []
    for i, t in enumerate(daily.get("time") or []):
        d_text, d_icon = WMO_CODES.get(int(_at(daily.get("weather_code"), i, 0)), ("—", "cloud"))
        days.append({
            "date": t, "condition": d_text, "icon": d_icon,
            "temp_max": _at(daily.get("temperature_2m_max"), i), "temp_min": _at(daily.get("temperature_2m_min"), i),
            "pop": int(_at(daily.get("precipitation_probability_max"), i, 0)), "uv": _at(daily.get("uv_index_max"), i),
            "sunrise": str(_at(daily.get("sunrise"), i, ""))[11:16], "sunset": str(_at(daily.get("sunset"), i, ""))[11:16],
        })
    return {
        "units": units, "wind_unit": "mph" if units == "F" else "km/h",
        "temp": cur["temperature_2m"], "feels_like": cur.get("apparent_temperature"), "humidity": cur.get("relative_humidity_2m"),
        "wind": cur.get("wind_speed_10m"), "is_day": is_day, "condition": text,
        "icon": icon if is_day else _NIGHT_ICON.get(icon, icon), "hours": hours, "days": days,
    }


def parse_quote(raw: dict[str, Any], symbol: str) -> dict[str, Any]:
    result = ((raw.get("chart") or {}).get("result") or [None])[0]
    if not result:
        raise ValueError("unknown symbol")
    meta = result.get("meta") or {}
    stamps = result.get("timestamp") or []
    closes_raw = (((result.get("indicators") or {}).get("quote") or [{}])[0]).get("close") or []
    points = [(t, float(c)) for t, c in zip(stamps, closes_raw) if c is not None]
    price = meta.get("regularMarketPrice")
    if price is None and points:
        price = points[-1][1]
    if price is None:
        raise ValueError("no price available")
    price = float(price)
    session = ((meta.get("currentTradingPeriod") or {}).get("regular")) or {}

    # chartPreviousClose is the close *before the 5-day chart*, so it must never be used for the day change.
    prev = meta.get("regularMarketPreviousClose") or meta.get("previousClose")
    pct = meta.get("regularMarketChangePercent")
    if not prev and pct is not None and pct > -100:
        prev = price / (1 + float(pct) / 100)
    if not prev and points:
        off = int(meta.get("gmtoffset") or 0)
        last_day = (points[-1][0] + off) // 86400
        prev = next((c for t, c in reversed(points) if (t + off) // 86400 < last_day), None)
    change = price - float(prev) if prev else 0.0
    currency = str(meta.get("currency") or "USD")
    return {
        "symbol": symbol,
        "label": INDEX_NAMES.get(symbol, symbol.lstrip("^").removesuffix(".NS").removesuffix(".BO")),
        "name": str(meta.get("shortName") or meta.get("longName") or symbol),
        "price": price, "change": change, "change_pct": change / float(prev) * 100 if prev else 0.0,
        "currency_symbol": "" if symbol.startswith("^") else CURRENCY_SYMBOLS.get(currency, currency + " "),
        "high": meta.get("regularMarketDayHigh"), "low": meta.get("regularMarketDayLow"),
        "session": [int(session.get("start") or 0), int(session.get("end") or 0)],
        "series": [round(c, 4) for _, c in points][-80:],
    }


NEWS_PICTURES = 20  # stories, from the top, that get a picture
_NO_PICTURE: dict[str, float] = {}  # path → when to try again


def _save_picture(data: bytes, path: Path) -> bool:
    """Keep a modest JPEG of a news picture; False for icons and banners."""
    with Image.open(io.BytesIO(data)) as src:
        if src.width < 200 or src.height < 110 or not 0.4 < src.width / src.height < 3:
            return False
        src.draft("RGB", (1600, 1600))
        img = src.convert("RGBA")
    img.thumbnail((1200, 1200))
    flat = Image.new("RGB", img.size, "white")
    flat.paste(img, mask=img.getchannel("A"))
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{threading.get_ident()}.tmp")
    flat.save(tmp, "JPEG", quality=86)
    tmp.replace(path)
    return True


class DataHub:
    def __init__(self, on_fill: Callable[[str], None] | None = None, persist: bool = True) -> None:
        PHOTOS_DIR.mkdir(parents=True, exist_ok=True)
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        self.cache = SWRCache(CACHE_DIR / "data.json" if persist else None, on_fill)

    def refresh_all(self) -> None:
        self.cache.expire()

    # --- one entry per upstream -----------------------------------------------
    def _weather(self, cfg: dict[str, Any]) -> Entry:
        lat, lon, units, tz = cfg["latitude"], cfg["longitude"], cfg["units"], cfg["timezone"]

        def load() -> dict[str, Any]:
            q = urllib.parse.urlencode({
                "latitude": f"{lat:.4f}", "longitude": f"{lon:.4f}", "timezone": tz,
                "temperature_unit": "fahrenheit" if units == "F" else "celsius",
                "wind_speed_unit": "mph" if units == "F" else "kmh",
                "current": "temperature_2m,relative_humidity_2m,apparent_temperature,weather_code,wind_speed_10m,is_day",
                "hourly": "temperature_2m,precipitation_probability,weather_code,is_day",
                "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,sunrise,sunset,uv_index_max",
                "forecast_days": 7,
            })
            return parse_weather(http_json(f"https://api.open-meteo.com/v1/forecast?{q}", timeout=10), units)

        return self.cache.get(f"weather:{lat:.3f},{lon:.3f},{units},{tz}", load, 900)

    def _stock(self, symbol: str) -> Entry:
        def load() -> dict[str, Any]:
            sym = urllib.parse.quote(symbol, safe="")
            return parse_quote(http_json(f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range=5d&interval=30m", timeout=10), symbol)

        key = f"stock:{symbol}"
        with self.cache._lock:
            known = self.cache._entries.get(key)
            value = known.value if known else None
        # Closed markets don't move: poll them every half hour instead of every three minutes.
        start, end = (value or {}).get("session") or (0, 0)
        return self.cache.get(key, load, 180 if not value or start - 600 <= time.time() <= end + 900 else 1800)

    def _calendar(self, cfg: dict[str, Any], cal: dict[str, Any]) -> Entry:
        now = local_now(cfg)
        lo, hi = feeds.day_bounds(now, 32)

        def load() -> list[dict[str, Any]]:
            return feeds.parse_ics(http_get(cal["url"], timeout=20).decode("utf-8", "replace"), lo, hi, cal["name"])

        digest = hashlib.sha256(f"{cal['url']}|{cal['name']}|{cfg['timezone']}".encode()).hexdigest()[:16]
        return self.cache.get(f"ics:{digest}:{now:%Y-%m-%d}", load, 600)

    def _feed(self, feed: dict[str, Any]) -> Entry:
        digest = hashlib.sha256(f"{feed['url']}|{feed['name']}".encode()).hexdigest()[:16]
        return self.cache.get(f"feed:{digest}", lambda: feeds.parse_feed(http_get(feed["url"], timeout=15), feed["name"]), 1200)

    # --- pictures for the news ----------------------------------------------------
    @staticmethod
    def _article(item: dict[str, Any]) -> str:
        """The story's own page. Google News links lead to a page of Google's, whose only picture is its logo."""
        link = item.get("link") or ""
        return "" if (urllib.parse.urlsplit(link).hostname or "").endswith("news.google.com") else link

    def _with_pictures(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Add the path of each picture that is already here, and fetch the missing ones in the background, all at once."""
        out, missing = [], []
        for i, item in enumerate(items):
            key = item.get("image") or self._article(item)
            path = self._photo_path(key, "news") if key else None
            here = path is not None and path.exists()
            out.append({**item, "picture": str(path)} if here else item)
            if path and not here and i < NEWS_PICTURES and _NO_PICTURE.get(str(path), 0) < time.time():
                missing.append((item, path))
        if missing:
            digest = hashlib.sha256("|".join(str(p) for _, p in missing).encode()).hexdigest()[:16]
            self.cache.get(f"pictures:{digest}", lambda: self._fetch_pictures(missing), 6 * 3600)
        return out

    def _fetch_pictures(self, missing: list[tuple[dict[str, Any], Path]]) -> int:
        def preview(item: dict[str, Any]) -> str:
            if not self._article(item) or item.get("image") and not item.get("small"):
                return ""
            try:
                found = feeds.page_picture(http_public(item["link"], 1_000_000).decode("utf-8", "replace"))
                return urllib.parse.urljoin(item["link"], found) if found else ""
            except Exception:
                return ""

        def fetch(job: tuple[tuple[dict[str, Any], Path], str]) -> bool:
            (item, path), found = job
            for url in (found if previews.count(found) == 1 else "", item.get("image")):  # the same one for several stories is a logo
                try:
                    if url and _save_picture(http_public(url, 12_000_000, 20), path):
                        return True
                except Exception:
                    continue
            _NO_PICTURE[str(path)] = time.time() + 6 * 3600
            return False

        with ThreadPoolExecutor(max_workers=6) as pool:
            previews = list(pool.map(preview, [item for item, _ in missing]))
            done = sum(pool.map(fetch, zip(missing, previews)))
        for old in sorted((CACHE_DIR / "news").glob("*.jpg"), key=lambda p: p.stat().st_mtime)[:-300]:
            old.unlink(missing_ok=True)
        return done

    def _history(self, cfg: dict[str, Any]) -> Entry:
        now = local_now(cfg)
        url = f"https://en.wikipedia.org/api/rest_v1/feed/onthisday/selected/{now:%m/%d}"
        return self.cache.get(f"history:{now:%m-%d}", lambda: feeds.parse_history(http_json(url, timeout=12)), 86400)

    def _entries(self, need: set[str], cfg: dict[str, Any]) -> dict[str, list[Entry]]:
        out: dict[str, list[Entry]] = {}
        if "weather" in need:
            out["weather"] = [self._weather(cfg)]
        if "stocks" in need:
            out["stocks"] = [self._stock(s) for s in cfg["stocks"]]
        if "agenda" in need:
            out["agenda"] = [self._calendar(cfg, c) for c in cfg["calendars"]]
        if "news" in need:
            out["news"] = [self._feed(f) for f in cfg["feeds"]]
        if "history" in need and cfg["daily_history"]:
            out["history"] = [self._history(cfg)]
        if "photo" in need:
            entry = self._photo_entry(cfg)
            out["photo"] = [entry] if entry else []
        return out

    def collect(self, need: set[str], cfg: dict[str, Any], timeout: float = 3.5) -> dict[str, Any]:
        """Everything the requested screens need, waiting at most `timeout` seconds in total for first-time data."""
        found = self._entries(need, cfg)
        self.cache.settle([e for group in found.values() for e in group], timeout)
        data: dict[str, Any] = {}
        if "weather" in found:
            e = found["weather"][0]
            data["weather"] = {**e.value, "city": cfg["city"], "fetched_at": e.fetched_at} if e.value else None
        if "stocks" in found:
            data["stocks"] = [e.value or {"symbol": s, "label": INDEX_NAMES.get(s, s.lstrip("^")), "name": e.error.capitalize() or "Loading…", "price": None,
                                          "change": 0.0, "change_pct": None, "currency_symbol": "", "series": [], "session": [0, 0], "high": None, "low": None}
                              for s, e in zip(cfg["stocks"], found["stocks"])]
        if "agenda" in found:
            events = [ev for e in found["agenda"] for ev in (e.value or [])]
            events.sort(key=lambda ev: (ev["start"][:10], not ev["all_day"], ev["start"], ev["title"]))
            data["agenda"] = events
            data["agenda_ready"] = any(e.value is not None for e in found["agenda"])
        if "news" in found:
            data["news"] = self._with_pictures(feeds.merge_news([e.value for e in found["news"] if e.value]))
        data["history"] = (found["history"][0].value or []) if "history" in found else []
        return data

    # --- photos -----------------------------------------------------------------
    def list_local_photos(self) -> list[Path]:
        if not PHOTOS_DIR.exists():
            return []
        out = []
        for p in sorted(PHOTOS_DIR.iterdir(), key=lambda p: p.name.lower()):
            if p.name.startswith(".") or not p.is_file():
                continue
            if p.suffix.lower() in IMAGE_EXTS:
                out.append(p)
            elif p.suffix.lower() in _HEIC_EXTS and shutil.which("sips"):
                jpg = p.with_name(p.stem + "_heic.jpg")
                if not jpg.exists():
                    done = subprocess.run(["sips", "-s", "format", "jpeg", str(p), "--out", str(jpg)], capture_output=True, timeout=30)
                    if done.returncode == 0 and jpg.exists():
                        out.append(jpg)
        return out

    @staticmethod
    def _photo_path(url: str, folder: str) -> Path:
        stable = re.sub(r"[?&]ixid=[^&]*", "", url)  # Unsplash's tracking id changes between requests
        return CACHE_DIR / folder / (hashlib.sha256(stable.encode()).hexdigest()[:16] + ".jpg")

    def _download(self, url: str, folder: str) -> Path | None:
        target = self._photo_path(url, folder)
        if target.exists() and target.stat().st_size > 1024:
            return target
        data = http_get(url, timeout=20)
        Image.open(io.BytesIO(data)).verify()  # refuse HTML error pages and corrupt files
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(f".{threading.get_ident()}.tmp")
        tmp.write_bytes(data)
        tmp.replace(target)
        return target

    def _download_all(self, wanted: list[tuple[str, str]], folder: str) -> list[dict[str, str]]:
        """Download (url, caption) pairs in parallel; raise only if every single one failed."""
        errors: list[str] = []

        def one(pair: tuple[str, str]) -> dict[str, str] | None:
            try:
                path = self._download(pair[0], folder)
                return {"path": str(path), "caption": pair[1]}
            except Exception as exc:
                errors.append(explain(exc) if not isinstance(exc, Image.UnidentifiedImageError) else "address is not an image")
                return None

        with ThreadPoolExecutor(max_workers=5) as pool:
            got = [r for r in pool.map(one, wanted) if r]
        if wanted and not got:
            raise ValueError(errors[0])
        return got

    def _load_pexels(self, key: str, query: str) -> list[dict[str, str]]:
        q = urllib.parse.urlencode({"query": query or "minimalist nature", "orientation": "portrait", "per_page": 20})
        raw = http_json(f"https://api.pexels.com/v1/search?{q}", headers={"Authorization": key}, timeout=12)
        wanted = [((p.get("src") or {}).get("large2x") or (p.get("src") or {}).get("large"), f"{p.get('photographer') or ''} · Pexels".strip(" ·"))
                  for p in raw.get("photos") or []]
        if not wanted:
            raise ValueError("no photos match that search")
        return self._download_all([w for w in wanted if w[0]], "pexels")

    def _load_unsplash(self, key: str, path: str) -> list[dict[str, str]]:
        """Photos behind an Unsplash topic, collection, search, profile or photo page, through the official API."""
        base, auth = "https://api.unsplash.com", {"Authorization": f"Client-ID {key}", "Accept-Version": "v1"}
        try:
            raw = http_json(f"{base}{path}{'&' if '?' in path else '?'}per_page=20", headers=auth, timeout=12)
        except urllib.error.HTTPError as exc:
            reasons = {401: "Unsplash did not accept the access key", 403: "Unsplash hourly limit reached, will retry", 404: "Unsplash has no such page"}
            raise ValueError(reasons.get(exc.code) or explain(exc)) from None
        rows = raw if isinstance(raw, list) else raw.get("results", [raw])
        wanted, pings = [], {}
        for r in rows:
            src = (r.get("urls") or {}).get("raw") or ""
            if urllib.parse.urlsplit(src).hostname != "images.unsplash.com":
                continue  # Unsplash+ photos carry a watermark without a subscription
            full = f"{src}{'&' if '?' in src else '?'}w=1600&h=1600&fit=max&fm=jpg&q=85"
            wanted.append((full, f"{(r.get('user') or {}).get('name') or ''} · Unsplash".strip(" ·")))
            pings[full] = (r.get("links") or {}).get("download_location") or ""
        if not wanted:
            raise ValueError("no free photos on that Unsplash page")
        new = [u for u, _ in wanted if not self._photo_path(u, "unsplash").exists()]
        got = self._download_all(wanted, "unsplash")
        for u in new:  # the API guidelines ask apps to report each photo they save, once
            if pings[u].startswith(base + "/") and self._photo_path(u, "unsplash").exists():
                try:
                    http_get(pings[u], headers=auth, timeout=6)
                except Exception:
                    break
        return got

    def _load_urls(self, urls: list[str], key: str) -> list[dict[str, str]]:
        """Direct image links and Unsplash pages, in the order given; raise only if nothing at all could be loaded."""
        out: list[dict[str, str]] = []
        first_error: Exception | None = None
        direct = [u for u in urls if unsplash_api_path(u) is None]
        pages = [u for u in urls if u not in direct]
        try:
            out += self._download_all([(u, "") for u in direct], "urls")
        except Exception as exc:
            first_error = exc
        for url in pages:
            path = unsplash_api_path(url)
            try:
                if not path:
                    raise ValueError("use an Unsplash topic, collection, search, profile or photo link")
                if not key:
                    raise ValueError("Unsplash pages need a free access key")
                out += self._load_unsplash(key, path)
            except Exception as exc:
                first_error = first_error or exc
        if first_error and not out:
            raise first_error
        return list({p["path"]: p for p in out}.values())

    def _load_gphotos(self, url: str) -> list[dict[str, str]]:
        page = http_get(url, timeout=15).decode("utf-8", "replace")
        found = re.findall(r"https://lh3\.googleusercontent\.com/pw/[A-Za-z0-9_\-]+", page) or re.findall(r"https://lh3\.googleusercontent\.com/[A-Za-z0-9_\-]{40,}", page)
        if not found:
            raise ValueError("no photos found; share the album with 'anyone with the link'")
        return self._download_all([(f"{u}=w1500-h1500", "") for u in list(dict.fromkeys(found))[:40]], "gphotos")

    def _load_art(self, query: str) -> list[dict[str, str]]:
        """Public-domain works from The Metropolitan Museum of Art's keyless Open Access API."""
        base = "https://collectionapi.metmuseum.org/public/collection"
        q = urllib.parse.urlencode({"hasImages": "true", "isPublicDomain": "true", "q": query or "landscape", "limit": 40})
        ids = http_json(f"{base}/v1.1/search?{q}", timeout=12).get("objectIDs") or []
        if not ids:
            raise ValueError("no artworks match that search")
        wanted = []
        for oid in ids[:24]:
            try:
                obj = http_json(f"{base}/v1/objects/{int(oid)}", timeout=10)
            except Exception:
                continue
            image = obj.get("primaryImageSmall")
            if obj.get("isPublicDomain") and image:
                who = " · ".join(p for p in (obj.get("artistDisplayName"), obj.get("objectDate")) if p)
                wanted.append((urllib.parse.quote(image, safe=":/%?=&"), f"{obj.get('title') or 'Untitled'}{' — ' + who if who else ''}"))
            if len(wanted) >= 14:
                break
        if not wanted:
            raise ValueError("no open-access images for that search")
        return self._download_all(wanted, "art")

    def _load_picsum(self) -> list[dict[str, str]]:
        page = 1 + int(time.time() // 86400) % 30
        rows = http_json(f"https://picsum.photos/v2/list?page={page}&limit=15", timeout=12)
        return self._download_all([(f"https://picsum.photos/id/{int(r['id'])}/1100/1486", f"{r.get('author', '')} · Unsplash") for r in rows], "picsum")

    def _photo_source(self, cfg: dict[str, Any]) -> str:
        source = cfg["photo_source"]
        if source != "auto":
            return source
        if self.list_local_photos():
            return "local"
        if cfg["gphotos_album_url"]:
            return "gphotos"
        if cfg["pexels_api_key"]:
            return "pexels"
        return "urls" if cfg["unsplash_urls"] else "art"

    def _photo_entry(self, cfg: dict[str, Any]) -> Entry | None:
        source = self._photo_source(cfg)
        if source == "pexels" and cfg["pexels_api_key"]:
            key, query = cfg["pexels_api_key"], cfg["pexels_query"]
            return self.cache.get(f"photo:pexels:{hashlib.sha256((key + query).encode()).hexdigest()[:12]}", lambda: self._load_pexels(key, query), 6 * 3600)
        if source == "gphotos" and cfg["gphotos_album_url"]:
            url = cfg["gphotos_album_url"]
            return self.cache.get(f"photo:gphotos:{hashlib.sha256(url.encode()).hexdigest()[:12]}", lambda: self._load_gphotos(url), 3600)
        if source == "urls" and cfg["unsplash_urls"]:
            urls, key = cfg["unsplash_urls"], cfg["unsplash_access_key"]
            return self.cache.get(f"photo:urls:{hashlib.sha256('|'.join([*urls, key]).encode()).hexdigest()[:12]}", lambda: self._load_urls(urls, key), 24 * 3600)
        if source == "art":
            query = cfg["art_query"]
            return self.cache.get(f"photo:art:{query.lower()}", lambda: self._load_art(query), 24 * 3600)
        if source == "picsum":
            return self.cache.get("photo:picsum", self._load_picsum, 24 * 3600)
        return None

    def photos(self, cfg: dict[str, Any]) -> list[dict[str, str]]:
        source = self._photo_source(cfg)
        if source == "local":
            pool = [{"path": str(p), "caption": cfg["photo_caption_text"].get(p.name, "")} for p in self.list_local_photos()]
        else:
            entry = self._photo_entry(cfg)
            pool = [p for p in (entry.value or []) if Path(p["path"]).exists()] if entry else []
        if cfg["photo_order"] == "random" and len(pool) > 2:
            # A shuffle that is stable for the day: every photo is shown once before any repeats.
            pool = sorted(pool, key=lambda p: p["path"])
            random.Random(f"{local_now(cfg):%Y-%m-%d}").shuffle(pool)
        return pool

    # --- status for the admin UI ---------------------------------------------------
    def status(self, cfg: dict[str, Any]) -> list[dict[str, Any]]:
        def row(kind: str, label: str, e: Entry | None, detail: str, item_id: str = "") -> dict[str, Any]:
            state = "loading"
            if e is None:
                state = "ok"
            elif e.error:
                state = "stale" if e.value is not None else "error"
            elif e.value is not None:
                state = "ok"
            return {"kind": kind, "id": item_id, "label": label, "state": state, "detail": e.error if e and e.error else detail,
                    "fetched_at": e.fetched_at if e else 0}

        rows = []
        w = self._weather(cfg)
        rows.append(row("weather", "Weather", w, f"{round(w.value['temp'])}° {w.value['condition']}" if w.value else ""))
        for s in cfg["stocks"]:
            e = self._stock(s)
            rows.append(row("stock", s, e, e.value["name"] if e.value else "", s))
        for c in cfg["calendars"]:
            e = self._calendar(cfg, c)
            rows.append(row("calendar", c["name"] or "Calendar", e, f"{len(e.value)} events in the next month" if e.value is not None else "", c["id"]))
        for f in cfg["feeds"]:
            e = self._feed(f)
            plain = bool(e.value) and not any(i.get("image") or self._article(i) for i in e.value)
            rows.append(row("feed", f["name"] or "Feed", e, f"{len(e.value)} headlines" + (". This feed has no pictures" if plain else "") if e.value is not None else "", f["id"]))
        source = self._photo_source(cfg)
        names = {"local": "your uploads", "gphotos": "Google Photos album", "pexels": "Pexels", "urls": "image links", "art": "The Met, open access", "picsum": "Unsplash via Picsum"}
        entry = self._photo_entry(cfg)
        count = len(self.photos(cfg))
        r = row("photos", "Photos", entry, f"{count} from {names[source]}" if count else "nothing to show yet")
        if entry is None and not count:
            r["state"] = "error"
            r["detail"] = {"pexels": "add a Pexels API key", "gphotos": "add a shared album link", "urls": "add image links", "local": "upload a photo"}.get(source, "")
        rows.append(r)
        return rows
