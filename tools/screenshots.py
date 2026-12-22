"""Draw the README pictures with made-up data, so nothing personal can end up in them.

    .venv/bin/python tools/screenshots.py docs/images [photo.jpg]
"""

from __future__ import annotations

import os
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

_TMP = tempfile.TemporaryDirectory()
os.environ.update(KD_CONFIG_PATH=f"{_TMP.name}/config.json", KD_PHOTOS_DIR=f"{_TMP.name}/photos", KD_CACHE_DIR=f"{_TMP.name}/cache")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PIL import Image, ImageDraw  # noqa: E402

import renderer  # noqa: E402
import storage  # noqa: E402

TZ = ZoneInfo("Europe/London")
NOW = datetime(2026, 6, 16, 10, 8, 20, tzinfo=TZ)
URL = "http://192.168.1.10:8080"


def day(n: int) -> str:
    return (NOW.date() + timedelta(days=n)).isoformat()


def demo_config() -> dict:
    tasks = [("Send the June invoice", False, "high", day(0)), ("Pay the electricity bill", False, "normal", day(-1)), ("Book train tickets for the weekend", False, "normal", day(3)),
             ("Water the plants", False, "normal", ""), ("Read two chapters", False, "low", ""), ("Buy milk", True, "normal", "")]
    return {**storage.DEFAULT_CONFIG,
            "todos": [dict(id=f"t{i}", text=t, done=d, priority=p, due=u) for i, (t, d, p, u) in enumerate(tasks)],
            "habits": [dict(id="h1", text="Meditate", log=[day(-i) for i in range(9)]), dict(id="h2", text="Run 5 km", log=[day(-i) for i in (1, 3, 5, 6)]),
                       dict(id="h3", text="No sugar", log=[day(-i) for i in range(1, 5)]), dict(id="h4", text="Read before bed", log=[day(0), day(-2)])],
            "calendars": [dict(id="c", name="Work", url="https://example.org/a.ics")], "feeds": [dict(id="f", name="Example", url="https://example.org/rss")],
            "stocks": ["ACME", "GLOBEX", "INITECH", "HOOLI"],
            "note_title": "For Sam", "note_text": "Dinner's in the fridge. Back by nine, call if you need anything!",
            "world_clocks": [dict(id="1", label="New York", tz="America/New_York"), dict(id="2", label="Tokyo", tz="Asia/Tokyo"), dict(id="3", label="Sydney", tz="Australia/Sydney")],
            "countdowns": [dict(id="1", label="Summer trip", date=day(12)), dict(id="2", label="Release day", date=day(47))],
            "daily_history": True}


