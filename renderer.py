"""All Kindle Dash screens, for portrait 1072x1448 and landscape 1448x1072.

`render(...)` is a pure function of its inputs (including the clock), which keeps it testable and lets
the server diff consecutive frames to refresh only the pixels that changed.

Type sizes are chosen for a 300 ppi panel read from a desk: 27 px is about 2.3 mm tall.
"""

from __future__ import annotations

import calendar as calmod
import math
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

from PIL import Image

import photo as photos
import qr
from eink import (FAINT, FILL, INK, MUTE, PAPER, RULE, SOFT, Canvas, clean_text, encode_png, fit_size, invert, is_complex, leading_for, text_width,
                  to_16_gray, truncate, wrap)
from feeds import quote_for
from storage import habit_streak

WIDTH, HEIGHT = 1072, 1448


@dataclass
class Frame:
    """Everything a screen needs to draw itself, and what it reports back."""
    c: Canvas
    cfg: dict[str, Any]
    now: datetime
    data: dict[str, Any]
    page: int = 0
    device: dict[str, Any] = field(default_factory=dict)
    focus: dict[str, Any] | None = None
    photo: dict[str, str] | None = None
    server_url: str = ""
    screen: str = ""
    pages: int = 1
    touch: list[dict[str, Any]] = field(default_factory=list)
    dark: bool = False
    next_change: int = 0  # seconds until this frame would look different; 0 = only when data changes

    @property
    def w(self) -> int:
        return self.c.w

    @property
    def h(self) -> int:
        return self.c.h

    @property
    def land(self) -> bool:
        return self.c.w > self.c.h

    @property
    def m(self) -> int:
        return 60

    def tap(self, action: str, x1: float, y1: float, x2: float, y2: float) -> None:
        self.touch.append({"action": action, "x1": max(0, int(x1)), "y1": max(0, int(y1)), "x2": min(self.w, int(x2)), "y2": min(self.h, int(y2))})

    def picture(self, path: str | None, x: float, y: float, w: float, h: float) -> bool:
        """Draw a photograph inside a screen. False when there is none."""
        img = photos.CACHE.get(Path(path), round(w), round(h), "auto", "fill", self.cfg["photo_dither"]) if path else None
        if img is None:
            return False
        self.c.img.paste(invert(img) if self.dark else img, (round(x), round(y)))  # dark mode inverts the finished frame
        return True

    def paginate(self, items: list[Any], per_page: int) -> list[Any]:
        per_page = max(1, per_page)
        self.pages = max(1, math.ceil(len(items) / per_page))
        self.page %= self.pages
        return items[self.page * per_page:(self.page + 1) * per_page]


# --- formatting -----------------------------------------------------------------

def fmt_time(dt: datetime, cfg: dict[str, Any], suffix: bool = True) -> str:
    if cfg["time_format"] == "24h":
        return f"{dt:%H:%M}"
    return f"{dt.hour % 12 or 12}:{dt:%M}" + (f" {dt:%p}" if suffix else "")


def fmt_hour(dt: datetime, cfg: dict[str, Any]) -> str:
    return f"{dt:%H}:00" if cfg["time_format"] == "24h" else f"{dt.hour % 12 or 12} {dt:%p}"


def fmt_clock(hhmm: str, cfg: dict[str, Any]) -> str:
    try:
        return fmt_time(datetime.strptime(hhmm, "%H:%M"), cfg)
    except ValueError:
        return "—"


def fmt_date(dt: date, fmt: str = "{wd} {d} {mon}") -> str:
    return fmt.format(wd=f"{dt:%A}", wds=f"{dt:%a}", d=dt.day, mon=f"{dt:%B}", mons=f"{dt:%b}", y=dt.year)


def fmt_temp(v: Any, unit: str = "") -> str:
    return "—" if v is None else f"{round(float(v))}°{unit}"


def fmt_price(v: Any, cur: str) -> str:
    if v is None:
        return "—"
    v = float(v)
    if abs(v) >= 10000:
        return f"{cur}{v:,.0f}"
    return f"{cur}{v:,.2f}" if abs(v) >= 1 else f"{cur}{v:.4f}"


def fmt_pct(v: Any) -> str:
    if v is None:
        return "—"
    return "0.00%" if abs(v) < 0.005 else f"{v:+.2f}%".replace("-", "−")


def rel_day(d: date, today: date) -> str:
    delta = (d - today).days
    if delta == 0:
        return "Today"
    if delta == 1:
        return "Tomorrow"
    if delta == -1:
        return "Yesterday"
    return f"{d:%A}" if 1 < delta < 7 else fmt_date(d, "{wds} {d} {mons}")


def greeting(now: datetime) -> str:
    return "Good night" if now.hour < 4 or now.hour >= 22 else "Good morning" if now.hour < 12 else "Good afternoon" if now.hour < 17 else "Good evening"


def upcoming_hours(weather: dict[str, Any], now: datetime, count: int = 12) -> list[dict[str, Any]]:
    """Hourly rows from the current hour on, recomputed at draw time so cached weather never shows the past."""
    cut = f"{now:%Y-%m-%dT%H}"
    return [h for h in weather.get("hours") or [] if h["at"][:13] >= cut and h.get("temp") is not None][:count]


def upcoming_days(weather: dict[str, Any], now: datetime) -> list[dict[str, Any]]:
    return [d for d in weather.get("days") or [] if d["date"] >= f"{now:%Y-%m-%d}"]


def weather_insight(weather: dict[str, Any], now: datetime, cfg: dict[str, Any]) -> str:
    """The one sentence about today's weather that is actually worth reading."""
    hours, days = upcoming_hours(weather, now), upcoming_days(weather, now)
    words = {"snow": "Snow", "storm": "Storms", "rain": "Rain"}
    word = words.get(weather.get("icon", ""))

    def hour(h: dict[str, Any]) -> str:
        return fmt_hour(datetime.fromisoformat(h["at"]), cfg)

    if word:
        dry = next((h for h in hours[1:] if h["pop"] < 30), None)
        return f"{word} easing around {hour(dry)}" if dry else f"{word} for the rest of the day"
    wet = next((h for h in hours[1:] if h["pop"] >= 50), None)
    if wet:
        return f"{words.get(wet['icon'], 'Rain')} likely around {hour(wet)}"
    if now.hour < 14 and days and (days[0].get("uv") or 0) >= 8:
        return f"Strong sun today, UV {round(days[0]['uv'])}"
    if len(days) > 1 and days[0].get("temp_max") is not None and days[1].get("temp_max") is not None:
        delta = days[1]["temp_max"] - days[0]["temp_max"]
        if abs(delta) >= (5 if weather.get("units") == "F" else 3):
            return f"{'Warmer' if delta > 0 else 'Cooler'} tomorrow, {fmt_temp(days[1]['temp_max'])}"
        if days[1]["pop"] >= 60:
            return "Dry now, rain likely tomorrow"
    return "Dry for the next 12 hours" if hours else ""


def sort_todos(todos: list[dict[str, Any]], today: date) -> list[dict[str, Any]]:
    rank = {"high": 0, "normal": 1, "low": 2}

    def key(t: dict[str, Any]) -> tuple[Any, ...]:
        due_now = bool(t["due"]) and t["due"] <= today.isoformat()
        return t["done"], not due_now, rank[t["priority"]], t["due"] or "9999"

    return sorted(todos, key=key)


def due_label(todo: dict[str, Any], today: date) -> str:
    if not todo["due"] or todo["done"]:
        return ""
    due = date.fromisoformat(todo["due"])
    if due < today:
        return "Overdue"
    return rel_day(due, today) if (due - today).days < 7 else fmt_date(due, "{d} {mons}")


def event_times(ev: dict[str, Any]) -> tuple[datetime, datetime]:
    return datetime.fromisoformat(ev["start"]), datetime.fromisoformat(ev["end"])


def future_events(f: Frame, days: int = 31) -> list[dict[str, Any]]:
    out = []
    horizon = f.now + timedelta(days=days)
    for ev in f.data.get("agenda") or []:
        start, end = event_times(ev)
        if start <= horizon and (end > f.now or (start == end and start > f.now - timedelta(minutes=15))):
            out.append(ev)
    return out


# --- shared chrome ----------------------------------------------------------------

def header(f: Frame, title: str, right: str = "") -> int:
    """Masthead with heavy rule. Returns the y where content may start."""
    c, m, y = f.c, f.m, 86
    x2 = f.w - m
    if f.device.get("battery") is not None:
        x2 -= c.battery(x2, y - 10, int(f.device["battery"]), bool(f.device.get("charging"))) + 26
    used = c.label(m, y, title, 30)
    if right:
        c.text(x2, y, right, "medium", 30, fill=SOFT, align="r", max_w=x2 - m - used - 30)
    c.rule(m, 108, f.w - m, INK, 4)
    return 112


