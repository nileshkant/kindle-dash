"""Shared fixtures. Importing this first points every path at a throwaway folder, so tests never touch real data."""

from __future__ import annotations

import atexit
import copy
import os
import shutil
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="kindle-dash-test-"))
atexit.register(shutil.rmtree, TMP, ignore_errors=True)
os.environ.update(KD_CONFIG_PATH=str(TMP / "config.json"), KD_PHOTOS_DIR=str(TMP / "photos"), KD_CACHE_DIR=str(TMP / "cache"))
for name in ("PEXELS_API_KEY", "UNSPLASH_ACCESS_KEY", "GPHOTOS_ALBUM_URL", "KD_TOKEN", "KD_ALLOWED_HOSTS", "KD_PUBLIC_URL"):
    os.environ.pop(name, None)
sys.path.insert(0, str(ROOT))

from PIL import Image, ImageDraw  # noqa: E402

import storage  # noqa: E402

TZ = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 12, 22, 16, 8, 20, tzinfo=TZ)


def day(n: int) -> str:
    return (NOW.date() + timedelta(days=n)).isoformat()


def config(**patch):
    cfg = copy.deepcopy(storage.DEFAULT_CONFIG)
    cfg["timezone"] = "Asia/Kolkata"  # half-hour offset: catches time zone mistakes that whole hours hide
    cfg.update(patch)
    return cfg


def rich_config(**patch):
    base = dict(
        todos=[dict(id=f"t{i}", text=t, done=d, priority=p, due=u) for i, (t, d, p, u) in enumerate([
            ("Send the invoice", False, "high", day(0)), ("Pay the bill", False, "normal", day(-1)),
            ("A very long task that has to wrap onto a second line because it keeps going and going and going", False, "normal", day(3)), ("Done already", True, "low", "")])],
        habits=[dict(id="h1", text="Meditate", log=[day(-i) for i in range(9)]), dict(id="h2", text="Run", log=[])],
        calendars=[dict(id="c", name="Work", url="https://example.org/a.ics")], feeds=[dict(id="f", name="Feed", url="https://example.org/rss")],
        note_text="Dinner's in the fridge", world_clocks=[dict(id="1", label="London", tz="Europe/London"), dict(id="2", label="", tz="America/Los_Angeles")],
        countdowns=[dict(id="1", label="Trip", date=day(12)), dict(id="2", label="Today", date=day(0)), dict(id="3", label="Past", date=day(-3))])
    return config(**{**base, **patch})


def sample_data():
    def event(d, hour, minutes, title, all_day=False):
        start = datetime(2026, 12, 22, hour, 0, tzinfo=TZ) + timedelta(days=d)
        return dict(title=title, location="Room 4", start=start.isoformat(), end=(start + timedelta(minutes=minutes)).isoformat(), all_day=all_day, calendar="Work")

    hours = [dict(at=(NOW + timedelta(hours=i)).strftime("%Y-%m-%dT%H:00"), temp=28 - i % 9, pop=60 if i == 5 else 0, icon="sun") for i in range(-3, 30)]
    days = [dict(date=day(i), temp_min=15 + i, temp_max=27 + i, pop=10 * i, icon="cloud", sunrise="06:40", sunset="17:59", uv=7) for i in range(7)]
    return dict(
        weather=dict(temp=27.2, feels_like=26, condition="Mostly clear", icon="sun", wind=12, wind_unit="km/h", humidity=35, units="C", hours=hours, days=days, fetched_at=NOW.timestamp()),
        stocks=[dict(symbol=s, label=s, name=s + " Inc", price=p, change=1.0, change_pct=c, currency_symbol=cur, series=[1, 3, 2, 5], session=[0, 0], high=p, low=p)
                for s, p, c, cur in (("AAPL", 342.01, 1.26, "$"), ("NIFTY 50", 25465.0, -0.38, ""), ("INR", 88.2, 0.0, "₹"))],
        agenda=[event(0, 0, 1440, "Design week", True), event(0, 16, 45, "Review"), event(1, 9, 30, "Standup"), *[event(2 + i, 10, 60, f"Event {i}") for i in range(12)]],
        agenda_ready=True, news=[dict(title=f"Headline number {i} that runs on for a little while", summary="Summary text." if i % 2 else "", source="BBC", time=NOW.timestamp() - i * 900) for i in range(20)],
        history=[dict(year=1900 + i * 20, text="Something happened, and then something else.") for i in range(5)])


def picture(path: Path, size=(900, 1200), shade=90, **save) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", size, (shade, shade, shade + 30))
    ImageDraw.Draw(img).ellipse((200, 200, 600, 600), fill=(240, 220, 160))
    img.save(path, **save)
    return path


class FakeHub:
    """Stands in for DataHub: instant, offline, deterministic."""

    def __init__(self, photos=()):
        self.pool = [{"path": str(p), "caption": ""} for p in photos]
        self.refreshed = 0

    def collect(self, need, cfg, timeout=3.5):
        return sample_data()

    def photos(self, cfg):
        return self.pool

    def list_local_photos(self):
        folder = storage.PHOTOS_DIR
        return sorted(folder.glob("*.jpg")) if folder.exists() else []

    def status(self, cfg):
        return []

    def refresh_all(self):
        self.refreshed += 1


__all__ = ["NOW", "ROOT", "TMP", "TZ", "FakeHub", "config", "date", "day", "picture", "rich_config", "sample_data", "storage"]