def demo_data() -> dict:
    def event(d: int, hour: int, minute: int, length: int, title: str, place: str = "", all_day: bool = False) -> dict:
        start = datetime(2026, 6, 16, hour, minute, tzinfo=TZ) + timedelta(days=d)
        return dict(title=title, location=place, start=start.isoformat(), end=(start + timedelta(minutes=length)).isoformat(), all_day=all_day, calendar="Work")

    hours = [dict(at=(NOW + timedelta(hours=i)).strftime("%Y-%m-%dT%H:00"), temp=round(21 - abs(i - 5) * 0.7), pop=65 if i in (7, 8) else 5,
                  icon=("sun", "partly", "partly", "cloud", "rain")[min(4, max(0, i) // 2)]) for i in range(-3, 30)]
    days = [dict(date=day(i), temp_min=11 + i % 3, temp_max=21 + (i * 2) % 5, pop=(65, 10, 0, 20, 80, 30, 5)[i], icon=("partly", "sun", "sun", "partly", "rain", "cloud", "sun")[i],
                 sunrise="04:43", sunset="21:20", uv=6) for i in range(7)]
    stocks = []
    for symbol, name, price, pct, series in (("ACME", "Acme Corporation", 342.01, 1.26, [30, 32, 31, 35, 34, 38, 41]), ("GLOBEX", "Globex", 118.4, -0.84, [50, 49, 51, 47, 46, 44, 45]),
                                             ("INITECH", "Initech", 27.95, 0.31, [20, 21, 20, 20, 22, 21, 22]), ("HOOLI", "Hooli", 903.2, 2.1, [60, 58, 63, 66, 65, 70, 74])):
        stocks.append(dict(symbol=symbol, label=symbol, name=name, price=price, change=price * pct / 100, change_pct=pct, currency_symbol="$", series=series, session=[0, 0], high=price * 1.01, low=price * 0.98))
    headlines = [("Hokusai’s gamecocks go on show at the town museum", "The print comes out of storage for the first time in thirty years."),
                 ("City opens its first car-free quarter after a ten-year plan", "Shops report busier streets, and the bus network now reaches every corner of the old town."),
                 ("Researchers map a coral reef with a fleet of paper-thin robots", "The devices drift with the current and dissolve within a month."),
                 ("A library that lends tools turns ten", ""), ("पहाड़ों में फिर चली पुरानी छोटी रेल", ""),
                 ("Night trains return to the coast this summer", "Three routes start in July, with bicycles welcome on all of them."),
                 ("Bakers revive a wheat that almost disappeared", ""), ("Amateur astronomers spot a new comet", ""), ("Why the best notebooks are the boring ones", "")]
    return dict(weather=dict(temp=18.4, feels_like=17, condition="Partly cloudy", icon="partly", wind=11, wind_unit="km/h", humidity=62, units="C", hours=hours, days=days, city="London", fetched_at=NOW.timestamp()),
                stocks=stocks, agenda_ready=True,
                agenda=[event(0, 0, 0, 1440, "Design week", all_day=True), event(0, 10, 45, 45, "Product review", "Room 4"), event(0, 14, 0, 30, "Catch-up with Priya", "Video call"),
                        event(0, 19, 30, 120, "Dinner with friends", "Riverside"), event(1, 9, 30, 15, "Stand-up"), event(1, 14, 0, 60, "Quarterly planning", "Boardroom"), event(3, 11, 0, 60, "Dentist")],
                news=[dict(title=t, summary=s, source=("Daily Example", "The Sample")[i % 2], time=NOW.timestamp() - 1500 * (i + 1)) for i, (t, s) in enumerate(headlines)],
                history=[dict(year=1884, text="The first purpose-built roller coaster in the United States opens at Coney Island."),
                         dict(year=1903, text="The Ford Motor Company is incorporated."),
                         dict(year=1963, text="Valentina Tereshkova becomes the first woman in space.")])


def framed(img: Image.Image) -> Image.Image:
    """The picture inside a plain e-reader body."""
    img = img.convert("RGB")
    side, foot = 90, 150 if img.height > img.width else 90
    body = Image.new("RGBA", (img.width + side * 2, img.height + side + foot), (0, 0, 0, 0))
    ImageDraw.Draw(body).rounded_rectangle((0, 0, body.width - 1, body.height - 1), 60, fill=(34, 34, 36, 255))
    body.paste(img, (side, side))
    return body


def main() -> None:
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "docs/images")
    out.mkdir(parents=True, exist_ok=True)
    photo = dict(path=str(Path(sys.argv[2]).resolve()), caption=sys.argv[3] if len(sys.argv) > 3 else "") if len(sys.argv) > 2 else None
    cfg, data = demo_config(), demo_data()
    if photo:
        data["news"][0]["picture"] = photo["path"]
    made = {}

    def shot(name: str, screen: str, **kw) -> None:
        conf = {**cfg, **kw.pop("cfg", {})}
        img, _ = renderer.render(screen, conf, data, NOW, server_url=URL, device={"battery": 82, "charging": False}, photo=photo, focus=dict(phase="work", running=True, remaining=1122, total=1500, round=2, ends_at=NOW.timestamp() + 1122), **kw)
        made[name] = img.convert("L")
        made[name].resize((img.width // 2, img.height // 2), Image.Resampling.LANCZOS).save(out / f"{name}.png", optimize=True)

    for screen in ("dashboard", "weather", "agenda", "todos", "habits", "focus", "stocks", "news", "daily", "note", "world"):
        shot(screen, screen)
    for style in storage.VALID_CLOCK_STYLES:
        shot(f"clock-{style}", "clock", cfg={"clock_style": style})
    shot("news-big", "news", cfg={"news_layout": "single"})
    shot("dashboard-dark", "dashboard", dark=True)
    shot("dashboard-landscape", "dashboard", orientation="landscape")
    if photo:
        shot("photo", "photo")

    trio = [framed(made[n]) for n in ("photo" if photo else "clock-bold", "dashboard", "todos")]
    gap = 110
    hero = Image.new("RGBA", (sum(i.width for i in trio) + gap * 4, trio[0].height + gap * 2), (236, 236, 232, 255))
    x = gap
    for img in trio:
        hero.alpha_composite(img, (x, gap))
        x += img.width + gap
    hero.convert("RGB").resize((1600, round(hero.height * 1600 / hero.width)), Image.Resampling.LANCZOS).save(out / "hero.png", optimize=True)
    print(f"{len(made) + 1} pictures in {out}")


if __name__ == "__main__":
    main()