def footer(f: Frame, left: str = "") -> int:
    """Playlist dots, page count and an optional note. Returns the y where content must stop."""
    c, y = f.c, f.h - 44
    playlist = f.device.get("ring") or f.cfg["playlist"]
    if left:
        c.text(f.m, y + 9, left, "medium", 25, fill=MUTE, max_w=f.w // 2 - 160)
    if len(playlist) > 1 and f.screen in playlist:
        gap = 30
        x = f.w / 2 - (len(playlist) - 1) * gap / 2
        for i, s in enumerate(playlist):
            if s == f.screen:
                c.circle(x + i * gap, y, 9)
            else:
                c.circle(x + i * gap, y, 6, fill=FAINT)
    if f.pages > 1:
        c.text(f.w - f.m, y + 9, f"{f.page + 1} of {f.pages}  ↕", "medium", 25, fill=MUTE, align="r")
    return f.h - 84


def section(f: Frame, x: float, y: float, w: float, title: str, right: str = "") -> float:
    """Section label with a rule under it. Returns the y below the rule."""
    f.c.label(x, y + 26, title)
    if right:
        f.c.text(x + w, y + 26, right, "medium", 27, fill=MUTE, align="r")
    f.c.rule(x, y + 42, x + w, INK, 3)
    return y + 46


def draw_qr(c: Canvas, x: float, y: float, size: int, text: str) -> int:
    grid = qr.matrix(text)
    cell = max(2, size // (len(grid) + 8))
    side = cell * (len(grid) + 8)
    c.d.rectangle([x, y, x + side, y + side], fill=PAPER)
    for r, row in enumerate(grid):
        for col, dark in enumerate(row):
            if dark:
                px, py = x + (col + 4) * cell, y + (r + 4) * cell
                c.d.rectangle([px, py, px + cell - 1, py + cell - 1], fill=INK)
    return side


def empty_state(f: Frame, title: str, hint: str, tab: str = "") -> None:
    """Never a dead end: say what is missing and let a phone open the right settings page."""
    c, cx = f.c, f.w / 2
    url = f"{f.server_url}/{'#' + tab if tab else ''}" if f.server_url else ""
    size = 330 if url else 0
    total = 60 + size + 130
    y = (f.h - total) / 2
    if url:
        side = cell_side(url, size)
        draw_qr(c, round(cx - side / 2), round(y), size, url)
        y += side + 70
    c.text(cx, y, title, "bold", 46, align="c")
    c.para(cx, y + 58, hint, "medium", 32, min(f.w - 2 * f.m, 860), 3, fill=SOFT, align="c")


def cell_side(text: str, size: int) -> int:
    n = len(qr.matrix(text)) + 8
    return max(2, size // n) * n


# --- reusable blocks (dashboard widgets and full screens share these) ----------------

def todo_row(f: Frame, t: dict[str, Any], x: float, y: float, w: float, h: float, size: int, lines: int = 1, box: int = 40) -> None:
    c, today = f.c, f.now.date()
    cy = y + h / 2
    c.checkbox(x, cy, box, t["done"], heavy=t["priority"] == "high")
    f.tap(f"todo:{t['id']}", x - 14, y, x + w + 14, y + h)
    tx, right = x + box + 26, x + w
    due = due_label(t, today)
    if due == "Overdue":
        right -= c.pill(right, cy, due, 25, align="r") + 20
    elif due:
        right -= c.vtext(right, cy, due, "medium", 27, fill=SOFT, align="r") + 20
    elif t["priority"] == "high" and not t["done"]:
        right -= c.vtext(right, cy, "!", "heavy", size + 6, align="r") + 20
    style = "regular" if t["done"] else "demi" if t["priority"] == "high" else "medium"
    fill = FAINT if t["done"] else INK
    parts = wrap(clean_text(t["text"]), style, size, int(right - tx), lines)
    step = round(size * 1.22)
    ty = cy + size * 0.355 - (len(parts) - 1) * step / 2
    for i, line in enumerate(parts):
        width = c.text(tx, ty + i * step, line, style, size, fill=fill)
        if t["done"]:
            c.rule(tx, ty + i * step - size * 0.27, tx + width, FAINT, 3)


def event_row(f: Frame, ev: dict[str, Any], x: float, y: float, w: float, h: float, show_day: bool, size: int = 36, detail: bool = False) -> None:
    c = f.c
    start, end = event_times(ev)
    live = start <= f.now < end and not ev["all_day"]
    if live:
        c.round_rect((x, y + 14, x + 8, y + h - 14), 4, fill=INK)
    col = 208
    cy = y + h / 2
    day = max(start.date(), f.now.date())
    when = "Now" if live else "All day" if ev["all_day"] else fmt_time(start, f.cfg)
    if show_day and day != f.now.date():
        c.text(x + (24 if live else 0), cy - 5, f"{day:%a} {day.day}", "bold", 29)
        c.text(x + (24 if live else 0), cy + 27, when, "medium", 26, fill=SOFT)
    else:
        c.vtext(x + (24 if live else 0), cy, when, "bold", 32)
    sub = ""
    if detail:
        span = "" if ev["all_day"] or end <= start else f"until {fmt_time(end, f.cfg)}"
        sub = " · ".join(p for p in (span, clean_text(ev["location"]), clean_text(ev["calendar"])) if p)
    title = clean_text(ev["title"])
    if sub:
        c.text(x + col, cy - 6, title, "demi", size, max_w=int(w - col))
        c.text(x + col, cy + 32, sub, "regular", 27, fill=SOFT, max_w=int(w - col))
    else:
        c.vtext(x + col, cy, title, "demi", size, max_w=int(w - col))


def habit_row(f: Frame, h: dict[str, Any], x: float, y: float, w: float, rh: float, days: int, size: int = 38) -> None:
    c, today = f.c, f.now.date()
    f.tap(f"habit:{h['id']}", x - 14, y, x + w + 14, y + rh)
    cy = y + rh / 2
    done, step, r = set(h["log"]), 58, 20
    cells_w = days * step
    streak = habit_streak(h["log"], today)
    left_w = int(w - cells_w - 24)
    c.vtext(x, cy - (20 if rh >= 96 else 0), clean_text(h["text"]), "demi", size, max_w=left_w)
    if rh >= 96:
        c.vtext(x, cy + 24, f"{streak} day streak" if streak > 1 else "Done today" if today.isoformat() in done else "Tap to tick today", "medium", 27, fill=SOFT)
    for i in range(days):
        d = today - timedelta(days=days - 1 - i)
        cx = x + w - cells_w + i * step + step / 2 + 6
        if d.isoformat() in done:
            c.circle(cx, cy, r)
            if d == today:
                c.stroke([(cx - 9, cy + 1), (cx - 2, cy + 8), (cx + 10, cy - 7)], 5, PAPER)
        else:
            c.circle(cx, cy, r, fill=PAPER, outline=INK if d == today else FAINT, width=5 if d == today else 3)


def forecast_strip(f: Frame, x: float, y: float, w: float, days: list[dict[str, Any]], h: int = 168) -> None:
    c = f.c
    c.round_rect((x, y, x + w, y + h), 22, fill=FILL)
    col = w / max(1, len(days))
    for i, d in enumerate(days):
        cx = x + col * (i + 0.5)
        name = "Today" if d["date"] == f"{f.now:%Y-%m-%d}" else f"{date.fromisoformat(d['date']):%a}"
        k = h / 168
        c.text(cx, y + 42 * k, name, "bold", 27, align="c")
        c.icon(cx, y + 86 * k, round(64 * k), d["icon"])
        hi, lo = fmt_temp(d["temp_max"]), fmt_temp(d["temp_min"])
        size, gap = (31, 12) if col > 150 else (27, 8)
        wh, wl = text_width(hi, "bold", size), text_width(lo, "medium", size)
        sx = cx - (wh + gap + wl) / 2
        c.text(sx, y + 146 * k, hi, "bold", size)
        c.text(sx + wh + gap, y + 146 * k, lo, "medium", size, fill=SOFT)


def quote_columns(f: Frame, x: float, y: float, w: float, stocks: list[dict[str, Any]]) -> None:
    c = f.c
    col = w / len(stocks)
    for i, s in enumerate(stocks):
        cx = x + i * col + (18 if i else 0)
        inner = int(col - (36 if i else 18))
        if i:
            c.vrule(x + i * col, y + 8, y + 126)
        c.text(cx, y + 34, s["label"], "bold", 28, max_w=inner)
        price = fmt_price(s["price"], s["currency_symbol"])
        c.text(cx, y + 78, price, "demi", fit_size(price, "demi", inner, (37, 34, 31, 28, 25)))
        pct = s["change_pct"]
        if pct is not None:
            up = pct >= 0
            tri = [(cx, y + 120), (cx + 18, y + 120), (cx + 9, y + 104)] if up else [(cx, y + 104), (cx + 18, y + 104), (cx + 9, y + 120)]
            c.polygon(tri, INK)
            c.text(cx + 27, y + 121, fmt_pct(pct), "bold", 27)


# --- dashboard -----------------------------------------------------------------------

@dataclass
class Widget:
    draw: Callable[[float, float, float, float, int], None]  # x, y, w, h, rows
    base: int                                                 # height without rows
    row: int = 0
    wanted: int = 0
    minimum: int = 0


def _dash_widget(f: Frame, name: str, compact: bool) -> Widget | None:
    c, cfg, today = f.c, f.cfg, f.now.date()

    if name == "weather":
        wx = f.data.get("weather")
        if not wx:
            return None
        days = upcoming_days(wx, f.now)[:5]

        def weather(x: float, y: float, w: float, h: float, rows: int) -> None:
            f.tap("goto:weather", x, y, x + w, y + h)
            k = 0.78 if compact else 1.0
            c.icon(x + 66 * k, y + 74 * k, round(148 * k), wx["icon"])
            tw = c.text(x + 158 * k, y + 124 * k, fmt_temp(wx["temp"]), "heavy", round(128 * k))
            tx = x + 158 * k + tw + 26
            room = int(x + w - tx)
            ty = y + (40 if compact else 66)
            c.text(tx, ty, wx["condition"], "bold", fit_size(wx["condition"], "bold", room, (42, 38, 34, 30)), max_w=room)
            lines = wrap(weather_insight(wx, f.now, cfg), "medium", 31, room, 1 if compact and room > 500 else 2)
            for i, line in enumerate(lines):
                c.text(tx, ty + 44 + i * 37, line, "medium", 31, fill=SOFT)
            if days:
                forecast_strip(f, x, y + (128 if compact else 178), w, days, 160 if compact else 168)

        head, strip = (128, 160) if compact else (178, 168)
        return Widget(weather, head + strip if days else head - 8)

    if name == "agenda":
        if not cfg["calendars"]:
            return None
        events = future_events(f, 7)

        def agenda(x: float, y: float, w: float, h: float, rows: int) -> None:
            f.tap("goto:agenda", x, y, x + w, y + h)
            count = sum(1 for e in events if event_times(e)[0].date() <= today)
            y = section(f, x, y, w, "Up next", f"{count} today" if count else "")
            if not events:
                c.vtext(x, y + 40, "Nothing in the next week" if f.data.get("agenda_ready") else "Calendar is loading…", "medium", 34, fill=SOFT)
            for i, ev in enumerate(events[:rows]):
                event_row(f, ev, x, y + i * 80, w, 80, True)
                if i:
                    c.rule(x, y + i * 80, x + w)

        return Widget(agenda, 46, 80, max(1, min(5, len(events))), 1)

    if name == "todos":
        todos = [t for t in sort_todos(cfg["todos"], today)]
        left = sum(1 for t in todos if not t["done"])
        rh, lines = (98, 2) if f.land and len(todos) <= 5 else (76, 1)

        def tasks(x: float, y: float, w: float, h: float, rows: int) -> None:
            f.tap("goto:todos", x, y, x + w, y + 46)
            hidden = left - sum(1 for t in todos[:rows] if not t["done"])
            y = section(f, x, y, w, "To-do", f"{hidden} more" if hidden > 0 else f"{left} left" if left else "All done" if todos else "")
            if not todos:
                c.vtext(x, y + 38, "Nothing to do. Enjoy it.", "medium", 34, fill=SOFT)
            for i, t in enumerate(todos[:rows]):
                if i:
                    c.rule(x, y + i * rh, x + w)
                todo_row(f, t, x, y + i * rh, w, rh, 35, lines=lines)

        return Widget(tasks, 46, rh, max(1, min(12, len(todos))), 1)

    if name == "habits":
        if not cfg["habits"]:
            return None

        def habits(x: float, y: float, w: float, h: float, rows: int) -> None:
            f.tap("goto:habits", x, y, x + w, y + 46)
            done = sum(1 for hb in cfg["habits"] if today.isoformat() in hb["log"])
            y = section(f, x, y, w, "Habits", f"{done} of {len(cfg['habits'])} today")
            for i, hb in enumerate(cfg["habits"][:rows]):
                habit_row(f, hb, x, y + i * 74, w, 74, 7, 34)

        return Widget(habits, 46, 74, min(5, len(cfg["habits"])), 1)

    if name == "stocks":
        stocks = f.data.get("stocks") or []
        if not stocks:
            return None

        def markets(x: float, y: float, w: float, h: float, rows: int) -> None:
            f.tap("goto:stocks", x, y, x + w, y + h)
            n = max(1, min(len(stocks), int(w // 224), 6))
            y = section(f, x, y, w, "Markets", market_state(stocks[:n], f.now))
            quote_columns(f, x, y + 4, w, stocks[:n])

        return Widget(markets, 182)

    if name == "news":
        items = f.data.get("news") or []
        if not items:
            return None

        def headlines(x: float, y: float, w: float, h: float, rows: int) -> None:
            f.tap("goto:news", x, y, x + w, y + h)
            y = section(f, x, y, w, "Headlines")
            for i, it in enumerate(items[:rows]):
                if i:
                    c.rule(x, y + i * 104, x + w)
                title = clean_text(it["title"])
                tw = 140 if f.picture(it.get("picture"), x + w - 116, y + i * 104 + 13, 116, 80) else 0
                lines = wrap(title, "serif_demi", 35, int(w - tw), 2)
                gap = round(35 * leading_for(title, 1.17))
                base = y + i * 104 + (88 - gap if len(lines) == 2 else 64)
                for k, line in enumerate(lines):
                    c.text(x, base + k * gap, line, "serif_demi", 35)

        return Widget(headlines, 46, 104, min(4, len(items)), 1)

    if name == "note":
        text = clean_text(cfg["note_text"])
        if not text:
            return None

        def note(x: float, y: float, w: float, h: float, rows: int) -> None:
            f.tap("goto:note", x, y, x + w, y + h)
            y = section(f, x, y, w, clean_text(cfg["note_title"]) or "Note")
            c.para(x, y + 46, text, "serif", 37, int(w), rows, leading=1.24)

        return Widget(note, 56, 46, min(5, len(wrap(text, "serif", 37, 640 if f.land else 950))), 1)
    return None


def market_state(stocks: list[dict[str, Any]], now: datetime) -> str:
    sessions = [s["session"] for s in stocks if s["session"][1]]
    if not sessions:
        return ""
    ts = now.timestamp()
    live = sum(1 for a, b in sessions if a <= ts < b)
    return "Open" if live == len(sessions) else "Closed" if live == 0 else "Partly open"


def _stack(f: Frame, widgets: list[Widget], x: float, y: float, w: float, bottom: float, gap: int = 34) -> float:
    """Give every widget its minimum, then hand spare rows out in turn; drop from the end if space runs out."""
    widgets = list(widgets)
    while widgets:
        need = sum(wd.base + wd.row * wd.minimum for wd in widgets) + gap * (len(widgets) - 1)
        if need <= bottom - y or len(widgets) == 1:
            break
        widgets.pop()
    if not widgets:
        return y
    rows = [wd.minimum for wd in widgets]
    spare = bottom - y - sum(wd.base + wd.row * wd.minimum for wd in widgets) - gap * (len(widgets) - 1)
    grew = True
    while grew:
        grew = False
        for i, wd in enumerate(widgets):
            if wd.row and rows[i] < wd.wanted and spare >= wd.row:
                rows[i] += 1
                spare -= wd.row
                grew = True
    extra = min(38, spare / len(widgets)) if spare > 0 else 0
    for wd, n in zip(widgets, rows):
        height = wd.base + wd.row * n
        wd.draw(x, y, w, height, n)
        y += height + gap + extra
    return y


def _filler(f: Frame, x: float, y: float, w: float, bottom: float) -> None:
    """A quiet day leaves space; give it to the quote of the day instead of blank paper."""
    if bottom - y < 200:
        return
    c = f.c
    text, who = quote_for(f.now.date())
    size = next((s for s in (54, 48, 42, 37) if len(wrap(text, "serif", s, int(w), 12)) * s * 1.24 + 120 < bottom - y), 0)
    if not size:
        return
    lines = wrap(text, "serif", size, int(w), 12)
    ty = bottom - 70 - (len(lines) - 1) * size * 1.24
    c.rule(x, ty - size - 34, x + w)
    for line in lines:
        c.text(x, ty, line, "serif", size)
        ty += size * 1.24
    c.text(x, bottom - 14, who, "medium", 29, fill=MUTE, max_w=int(w))


def draw_dashboard(f: Frame) -> None:
    c, cfg, now, m = f.c, f.cfg, f.now, f.m
    f.next_change = 60 - now.second
    custom = cfg["display_title"]
    title = greeting(now) if custom in ("", "KINDLE DASH") else clean_text(custom)
    header(f, title, cfg["city"])
    bottom = footer(f)
    names = cfg["dashboard_widgets"]

    clock = fmt_time(now, cfg, suffix=False)
    ampm = "" if cfg["time_format"] == "24h" else f"{now:%p}"
    left_w = 640 if f.land else f.w - 2 * m
    size = 214 if f.land else 232
    base = 112 + 44 + round(size * 0.72)
    sun = "" if f.land else _sun_note(f)
    if f.land:
        beside, below = 0, 0
    else:  # the date stands beside the digits, the sun note beside AM or PM
        beside = max(text_width(f"{now:%A}", "bold", 46), text_width(f"{now.day} {now:%B}", "medium", 38)) + 28
        below = text_width(sun, "medium", 30) + 28 if sun else 0
    tail = text_width(ampm, "bold", 42) + 6 if ampm else 0
    while size > 140 and text_width(clock, "heavy", size) - 8 + max(beside, tail + below) > left_w:
        size -= 4  # "10:08 AM" is much wider than "4:08 PM"
    cw = c.text(m - 8, base, clock, "heavy", size)
    if ampm:
        c.text(m + cw + 6, base, ampm, "bold", 42, fill=SOFT)
    if f.land:
        y = base + 66
        c.text(m, y, fmt_date(now), "demi", 42)
        y += 44
    else:
        x2 = f.w - m
        c.text(x2, base - 106, f"{now:%A}", "bold", 46, align="r")
        c.text(x2, base - 52, f"{now.day} {now:%B}", "medium", 38, fill=SOFT, align="r")
        if sun:
            c.text(x2, base, sun, "medium", 30, fill=MUTE, align="r")
        y = base + 52

    if not f.land:
        crowded = sum(1 for n in names if _dash_widget(f, n, False)) > 3
        end = _stack(f, [wd for n in names if (wd := _dash_widget(f, n, crowded))], m, y - (8 if crowded else 0), left_w, bottom, 26 if crowded else 34)
        _filler(f, m, end, left_w, bottom)
        return
    right = [n for n in names if n not in ("weather", "stocks")]
    left = [n for n in names if n == "weather"]
    if "stocks" in names:
        (left if right else right).append("stocks")
    x2 = m + left_w + 48
    if right:
        c.vrule(m + left_w + 24, 140, bottom - 6)
        end = _stack(f, [wd for n in right if (wd := _dash_widget(f, n, False))], x2, 146, f.w - m - x2, bottom)
        _filler(f, x2, end, f.w - m - x2, bottom)
    end = _stack(f, [wd for n in left if (wd := _dash_widget(f, n, False))], m, y, left_w, bottom)
    if not right:
        _filler(f, m, end, left_w, bottom)


def _sun_note(f: Frame) -> str:
    days = upcoming_days(f.data.get("weather") or {}, f.now)
    if not days:
        return ""
    cur = f"{f.now:%H:%M}"
    if days[0]["sunrise"] and cur < days[0]["sunrise"]:
        return f"Sunrise {fmt_clock(days[0]['sunrise'], f.cfg)}"
    if days[0]["sunset"] and cur < days[0]["sunset"]:
        return f"Sunset {fmt_clock(days[0]['sunset'], f.cfg)}"
    return f"Sunrise {fmt_clock(days[1]['sunrise'], f.cfg)}" if len(days) > 1 and days[1]["sunrise"] else ""


# --- clock ---------------------------------------------------------------------------

_NUM = ["twelve", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve"]
_PAST = {5: "five past", 10: "ten past", 15: "quarter past", 20: "twenty past", 25: "twenty-five past", 30: "half past"}
_TO = {35: "twenty-five to", 40: "twenty to", 45: "quarter to", 50: "ten to", 55: "five to"}


def time_in_words(now: datetime) -> list[str]:
    total = (now.hour * 60 + now.minute + 2) // 5 * 5
    hour, minute = total // 60 % 24, total % 60
    if minute == 0:
        return ["It’s", "midnight"] if hour == 0 else ["It’s", "noon"] if hour == 12 else ["It’s", _NUM[hour % 12], "o’clock"]
    lead, hr = (_PAST[minute], hour) if minute in _PAST else (_TO[minute], hour + 1)
    return ["It’s", lead, _NUM[hr % 12]]


def _clock_context(f: Frame) -> str:
    """One quiet line under the clock: the next event if there is one soon, else the weather."""
    for ev in future_events(f, 1):
        start, _ = event_times(ev)
        if not ev["all_day"] and start > f.now and start - f.now < timedelta(hours=12):
            return f"{fmt_time(start, f.cfg)}  {clean_text(ev['title'])}"
    return ""


def draw_clock(f: Frame) -> None:
    c, cfg, now, cx = f.c, f.cfg, f.now, f.w / 2
    f.next_change = 60 - now.second
    style, wx, line = cfg["clock_style"], f.data.get("weather"), _clock_context(f)
    ampm = "" if cfg["time_format"] == "24h" else f"{now:%p}"
    foot = f.h - 116

    if style == "bold":
        hh = f"{now:%H}" if cfg["time_format"] == "24h" else str(now.hour % 12 or 12)
        mm = f"{now:%M}"
        if f.land:
            size = 560
            total = text_width(hh, "heavy", size) + text_width(mm, "heavy", size) + 90
            size = round(size * min(1.0, (f.w - 150) / total))
            wh, wm = text_width(hh, "heavy", size), text_width(mm, "heavy", size)
            x, base = cx - (wh + 90 + wm) / 2, 610
            c.text(x, base, hh, "heavy", size)
            c.text(x + wh + 90, base, mm, "heavy", size)
            for dy in (0.18, 0.50):
                c.circle(x + wh + 45, base - size * dy, 19)
            y = 745
        else:
            c.text(cx, 510, hh, "heavy", 560, align="c")
            c.text(cx, 958, mm, "heavy", 560, align="c")
            y = 1100
        c.rule(cx - 90, y - 78, cx + 90, INK, 6)
        c.text(cx, y, fmt_date(now) + (f"  ·  {ampm}" if ampm else ""), "bold", 46, align="c")
    elif style == "serif":
        clock = fmt_time(now, cfg, suffix=False)
        base = 560 if f.land else 720
        size = fit_size(clock, "serif", f.w - 120, (470, 440, 410, 380, 350)) if f.land else 380
        c.text(cx, base - size * 0.68 - 84, f"{now:%A}", "serif_italic", 68, fill=SOFT, align="c")
        c.text(cx, base, clock, "serif", size, align="c")
        c.rule(cx - 200, base + 78, cx + 200, INK, 3)
        c.text(cx, base + 164, f"{now.day} {now:%B} {now.year}", "serif", 58, align="c")
    elif style == "words":
        parts = time_in_words(now)
        size = min(fit_size(p, "serif", f.w - 2 * f.m, (230, 210, 190, 176, 162, 150, 138, 126, 116, 106)) for p in parts)
        if f.land:
            size = min(size, 200)
        step = round(size * 1.1)
        y = 60 + max(0, foot - 140 - step * len(parts) - 70) / 2 + size * 0.8
        for i, part in enumerate(parts):
            c.text(f.m + 10, y + i * step, part, "serif_italic" if i == 0 else "serif", size, fill=SOFT if i == 0 else INK)
        c.text(f.m + 16, y + step * (len(parts) - 1) + 110, f"{fmt_date(now)}, {fmt_time(now, cfg)}", "medium", 40, fill=SOFT)
    else:
        if f.land:
            ax, ay, r = 420, 490, 350
        else:
            ax, ay, r = cx, 540, 410
        for i in range(60):
            a = math.radians(i * 6)
            hourmark = i % 5 == 0
            inner = r - (58 if hourmark else 26)
            c.stroke([(ax + math.sin(a) * inner, ay - math.cos(a) * inner), (ax + math.sin(a) * r, ay - math.cos(a) * r)],
                     (15 if i % 15 == 0 else 9) if hourmark else 3, INK if hourmark else MUTE)
        for ang, length, tail, width in (((now.hour % 12 + now.minute / 60) * 30, 0.56, 0.12, 24), (now.minute * 6, 0.86, 0.14, 15)):
            a = math.radians(ang)
            c.stroke([(ax - math.sin(a) * r * tail, ay + math.cos(a) * r * tail), (ax + math.sin(a) * r * length, ay - math.cos(a) * r * length)], width)
        c.circle(ax, ay, 21)
        c.circle(ax, ay, 7, fill=PAPER)
        clock = fmt_time(now, cfg, suffix=False)
        if f.land:
            x = 880
            c.text(x, ay - 90, f"{now:%A}", "bold", 66)
            c.text(x, ay - 16, f"{now.day} {now:%B}", "medium", 52, fill=SOFT)
            tw = c.text(x - 4, ay + 124, clock, "heavy", 128)
            c.text(x + tw + 8, ay + 124, ampm, "bold", 40, fill=SOFT)
        else:
            tw = text_width(clock, "heavy", 128)
            aw = text_width(ampm, "bold", 42) + 14 if ampm else 0
            c.text(cx - (tw + aw) / 2, 1134, clock, "heavy", 128)
            c.text(cx + (tw + aw) / 2, 1134, ampm, "bold", 42, fill=SOFT, align="r")
            c.text(cx, 1208, fmt_date(now), "medium", 44, fill=SOFT, align="c")

    parts = []
    if wx:
        parts.append(f"{fmt_temp(wx['temp'])} {wx['condition']}")
    if line:
        parts.append(line)
    if parts:
        text = truncate("   ·   ".join(parts), "medium", 36, f.w - 2 * f.m - 90)
        tw = text_width(text, "medium", 36)
        ix = 78 if wx else 0
        x = cx - (tw + ix) / 2
        if wx:
            c.icon(x + 29, foot - 13, 66, wx["icon"])
        c.text(x + ix, foot, text, "medium", 36, fill=SOFT)
    if f.device.get("battery") is not None and f.device["battery"] <= 25:
        c.battery(f.w - 44, 48, int(f.device["battery"]), bool(f.device.get("charging")))


# --- weather -------------------------------------------------------------------------

def _hour_chart(f: Frame, x: float, y: float, w: float, h: float, hours: list[dict[str, Any]]) -> None:
    c = f.c
    temps = [float(hr["temp"]) for hr in hours]
    if len(temps) < 3:
        return
    lo, hi = min(temps), max(temps)
    span = max(hi - lo, 4.0)
    col = w / len(hours)
    top, floor = y + 60, y + h - 46
    pts = [(x + col * (i + 0.5), floor - 26 - (t - lo) / span * (floor - 26 - top)) for i, t in enumerate(temps)]
    for i, hr in enumerate(hours):  # rain chance as bars rising from the axis
        if hr["pop"] >= 10:
            bar = (floor - top) * hr["pop"] / 100
            c.round_rect((x + col * i + 7, floor - bar, x + col * (i + 1) - 7, floor), 6, fill=221)
    c.rule(x, floor, x + w, RULE, 2)
    c.stroke(pts, 6)
    step = 2 if len(hours) > 8 else 1
    peak = temps.index(hi)
    for i, hr in enumerate(hours):
        px, py = pts[i]
        if i % step == 0:
            label = "Now" if i == 0 else fmt_hour(datetime.fromisoformat(hr["at"]), f.cfg)
            c.text(px, y + h, label, "medium", 26, fill=SOFT, align="c")
            c.circle(px, py, 8, fill=PAPER, outline=INK, width=5)
            c.text(px, py - 24, fmt_temp(hr["temp"]), "bold", 30, align="c")
        elif i == peak and hi - max(temps[max(0, i - 1)], temps[min(len(temps) - 1, i + 1)]) >= 1:
            c.text(px, py - 24, fmt_temp(hr["temp"]), "bold", 30, align="c")


def _day_rows(f: Frame, x: float, y: float, w: float, h: float, days: list[dict[str, Any]]) -> None:
    c = f.c
    known = [d for d in days if d["temp_min"] is not None and d["temp_max"] is not None]
    if not known:
        return
    lo, hi = min(d["temp_min"] for d in known), max(d["temp_max"] for d in known)
    span = max(1.0, hi - lo)
    rh = h / len(known)
    for i, d in enumerate(known):
        cy = y + rh * (i + 0.5)
        if i:
            c.rule(x, y + rh * i, x + w)
        name = "Today" if d["date"] == f"{f.now:%Y-%m-%d}" else f"{date.fromisoformat(d['date']):%a}"
        c.vtext(x, cy, name, "bold", 34)
        c.icon(x + 158, cy, round(min(70, rh * 0.78)), d["icon"])
        if d["pop"] >= 15:
            c.vtext(x + 208, cy, f"{d['pop']}%", "medium", 29, fill=SOFT)
        c.vtext(x + 366, cy, fmt_temp(d["temp_min"]), "medium", 34, fill=SOFT, align="r")
        bx1, bx2 = x + 392, x + w - 84
        c.round_rect((bx1, cy - 7, bx2, cy + 7), 7, fill=RULE)
        a, b = (d["temp_min"] - lo) / span, (d["temp_max"] - lo) / span
        c.round_rect((bx1 + a * (bx2 - bx1), cy - 7, max(bx1 + a * (bx2 - bx1) + 14, bx1 + b * (bx2 - bx1)), cy + 7), 7, fill=INK)
        c.vtext(x + w, cy, fmt_temp(d["temp_max"]), "bold", 34, align="r")


def draw_weather(f: Frame) -> None:
    c, cfg, now, m = f.c, f.cfg, f.now, f.m
    wx = f.data.get("weather")
    top = header(f, "Weather", cfg["city"])
    if not wx:
        footer(f)
        empty_state(f, "No forecast yet", "The weather service has not answered. It will appear here by itself.", "sources")
        return
    age = now.timestamp() - wx["fetched_at"]
    bottom = footer(f, f"As of {fmt_time(datetime.fromtimestamp(wx['fetched_at'], now.tzinfo), cfg)}" if age > 3600 else "")
    f.next_change = (60 - now.minute) * 60 - now.second
    days, hours = upcoming_days(wx, now), upcoming_hours(wx, now, 12)
    today = days[0] if days else {}
    left_w = 640 if f.land else f.w - 2 * m

    c.icon(m + 104, top + 146, 230, wx["icon"])
    c.text(m + 250, top + 208, fmt_temp(wx["temp"]), "heavy", fit_size(fmt_temp(wx["temp"]), "heavy", 352, (214, 200, 186, 172, 156, 140)))
    c.text(m, top + 304, wx["condition"], "bold", 56, max_w=left_w)
    c.text(m, top + 356, weather_insight(wx, now, cfg), "medium", 36, fill=SOFT, max_w=left_w)

    uv = today.get("uv")
    facts = [("Feels like", fmt_temp(wx["feels_like"])), ("Wind", f"{round(wx['wind'] or 0)} {wx['wind_unit']}"),
             ("Humidity", f"{round(wx['humidity'] or 0)}%"), ("UV peak", "—" if uv is None else str(round(uv)))]
    cur = f"{now:%H:%M}"
    if today.get("sunset"):
        facts.append(("Sunset", fmt_clock(today["sunset"], cfg)) if today["sunrise"] <= cur < today["sunset"] else
                     ("Sunrise", fmt_clock((days[1] if cur >= today["sunset"] and len(days) > 1 else today)["sunrise"], cfg)))
    if f.land:
        y = top + 398
        facts = facts[:4]
        widths = [max(text_width(k, "medium", 27), text_width(v, "bold", 36)) for k, v in facts]
        x, gap = m, (left_w - sum(widths)) / 3
        for (k, v), cw in zip(facts, widths):
            c.text(x, y + 28, k, "medium", 27, fill=MUTE)
            c.text(x, y + 72, v, "bold", 36)
            x += cw + gap
        y += 116
        section(f, m, y, left_w, "Next 12 hours")
        _hour_chart(f, m, y + 52, left_w, bottom - y - 60, hours)
        x2 = m + left_w + 48
        c.vrule(x2 - 24, 140, bottom - 6)
        y2 = section(f, x2, 146, f.w - m - x2, "This week")
        _day_rows(f, x2, y2 + 4, f.w - m - x2, bottom - y2 - 12, days[:7])
        return
    # Portrait has room for the facts beside the temperature.
    fx = m + 640
    for i, (k, v) in enumerate(facts[:5]):
        y = top + 66 + i * 66
        c.text(fx, y, k, "medium", 29, fill=MUTE)
        c.text(f.w - m, y, v, "bold", 34, align="r")
        if i:
            c.rule(fx, y - 44, f.w - m)
    y = top + 402
    section(f, m, y, left_w, "Next 12 hours")
    _hour_chart(f, m, y + 52, left_w, 300, hours)
    y += 392
    y = section(f, m, y, left_w, "This week")
    _day_rows(f, m, y + 4, left_w, bottom - y - 8, days[:7])


# --- markets --------------------------------------------------------------------------

def draw_stocks(f: Frame) -> None:
    c, m = f.c, f.m
    stocks = f.data.get("stocks") or []
    top = header(f, "Markets", market_state(stocks, f.now))
    if not stocks:
        footer(f)
        empty_state(f, "No tickers yet", "Add the symbols you follow, such as AAPL or ^NSEI.", "sources")
        return
    cols = 2 if f.land else 1
    rows = 3 if f.land else 5
    shown = f.paginate(stocks, rows * cols)
    bottom = footer(f, "Five-day trend")
    col_w = (f.w - 2 * m - (cols - 1) * 64) / cols
    rh = min((bottom - top) / rows, 300)
    for i, s in enumerate(shown):
        col, row = (i % cols, i // cols)
        x, y = m + col * (col_w + 64), top + row * rh
        if row:
            c.rule(x, y, x + col_w)
        mid = y + rh / 2
        price = fmt_price(s["price"], s["currency_symbol"])
        label_w = int(col_w * 0.5)
        c.text(x, mid - 48, s["label"], "bold", 44, max_w=label_w)
        if s["name"].lower() != s["label"].lower():
            c.text(x, mid - 6, s["name"], "medium", 28, fill=MUTE, max_w=label_w - 20)
        c.text(x + col_w, mid - 40, price, "heavy", 56, align="r")
        if s["change_pct"] is not None:
            c.pill(x + col_w, mid + 16, fmt_pct(s["change_pct"]), 31, filled=s["change_pct"] < 0, align="r", min_w=168)
        if len(s["series"]) > 1:
            c.sparkline((x, mid + 20, x + col_w - 210, y + rh - 18), s["series"], 4)
        if s["low"] is not None and s["high"] is not None and rh > 230:
            c.text(x + col_w, y + rh - 24, f"{fmt_price(s['low'], '')} – {fmt_price(s['high'], '')}", "medium", 24, fill=MUTE, align="r", max_w=205)


# --- to-do ----------------------------------------------------------------------------

def draw_todos(f: Frame) -> None:
    c, m = f.c, f.m
    todos = sort_todos(f.cfg["todos"], f.now.date())
    left = sum(1 for t in todos if not t["done"])
    top = header(f, "To-do", f"{left} left" if left else "All done" if todos else "")
    if not todos:
        footer(f)
        empty_state(f, "Nothing to do", "Scan to add a task from your phone. Try “Call mom tomorrow” or “Pay rent friday !”", "today")
        return
    cols = 2 if f.land else 1
    rh = 112 if f.land else 116
    bottom = f.h - 84
    track_y = top + 34
    frac = (len(todos) - left) / len(todos)
    c.round_rect((m, track_y, f.w - m, track_y + 14), 7, fill=RULE)
    if frac:
        c.round_rect((m, track_y, m + max(14, (f.w - 2 * m) * frac), track_y + 14), 7, fill=INK)
    y0 = track_y + 34
    per_col = int((bottom - y0) // rh)
    if len(todos) <= per_col:
        cols = 1
    shown = f.paginate(todos, per_col * cols)
    footer(f, "Tap a task to tick it")
    col_w = (f.w - 2 * m - (cols - 1) * 64) / cols
    for i, t in enumerate(shown):
        x, y = m + (i // per_col) * (col_w + 64), y0 + (i % per_col) * rh
        if i % per_col:
            c.rule(x, y, x + col_w)
        todo_row(f, t, x, y, col_w, rh, 40, lines=2, box=52)


# --- agenda ---------------------------------------------------------------------------

def _mini_month(f: Frame, x: float, y: float, w: float, busy: set[date], row_h: int = 54) -> float:
    c, today = f.c, f.now.date()
    col = w / 7
    for i, name in enumerate("MTWTFSS"):
        c.text(x + col * (i + 0.5), y, name, "bold", 25, fill=MUTE, align="c")
    weeks = calmod.Calendar(0).monthdatescalendar(today.year, today.month)
    for r, week in enumerate(weeks):
        cy = y + 40 + r * row_h
        for i, d in enumerate(week):
            cx = x + col * (i + 0.5)
            if d.month != today.month:
                continue
            if d == today:
                c.circle(cx, cy, 26)
            c.vtext(cx, cy, str(d.day), "bold" if d == today else "medium", 29, fill=PAPER if d == today else FAINT if d < today else INK, align="c")
            if d in busy and d > today:
                c.circle(cx, cy + 21, 4)
    return y + 40 + len(weeks) * row_h


def draw_agenda(f: Frame) -> None:
    c, m, today = f.c, f.m, f.now.date()
    events = future_events(f)
    busy: set[date] = set()
    for ev in events:
        start, end = event_times(ev)
        d, last = start.date(), (end - timedelta(seconds=1)).date() if end > start else start.date()
        while d <= last and len(busy) < 90:
            busy.add(d)
            d += timedelta(days=1)
    top = header(f, "Agenda", f"{f.now:%B} {f.now.year}")
    # The date block: always useful, even before a calendar is connected.
    if f.land:
        c.text(m - 6, top + 226, str(today.day), "heavy", 250)
        c.text(m, top + 292, f"{today:%A}", "bold", 50)
        c.text(m, top + 336, f"Week {today.isocalendar()[1]}", "medium", 30, fill=MUTE)
        _mini_month(f, m - 10, top + 400, 460, busy, 58)
        x, y, w = m + 540, 146, f.w - 2 * m - 540
        c.vrule(x - 40, 140, f.h - 90)
    else:
        c.text(m - 8, top + 250, str(today.day), "heavy", 280)
        c.text(m, top + 326, f"{today:%A}", "bold", 56)
        c.text(m, top + 374, f"Week {today.isocalendar()[1]}", "medium", 32, fill=MUTE)
        _mini_month(f, f.w - m - 500, top + 54, 510, busy, 56)
        x, y, w = m, top + 430, f.w - 2 * m
    bottom = f.h - 84
    f.next_change = 0
    for ev in events[:1]:
        start, end = event_times(ev)
        f.next_change = max(30, int(((end if start <= f.now else start) - f.now).total_seconds()) + 1)

    if not f.cfg["calendars"]:
        footer(f)
        c.label(x, y + 26, "Connect a calendar")
        c.rule(x, y + 42, x + w, INK, 3)
        url = f"{f.server_url}/#sources"
        side = draw_qr(c, round(x), round(y + 80), 300, url) if f.server_url else 0
        c.para(x + side + 40, y + 140, "Scan, then paste the secret iCal address from Google, Apple or Outlook. No sign-in needed.", "medium", 36, int(w - side - 40), 6, fill=SOFT)
        return
    if not events:
        footer(f)
        c.text(x + w / 2, y + (bottom - y) / 2, "Nothing coming up" if f.data.get("agenda_ready") else "Waiting for your calendar…", "bold", 44, align="c")
        return

    # Flow events into pages, keeping each day header with its first event.
    head, row = 92, 92
    pages: list[list[tuple[str, Any]]] = [[]]
    room, last_day = bottom - y, None
    for ev in events:
        day = max(event_times(ev)[0].date(), today)
        new_day = day != last_day or not pages[-1]
        need = row + (head if new_day else 0)
        if need > room:
            pages.append([])
            room, new_day = bottom - y, True
            need = row + head
        if new_day:
            pages[-1].append(("day", day))
        pages[-1].append(("event", ev))
        room -= need
        last_day = day
    f.pages = len(pages)
    f.page %= f.pages
    footer(f)
    for i, (kind, value) in enumerate(pages[f.page]):
        if kind == "day":
            y = section(f, x, y + (28 if i else 10), w, rel_day(value, today), fmt_date(value, "{d} {mon}")) + 18
        else:
            event_row(f, value, x, y, w, row, False, 38, detail=True)
            y += row


# --- news -----------------------------------------------------------------------------

def byline(f: Frame, it: dict[str, Any]) -> str:
    when = ""
    if it["time"]:
        at = datetime.fromtimestamp(it["time"], f.now.tzinfo)
        when = fmt_time(at, f.cfg) if at.date() == f.now.date() else rel_day(at.date(), f.now.date())
    return "  ·  ".join(p for p in (clean_text(it["source"]), when) if p)


def largest(text: str, style: str, w: float, h: float, sizes: range) -> tuple[int, list[str], float]:
    """The biggest size at which the text fits the space without breaking a word: (size, lines, line height)."""
    longest = max(text.split(), key=lambda word: text_width(word, style, 100), default="")
    for size in sizes:
        gap = size * leading_for(text, 1.1)
        if text_width(longest, style, size) <= w:
            lines = wrap(text, style, size, int(w))
            if len(lines) * gap <= h:
                return size, lines, gap
    size = sizes[-1]
    gap = size * leading_for(text, 1.1)
    return size, wrap(text, style, size, int(w), max(1, int(h // gap))), gap


def draw_story(f: Frame, items: list[dict[str, Any]]) -> None:
    """One story, as large as the page allows, to be read from across the room."""
    c, m = f.c, f.m
    it = f.paginate(items[:20], 1)[0]
    bottom, title = footer(f) - 10, clean_text(it["title"])
    # Large words matter most: the picture gives way until they fit.
    for part in ((620, 500, 0) if f.land else (560, 440, 320, 0)):
        if part and not it.get("picture"):
            continue
        x, top = (part + 48 if part and f.land else m), (m - 10 if f.land or not part else part + 26)
        w, first = f.w - m - x, top + 74
        size, lines, gap = largest(title, "serif_bold", w, bottom - first, range(156, 56, -4))
        if size >= (92 if f.land else 104) or not part:
            break
    if part:
        f.picture(it["picture"], 0, 0, part if f.land else f.w, f.h - 90 if f.land else part)
    c.text(x, top + 40, byline(f, it), "bold", 38, fill=SOFT, max_w=int(w))
    room, summary = bottom - first - len(lines) * gap, clean_text(it["summary"])
    small = 50 * leading_for(summary, 1.25)
    more = min(6, int((room - 30) // small)) if summary else 0
    more = more if more >= 2 else 0
    y = first + (0 if part or more else room * 0.3) + size * (0.98 if is_complex(title) else 0.86)
    for line in lines:
        c.text(x, y, line, "serif_bold", size)
        y += gap
    if more:
        c.para(x, y - size * 0.86 + 62, summary, "serif", 50, int(w), more, 1.25, fill=SOFT)


def draw_news(f: Frame) -> None:
    c, m, now = f.c, f.m, f.now
    items = f.data.get("news") or []
    if not items:
        header(f, "News")
        footer(f)
        ready = bool(f.cfg["feeds"])
        empty_state(f, "Fetching headlines…" if ready else "Your own front page",
                    "They will appear here in a moment." if ready else "Scan to choose newspapers, blogs or any RSS feed.", "sources")
        return
    if f.cfg["news_layout"] == "single":
        return draw_story(f, items)
    y = 122
    c.text(f.w / 2, y, "The Daily Page", "serif_bold", 92, align="c")
    c.rule(m, y + 34, f.w - m, INK, 5)
    c.rule(m, y + 43, f.w - m, INK, 2)
    c.text(m, y + 82, fmt_date(now), "serif", 32)
    names = " · ".join(dict.fromkeys(clean_text(i["source"]) for i in items if i["source"]))
    c.text(f.w - m, y + 82, names, "serif_italic", 32, fill=SOFT, align="r", max_w=f.w // 2)
    c.rule(m, y + 104, f.w - m, INK, 2)
    top = y + 104
    pictures = any(it.get("picture") for it in items)
    shown = f.paginate(items, 6 if f.land else 4 if pictures else 5)
    bottom = footer(f)

    # A story with a picture and a standfirst leads better.
    lead = max(shown[:3], key=lambda it: 2 * bool(it.get("picture")) + bool(it["summary"]))
    rest = [it for it in shown if it is not lead]
    lw = 640 if f.land else f.w - 2 * m
    title, ph = clean_text(lead["title"]), 330 if f.land else 370
    hindi = is_complex(title)  # its signs rise above the letters, so it needs more room
    has_picture = f.picture(lead.get("picture"), m, top + 24, lw, ph)
    sizes = (60, 54, 48) if has_picture and f.land else (72, 64, 58) if has_picture else (84, 76, 70) if f.land else (92, 82, 74, 66)
    size = next((s for s in sizes if len(wrap(title, "serif_bold", s, lw, 9)) <= (2 if has_picture and not f.land else 3)), sizes[-1])
    ly = c.para(m, top + (24 + ph + size + (22 if hindi else 8) if has_picture else 92), title, "serif_bold", size, lw, 3 if has_picture else 6 if f.land else 4, 1.1)
    if hindi:
        ly -= round(size * (leading_for(title, 1.1) - 1.1))
    c.text(m, ly - 14, byline(f, lead), "medium", 27, fill=MUTE, max_w=lw)
    if lead["summary"]:
        room = bottom - ly - 40 - (0 if f.land or not has_picture else len(rest) * 150)
        lines = max(0, min(12 if f.land else 2 if has_picture else 4, int(room // (38 * leading_for(lead["summary"], 1.25)))))
        if lines:
            ly = c.para(m, ly + 44, clean_text(lead["summary"]), "serif", 38, lw, lines, 1.25, fill=SOFT)
    if not rest:
        return
    if f.land:
        x, w, y = m + lw + 48, f.w - 2 * m - lw - 48, top + 8
        c.vrule(x - 24, top + 24, bottom - 8)
    else:
        x, w, y = m, f.w - 2 * m, max(ly + 2, bottom - len(rest) * (172 if lead["summary"] else 215))
    rh = min(215, (bottom - y) / len(rest))
    for i, it in enumerate(rest):
        ty = y + i * rh
        if i or not f.land:
            c.rule(x, ty, x + w)
        size = 38 if f.land or rh < 150 else 42 if rh < 190 else 48
        th = min(rh - 28, 150)
        tw = th * (1.2 if f.land else 1.5)
        tw = tw + 24 if f.picture(it.get("picture"), x + w - tw, ty + (rh - th) / 2, tw, th) else 0
        title = clean_text(it["title"])
        while True:
            lines = wrap(title, "serif_demi", size, int(w - tw), 2)
            gap = size * leading_for(title, 1.14)
            block = len(lines) * gap + 38
            if block <= rh - 12 or size <= 32:
                break
            size -= 2
        yy = ty + (rh - block) / 2 + size * (0.98 if is_complex(title) else 0.86)
        for line in lines:
            c.text(x, yy, line, "serif_demi", size)
            yy += gap
        c.text(x, yy + (-6 if is_complex(title) else 4), byline(f, it), "medium", 26, fill=MUTE, max_w=int(w - tw))


# --- daily quote + history ---------------------------------------------------------------

def draw_daily(f: Frame) -> None:
    c, m, today = f.c, f.m, f.now.date()
    history = (f.data.get("history") or []) if f.cfg["daily_history"] else []
    text, who = quote_for(today, f.page)
    f.pages = 1
    header(f, fmt_date(today))
    bottom = footer(f)
    qw = (640 if history else f.w - 2 * m - 160) if f.land else f.w - 2 * m
    area = (112, bottom) if f.land or not history else (112, 112 + 720)
    x = m if f.land and history else m if not f.land else (f.w - qw) / 2
    for size in (92, 84, 76, 68, 60, 54, 48):
        lines = wrap(text, "serif", size, qw, 12)
        if len(lines) * size * 1.2 + 130 <= area[1] - area[0] - 130:
            break
    block = 90 + len(lines) * size * 1.2 + 60
    y = area[0] + (area[1] - area[0] - block) / 2
    c.text(x - 6, y + 110, "“", "serif_bold", 190, fill=FAINT)
    y += 96 + size * 0.8
    for line in lines:
        c.text(x, y, line, "serif", size)
        y += size * 1.2
    author, _, work = who.partition(", ")
    aw = c.text(x, y + 22, author, "bold", 32)
    if work:
        c.text(x + aw + 14, y + 22, work, "serif_italic", 34, fill=SOFT, max_w=int(qw - aw - 14))
    if not history:
        return
    if f.land:
        hx, hw, hy = m + qw + 72, f.w - 2 * m - qw - 72, 146
        c.vrule(hx - 36, 140, bottom - 6)
    else:
        hx, hw, hy = m, f.w - 2 * m, area[1] + 6
    hy = section(f, hx, hy, hw, "On this day")
    for item in reversed(history):  # most recent first
        lines = wrap(clean_text(item["text"]), "medium", 32, int(hw - 126), 4)
        need = len(lines) * 40 + 34
        if hy + need > bottom:
            continue
        c.text(hx, hy + 48, str(item["year"]), "heavy", 36)
        for k, line in enumerate(lines):
            c.text(hx + 126, hy + 48 + k * 40, line, "medium", 32)
        hy += need


# --- note ------------------------------------------------------------------------------

def draw_note(f: Frame) -> None:
    c, m = f.c, f.m
    raw = f.cfg["note_text"].strip()
    if not raw:
        header(f, "Note")
        footer(f)
        empty_state(f, "Leave a note", "Scan to write something here for yourself, or for whoever walks past.", "today")
        return
    title = clean_text(f.cfg["note_title"])
    top = header(f, title or "Note")
    bottom = footer(f)
    paras = [clean_text(p) for p in raw.split("\n")]
    w, room = f.w - 2 * m - 40, bottom - top - 90
    lines: list[str] = []
    for size in (120, 108, 96, 86, 76, 68, 60, 54, 48, 42):
        lines = [ln for p in paras for ln in (wrap(p, "serif", size, w) or [""])]
        widest = max((text_width(word, "serif", size) for p in paras for word in p.split()), default=0)
        if len(lines) * size * 1.26 <= room and widest <= w:
            break
    per_page = max(1, int(room // (size * 1.26)))
    lines = f.paginate(lines, per_page)
    if f.pages > 1:
        footer(f)
    block = len(lines) * size * 1.26
    centred = len(paras) == 1 and len(lines) <= 5
    y = top + 45 + ((room - block) / 2 if centred else 20) + size * 0.86
    for line in lines:
        c.text(f.w / 2 if centred else m + 20, y, line, "serif", size, align="c" if centred else "l")
        y += size * 1.26


# --- focus timer --------------------------------------------------------------------------

def draw_focus(f: Frame) -> None:
    c, cfg = f.c, f.cfg
    st = f.focus or {"phase": "work", "running": False, "remaining": cfg["focus_work"] * 60, "total": cfg["focus_work"] * 60, "round": 1, "ends_at": 0}
    names = {"work": "Focus", "break": "Short break", "long": "Long break"}
    header(f, names[st["phase"]], f"Round {st['round']} of {cfg['focus_rounds']}")
    bottom = footer(f)
    running, remaining, total = st["running"], max(0, st["remaining"]), max(1, st["total"])
    minutes = math.ceil(remaining / 60)
    if running:
        f.next_change = int(remaining % 60) + 1
    fresh = not running and remaining >= total
    if f.land:
        cx, cy, r = 470, (112 + bottom) / 2, 330
    else:
        cx, cy, r = f.w / 2, 570, 380
    c.arc(cx, cy, r, 0, 360, 26, RULE)
    frac = min(1.0, minutes * 60 / total)
    c.arc(cx, cy, r, 0, 360 * frac, 26, INK)
    c.text(cx, cy + 74, str(minutes), "heavy", 300, align="c")
    sub = "minute left" if minutes == 1 else "minutes left"
    c.text(cx, cy + 150, (sub if running else "minutes" if fresh else "Paused"), "medium", 38, fill=SOFT, align="c")

    todo = next((t for t in sort_todos(cfg["todos"], f.now.date()) if not t["done"]), None)
    end = f"ends at {fmt_time(f.now + timedelta(seconds=remaining), cfg)}" if running else ""
    if f.land:
        bx, bw, y = 900, f.w - f.m - 900, 310
    else:
        bx, bw, y = f.m, f.w - 2 * f.m, 1110
    if todo and st["phase"] == "work":
        ty = y if f.land else 1022
        c.text(bx if f.land else cx, ty, "Working on", "medium", 29, fill=MUTE, align="l" if f.land else "c")
        if f.land:
            c.para(bx, ty + 48, clean_text(todo["text"]), "demi", 40, int(bw), 2, 1.15)
        else:
            c.text(cx, ty + 48, clean_text(todo["text"]), "demi", 40, align="c", max_w=int(bw))
    if f.land:
        y = 470
    else:
        y = 1130
    label = "Pause" if running else "Start" if fresh else "Resume"
    c.round_rect((bx, y, bx + bw, y + 120), 26, fill=INK)
    c.vtext(bx + bw / 2, y + 60, f"{label}" + (f"  ·  {end}" if end else ""), "bold", 42, fill=PAPER, align="c", max_w=int(bw - 30))
    f.tap("focus:toggle", bx, y, bx + bw, y + 120)
    half = (bw - 24) / 2
    for i, (text, action) in enumerate((("Reset", "focus:reset"), ("Skip", "focus:skip"))):
        x = bx + i * (half + 24)
        c.round_rect((x, y + 144, x + half, y + 234), 22, fill=PAPER, outline=INK, width=4)
        c.vtext(x + half / 2, y + 189, text, "demi", 36, align="c")
        f.tap(action, x, y + 138, x + half, y + 240)


# --- habits --------------------------------------------------------------------------------

def draw_habits(f: Frame) -> None:
    c, m, today = f.c, f.m, f.now.date()
    habits = f.cfg["habits"]
    done = sum(1 for h in habits if today.isoformat() in h["log"])
    top = header(f, "Habits", f"{done} of {len(habits)} today" if habits else "")
    if not habits:
        footer(f)
        empty_state(f, "Build a streak", "Scan to add a habit, then tick it here with a tap each day.", "today")
        return
    days = 14 if f.land else 7
    bottom = f.h - 84
    x2 = f.w - m
    for i in range(days):
        d = today - timedelta(days=days - 1 - i)
        cx = x2 - days * 58 + i * 58 + 35
        c.text(cx, top + 48, f"{d:%a}"[0], "heavy" if d == today else "medium", 28, fill=INK if d == today else MUTE, align="c")
    y0 = top + 66
    per_page = max(1, int((bottom - y0) // 124))
    shown = f.paginate(habits, per_page)
    footer(f, "Tap a row to tick today")
    rh = min(150, (bottom - y0) / max(len(shown), 1))
    for i, h in enumerate(shown):
        c.rule(m, y0 + i * rh, x2, INK if i == 0 else RULE, 3 if i == 0 else 2)
        habit_row(f, h, m, y0 + i * rh, f.w - 2 * m, rh, days, 42)


# --- world clocks & countdowns -----------------------------------------------------------------

def draw_world(f: Frame) -> None:
    c, m, now, today = f.c, f.m, f.now, f.now.date()
    zones = f.cfg["world_clocks"]
    counts = sorted((x for x in f.cfg["countdowns"] if x["date"] >= today.isoformat()), key=lambda x: x["date"])
    header(f, "World & countdowns" if zones and counts else "Countdowns" if counts else "World clock", fmt_time(now, f.cfg))
    bottom = footer(f)
    f.next_change = 60 - now.second
    if not zones and not counts:
        empty_state(f, "Near and far", "Scan to add cities, or count down to a trip or a birthday.", "sources")
        return
    both = bool(zones and counts)
    if f.land and both:
        left, right = (m, (f.w - 2 * m) / 2 - 36), (f.w / 2 + 36, (f.w - 2 * m) / 2 - 36)
        c.vrule(f.w / 2, 140, bottom - 6)
        zone_area, count_area = (left[0], 126, left[1], bottom), (right[0], 126, right[1], bottom)
    elif both:
        split = 126 + (bottom - 126) * max(0.35, min(0.65, len(zones) / (len(zones) + len(counts))))
        zone_area, count_area = (m, 126, f.w - 2 * m, split - 20), (m, split, f.w - 2 * m, bottom)
        c.rule(m, split - 4, f.w - m, INK, 3)
    else:
        zone_area = count_area = (m, 126, f.w - 2 * m, bottom)

    x, y, w, y2 = zone_area
    rows = zones[: max(1, int((y2 - y) // 128))]
    rh = min(190, (y2 - y) / max(1, len(rows)))
    tight = w < 700
    for i, z in enumerate(rows):
        there = now.astimezone(ZoneInfo(z["tz"]) if z["tz"] != "auto" else now.tzinfo)
        cy = y + rh * (i + 0.5)
        if i:
            c.rule(x, y + rh * i, x + w)
        c.icon(x + (28 if tight else 40), cy, 60 if tight else 84, "sun" if 6 <= there.hour < 18 else "moon")
        offset = (there.utcoffset() - now.utcoffset()).total_seconds() / 3600
        day = {0: "", 1: "tomorrow", -1: "yesterday"}.get((there.date() - today).days, "")
        gap = "same time" if offset == 0 else f"{abs(offset):g} h {'ahead' if offset > 0 else 'behind'}"
        clock = fmt_time(there, f.cfg, suffix=False)
        ap = "" if f.cfg["time_format"] == "24h" else f"{there:%p}"
        aw = text_width(ap, "bold", 30) + 10 if ap else 0
        c.vtext(x + w, cy - (6 if tight else 12), ap, "bold", 30, fill=SOFT, align="r")
        tw = c.vtext(x + w - aw, cy, clock, "heavy", 68 if tight else 92, align="r")
        name = clean_text(z["label"]) or z["tz"].split("/")[-1].replace("_", " ")
        nx = x + (74 if tight else 104)
        room = int(x + w - aw - tw - 20 - nx)
        c.text(nx, cy - 2, name, "bold", fit_size(name, "bold", room, (44, 40, 36, 32)), max_w=room)
        c.text(nx, cy + 38, ", ".join(p for p in (gap, day) if p), "medium", 28, fill=MUTE, max_w=room)

    x, y, w, y2 = count_area
    rows = counts[: max(1, int((y2 - y) // 128))]
    rh = min(190, (y2 - y) / max(1, len(rows)))

    def big_of(cd: dict[str, Any]) -> tuple[str, int, str]:
        n = (date.fromisoformat(cd["date"]) - today).days
        return ("Today", 64, "") if n == 0 else (str(n), 100, "day" if n == 1 else "days")

    lead_w = max((text_width(b, "heavy", s) + (text_width(u, "medium", 30) + 12 if u else 0) for b, s, u in map(big_of, rows)), default=0) + 34
    for i, cd in enumerate(rows):
        when = date.fromisoformat(cd["date"])
        cy = y + rh * (i + 0.5)
        if i:
            c.rule(x, y + rh * i, x + w)
        big, size, unit = big_of(cd)
        nw = c.vtext(x, cy, big, "heavy", size)
        c.text(x + nw + 12, cy + 36, unit, "medium", 30, fill=SOFT)
        c.text(x + lead_w, cy - 2, clean_text(cd["label"]) or "Countdown", "bold", 44, max_w=int(w - lead_w))
        c.text(x + lead_w, cy + 38, fmt_date(when, "{wds} {d} {mon} {y}"), "medium", 28, fill=MUTE)


# --- photo ------------------------------------------------------------------------------------

def _fallback_art(w: int, h: int) -> Image.Image:
    """Shown only when no photo at all is available (for example offline on first launch)."""
    img = Image.new("L", (w, h), 238)
    c = Canvas(img)
    c.circle(w * 0.5, h * 0.33, min(w, h) * 0.16, fill=PAPER)
    ridges = [((0.62, 0.47, 0.58, 0.43, 0.59), 187), ((0.70, 0.57, 0.68, 0.55, 0.61), 136), ((0.79, 0.65, 0.77, 0.66, 0.75), 85), ((0.88, 0.80, 0.86, 0.83, 0.82), 34)]
    for ys, tone in ridges:
        pts = [(w * i / (len(ys) - 1), h * y) for i, y in enumerate(ys)]
        c.d.polygon([(0, h), *pts, (w, h)], fill=tone)
    return img


def draw_photo(f: Frame) -> None:
    c, cfg, now = f.c, f.cfg, f.now
    img = None
    if f.photo:
        img = photos.CACHE.get(Path(f.photo["path"]), f.w, f.h, cfg["photo_tone"], cfg["photo_fit"], cfg["photo_dither"])
    c.img.paste(img if img is not None else _fallback_art(f.w, f.h), (0, 0))
    base = c.img.copy()
    caption = clean_text(f.photo.get("caption")) if f.photo and cfg["photo_captions"] else ""
    pad, corner = 30, "none"

    def tones(dark_patch: bool) -> tuple[int, int, int]:
        dark = dark_patch if cfg["photo_overlay_tone"] == "auto" else cfg["photo_overlay_tone"] == "dark"
        return (INK, PAPER, 187) if dark else (PAPER, INK, SOFT)

    if cfg["photo_overlay"]:
        f.next_change = 60 - now.second
        clock = fmt_time(now, cfg, suffix=False)
        ampm = "" if cfg["time_format"] == "24h" else f"{now:%p}"
        wx = f.data.get("weather")
        line = fmt_date(now, "{wds} {d} {mons}") + (f"  ·  {fmt_temp(wx['temp'])} {wx['condition']}" if wx else "")
        widest = text_width("00:00", "heavy", 108) + (text_width(ampm, "bold", 34) + 12 if ampm else 0)
        cw = max(widest, text_width(line, "medium", 32)) + 2 * pad
        ch = 184
        corner, dark = photos.calmest_corner(base, cw, ch, 44)
        x = 44 if corner[1] == "l" else f.w - 44 - cw
        y = 44 if corner[0] == "t" else f.h - 44 - ch
        bg, fg, sub = tones(dark)
        c.round_rect((x, y, x + cw, y + ch), 26, fill=bg)
        tw = c.text(x + pad - 4, y + 106, clock, "heavy", 108, fill=fg)
        c.text(x + pad + tw + 6, y + 106, ampm, "bold", 34, fill=sub)
        c.text(x + pad, y + 154, line, "medium", 32, fill=sub)
    if caption:
        text = truncate(caption, "medium", 26, f.w - 150)
        cw = text_width(text, "medium", 26) + 36
        y = 36 if corner[0] == "b" else f.h - 36 - 50
        x = f.w - 36 - cw
        patch = base.crop((x, y, x + cw, y + 50)).reduce(8)
        bg, fg, _ = tones(sum(patch.tobytes()) / max(1, patch.width * patch.height) < 118)
        c.round_rect((x, y, x + cw, y + 50), 14, fill=bg)
        c.vtext(x + 18, y + 25, text, "medium", 26, fill=fg)


# --- quiet hours ---------------------------------------------------------------------------------

def draw_sleep(f: Frame) -> None:
    """A deliberately static frame: with refreshes paused, a clock here would be wrong."""
    c, cx = f.c, f.w / 2
    y = f.h * 0.36
    c.icon(cx, y, 300, "moon")
    c.text(cx, y + 290, "Good night", "serif", 110, align="c")
    c.text(cx, y + 362, f"Back at {fmt_clock(f.cfg['quiet_end'], f.cfg)}", "medium", 38, fill=SOFT, align="c")
    first = next((ev for ev in future_events(f, 1) if not ev["all_day"] and event_times(ev)[0] > f.now), None)
    if first:
        start, _ = event_times(first)
        c.text(cx, y + 470, f"First up  ·  {fmt_time(start, f.cfg)}  {clean_text(first['title'])}", "medium", 36, align="c", max_w=f.w - 160)
    c.text(cx, f.h - 60, "Tap to wake", "medium", 28, fill=FAINT, align="c")


SCREENS: dict[str, Callable[[Frame], None]] = {
    "dashboard": draw_dashboard, "clock": draw_clock, "weather": draw_weather, "agenda": draw_agenda, "todos": draw_todos,
    "habits": draw_habits, "focus": draw_focus, "stocks": draw_stocks, "news": draw_news, "daily": draw_daily,
    "note": draw_note, "world": draw_world, "photo": draw_photo, "sleep": draw_sleep,
}


def screen_needs(screen: str, cfg: dict[str, Any]) -> set[str]:
    """Which data sources a screen draws from."""
    if screen == "dashboard":
        return {"weather"} | {w for w in cfg["dashboard_widgets"] if w in ("agenda", "stocks", "news")}
    return {"clock": {"weather", "agenda"}, "weather": {"weather"}, "agenda": {"agenda"}, "stocks": {"stocks"}, "news": {"news"},
            "daily": {"history"}, "photo": {"weather", "photo"} if cfg["photo_overlay"] else {"photo"}, "sleep": {"agenda"}}.get(screen, set())


def is_empty(screen: str, cfg: dict[str, Any]) -> bool:
    """True when a screen has nothing configured, so automatic rotation can pass over it."""
    return {"stocks": not cfg["stocks"], "news": not cfg["feeds"], "note": not cfg["note_text"].strip(), "habits": not cfg["habits"],
            "agenda": not cfg["calendars"], "world": not cfg["world_clocks"] and not cfg["countdowns"]}.get(screen, False)


def render(screen: str, cfg: dict[str, Any], data: dict[str, Any], now: datetime, *, orientation: str = "portrait", dark: bool = False,
           page: int = 0, device: dict[str, Any] | None = None, focus: dict[str, Any] | None = None, photo: dict[str, str] | None = None,
           server_url: str = "") -> tuple[Image.Image, dict[str, Any]]:
    size = (HEIGHT, WIDTH) if orientation == "landscape" else (WIDTH, HEIGHT)
    img = Image.new("L", size, PAPER)
    f = Frame(Canvas(img), cfg, now, data, page=page, device=device or {}, focus=focus, photo=photo, server_url=server_url, screen=screen, dark=dark)
    SCREENS[screen](f)
    img = to_16_gray(img)
    if screen == "sleep" or dark and screen != "photo":  # photos keep their real tones in dark mode
        img = invert(img)
    return img, {"screen": screen, "orientation": orientation, "width": size[0], "height": size[1], "touch": f.touch,
                 "page": f.page, "pages": f.pages, "next_change": f.next_change, "rendered_at": int(time.time())}


__all__ = ["HEIGHT", "SCREENS", "WIDTH", "encode_png", "is_empty", "render", "screen_needs"]
