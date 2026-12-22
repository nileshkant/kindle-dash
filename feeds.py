"""Pure parsers for calendars (ICS), news (RSS / Atom / RDF) and Wikipedia's On This Day, plus daily quotes.

Nothing in here touches the network, so everything can be tested offline.
"""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from datetime import date, datetime, time as dtime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from zoneinfo import ZoneInfo

from dateutil.rrule import rrulestr

# --- ICS ------------------------------------------------------------------------

# Outlook / Exchange export Windows zone names; map the common ones to IANA.
_WINDOWS_TZ = {
    "india standard time": "Asia/Kolkata", "utc": "UTC", "gmt standard time": "Europe/London",
    "w. europe standard time": "Europe/Berlin", "romance standard time": "Europe/Paris",
    "central europe standard time": "Europe/Budapest", "central european standard time": "Europe/Warsaw",
    "e. europe standard time": "Europe/Chisinau", "fle standard time": "Europe/Kiev",
    "russian standard time": "Europe/Moscow", "turkey standard time": "Europe/Istanbul",
    "eastern standard time": "America/New_York", "central standard time": "America/Chicago",
    "mountain standard time": "America/Denver", "us mountain standard time": "America/Phoenix",
    "pacific standard time": "America/Los_Angeles", "atlantic standard time": "America/Halifax",
    "e. south america standard time": "America/Sao_Paulo", "arabian standard time": "Asia/Dubai",
    "arab standard time": "Asia/Riyadh", "israel standard time": "Asia/Jerusalem",
    "pakistan standard time": "Asia/Karachi", "bangladesh standard time": "Asia/Dhaka",
    "sri lanka standard time": "Asia/Colombo", "nepal standard time": "Asia/Kathmandu",
    "se asia standard time": "Asia/Bangkok", "singapore standard time": "Asia/Singapore",
    "china standard time": "Asia/Shanghai", "tokyo standard time": "Asia/Tokyo",
    "korea standard time": "Asia/Seoul", "aus eastern standard time": "Australia/Sydney",
    "w. australia standard time": "Australia/Perth", "new zealand standard time": "Pacific/Auckland",
    "south africa standard time": "Africa/Johannesburg", "egypt standard time": "Africa/Cairo",
}


def _zone(tzid: str | None, default: Any) -> Any:
    if not tzid:
        return default
    tzid = tzid.strip('"')
    for name in (tzid, _WINDOWS_TZ.get(tzid.lower(), ""), "/".join(tzid.split("/")[-2:])):
        if name:
            try:
                return ZoneInfo(name)
            except Exception:
                continue
    return default


def _unescape(value: str) -> str:
    return re.sub(r"\\(.)", lambda m: "\n" if m[1] in "nN" else m[1], value)


def _split_line(line: str) -> tuple[str, dict[str, str], str] | None:
    """NAME;PARAM="a:b";P2=c:VALUE, honouring quotes around parameter values."""
    quoted = False
    for i, ch in enumerate(line):
        if ch == '"':
            quoted = not quoted
        elif ch == ":" and not quoted:
            head, value = line[:i], line[i + 1:]
            parts = re.findall(r'(?:[^;"]|"[^"]*")+', head)
            params = {}
            for p in parts[1:]:
                k, _, v = p.partition("=")
                params[k.upper()] = v.strip('"')
            return parts[0].upper(), params, value
    return None


def _parse_when(value: str, params: dict[str, str], local: Any) -> tuple[datetime, Any, bool] | None:
    """Return (naive wall time, zone, all_day)."""
    value = value.strip()
    m = re.match(r"^(\d{4})(\d{2})(\d{2})(?:T(\d{2})(\d{2})(\d{2})?(Z)?)?$", value)
    if not m:
        return None
    try:
        if m[4] is None:
            return datetime(int(m[1]), int(m[2]), int(m[3])), local, True
        wall = datetime(int(m[1]), int(m[2]), int(m[3]), int(m[4]), int(m[5]), min(59, int(m[6] or 0)))
    except ValueError:
        return None
    return wall, timezone.utc if m[7] else _zone(params.get("TZID"), local), False


def _parse_duration(value: str) -> timedelta | None:
    m = re.match(r"^([+-])?P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?$", value.strip())
    if not m:
        return None
    w, d, h, mi, s = (int(x or 0) for x in m.groups()[1:])
    delta = timedelta(weeks=w, days=d, hours=h, minutes=mi, seconds=s)
    return -delta if m[1] == "-" else delta


def _read_vevents(text: str) -> list[dict[str, list[tuple[dict[str, str], str]]]]:
    text = re.sub(r"\r\n|\r", "\n", text)
    text = re.sub(r"\n[ \t]", "", text)
    events, cur, nested = [], None, 0
    for line in text.split("\n"):
        upper = line.strip().upper()
        if upper == "BEGIN:VEVENT":
            cur, nested = {}, 0
        elif upper == "END:VEVENT":
            if cur is not None:
                events.append(cur)
            cur = None
        elif cur is not None and upper.startswith("BEGIN:"):
            nested += 1
        elif cur is not None and upper.startswith("END:"):
            nested -= 1
        elif cur is not None and nested == 0 and line:
            parsed = _split_line(line)
            if parsed:
                cur.setdefault(parsed[0], []).append((parsed[1], parsed[2]))
    return events


def parse_ics(text: str, window_start: datetime, window_end: datetime, calendar: str = "") -> list[dict[str, Any]]:
    """Expand an iCalendar document into concrete events overlapping [window_start, window_end)."""
    if "BEGIN:VCALENDAR" not in text[:4096].upper():
        raise ValueError("not a calendar feed (expected an .ics address)")
    local = window_start.tzinfo
    raw_events = _read_vevents(text)

    def first(ev: dict[str, Any], name: str) -> tuple[dict[str, str], str] | None:
        got = ev.get(name)
        return got[0] if got else None

    # Edited single occurrences replace the matching instance of their recurring master.
    overridden: set[tuple[str, datetime]] = set()
    for ev in raw_events:
        rid, uid = first(ev, "RECURRENCE-ID"), first(ev, "UID")
        if rid and uid:
            when = _parse_when(rid[1], rid[0], local)
            if when:
                overridden.add((uid[1], when[0].replace(tzinfo=when[1]).astimezone(timezone.utc)))

    out = []
    for ev in raw_events:
        start_raw = first(ev, "DTSTART")
        when = _parse_when(start_raw[1], start_raw[0], local) if start_raw else None
        status = first(ev, "STATUS")
        if not when or (status and status[1].strip().upper() == "CANCELLED"):
            continue
        wall, zone, all_day = when
        end_raw, dur_raw = first(ev, "DTEND"), first(ev, "DURATION")
        length = timedelta(days=1) if all_day else timedelta(0)
        if end_raw:
            end = _parse_when(end_raw[1], end_raw[0], local)
            if end:
                length = (end[0] - wall) if all_day or end[1] == zone else end[0].replace(tzinfo=end[1]) - wall.replace(tzinfo=zone)
        elif dur_raw:
            length = _parse_duration(dur_raw[1]) or length
        if length < timedelta(0):
            length = timedelta(0)

        # Recurrences are expanded in the event's own wall time so they survive DST changes.
        lo = window_start.astimezone(zone).replace(tzinfo=None) - length
        hi = window_end.astimezone(zone).replace(tzinfo=None)
        starts = {wall}
        rule = first(ev, "RRULE")
        is_override = "RECURRENCE-ID" in ev
        if rule and not is_override:
            starts |= set(_expand(rule[1], wall, zone, lo, hi))
        for params, value in ev.get("RDATE", []):
            for part in value.split(","):
                got = _parse_when(part.split("/")[0], params, local)
                if got:
                    starts.add(got[0] if all_day else got[0].replace(tzinfo=got[1]).astimezone(zone).replace(tzinfo=None))
        excluded = set()
        for params, value in ev.get("EXDATE", []):
            for part in value.split(","):
                got = _parse_when(part, params, local)
                if got:
                    excluded.add(got[0] if all_day or got[2] else got[0].replace(tzinfo=got[1]).astimezone(zone).replace(tzinfo=None))

        uid = first(ev, "UID")
        summary, location = first(ev, "SUMMARY"), first(ev, "LOCATION")
        for s in starts - excluded:
            begin = s.replace(tzinfo=zone)
            if not is_override and uid and (uid[1], begin.astimezone(timezone.utc)) in overridden:
                continue
            finish = (s + length).replace(tzinfo=zone) if all_day else (begin.astimezone(timezone.utc) + length)
            begin, finish = begin.astimezone(local), finish.astimezone(local)
            if begin >= window_end or finish < window_start or (finish == window_start and length):
                continue
            out.append({
                "title": _unescape(summary[1]).strip() if summary else "Busy",
                "location": _unescape(location[1]).split("\n")[0].strip() if location else "",
                "start": begin.isoformat(), "end": finish.isoformat(),
                "all_day": all_day, "calendar": calendar,
            })
    out.sort(key=lambda e: (e["start"][:10], not e["all_day"], e["start"], e["title"]))
    return out


def _expand(rule: str, wall: datetime, zone: Any, lo: datetime, hi: datetime) -> list[datetime]:
    parts = dict(p.split("=", 1) for p in rule.strip().split(";") if "=" in p)
    if parts.get("FREQ", "").upper() not in ("DAILY", "WEEKLY", "MONTHLY", "YEARLY"):
        return []
    until = parts.pop("UNTIL", None)
    if until:
        got = _parse_when(until, {}, zone)
        if got:
            end = got[0] + timedelta(days=1, seconds=-1) if got[2] else got[0].replace(tzinfo=got[1]).astimezone(zone).replace(tzinfo=None)
            if end < lo:
                return []
            hi = min(hi, end + timedelta(seconds=1))
    try:
        rr = rrulestr(";".join(f"{k}={v}" for k, v in parts.items()), dtstart=wall)
        return rr.between(lo - timedelta(seconds=1), hi)[:500]
    except (ValueError, TypeError, KeyError):
        return []


# --- RSS / Atom -------------------------------------------------------------------

def _plain(markup: str | None) -> str:
    text = re.sub(r"<(script|style)\b.*?</\1>", " ", markup or "", flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", html.unescape(text))
    text = re.sub(r"<[^>]+>", " ", html.unescape(text))
    return re.sub(r"\s+([,.;:!?])", r"\1", " ".join(text.split()))


def _feed_time(value: str | None) -> float:
    if not value:
        return 0.0
    value = value.strip()
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        try:
            dt = parsedate_to_datetime(value)
        except (ValueError, TypeError, IndexError):
            return 0.0
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp()


def _feed_picture(el: ET.Element) -> tuple[str, bool]:
    """The best picture a story carries and whether it is only a thumbnail, or ("", False)."""
    found: list[tuple[int, str]] = []
    markup = ""
    for c in el.iter():
        tag = c.tag.rsplit("}", 1)[-1].lower() if isinstance(c.tag, str) else ""
        url, kind = c.get("url") or "", f"{c.get('medium') or ''} {c.get('type') or ''}"
        if url and (tag == "thumbnail" or tag in ("content", "enclosure") and ("image" in kind or not kind.strip() and re.search(r"\.(jpe?g|png|webp)\b", url, re.I))):
            width = c.get("width") or ""
            found.append((int(width) if width.isdigit() else 0 if tag == "thumbnail" else 600, url))
        elif tag in ("description", "summary", "encoded", "content"):
            markup += c.text or ""
    if not found:
        for img in re.findall(r"<img\b[^>]*>", markup if "<img" in markup else html.unescape(markup), re.I):
            src = re.search(r"""\bsrc\s*=\s*["']([^"']+)""", img, re.I)
            if src and not re.search(r"""\b(?:width|height)\s*=\s*["']?[01]\b""", img, re.I):  # not a tracking pixel
                found.append((600, html.unescape(src[1])))
                break
    if not found:
        return "", False
    width, url = max(found, key=lambda f: f[0])
    larger = re.sub(r"(//ichef\.bbci\.co\.uk/ace/\w+)/240/", r"\1/976/", url)  # the BBC lists only its smallest size
    if larger != url:
        width, url = 976, larger
    return (url.strip(), width < 480) if url.strip().startswith(("http://", "https://")) else ("", False)


def page_picture(page: str) -> str:
    """The preview picture an article's web page names for links to it."""
    for tag in re.findall(r"<meta\b[^>]*>", page, re.I):
        if re.search(r"""\b(?:property|name)\s*=\s*["'](?:og:image(?::secure_url|:url)?|twitter:image)["']""", tag, re.I):
            got = re.search(r"""\bcontent\s*=\s*(?:"([^"]+)"|'([^']+)')""", tag, re.I)
            if got:
                return html.unescape(got[1] or got[2]).strip()
    return ""


def parse_feed(data: bytes, source: str = "", limit: int = 25) -> list[dict[str, Any]]:
    if b"<!ENTITY" in data[:20000]:
        raise ValueError("feed uses custom XML entities; refusing to parse")
    try:
        root = ET.fromstring(data.lstrip())
    except ET.ParseError as exc:
        raise ValueError("not an RSS or Atom feed") from exc

    def name(el: ET.Element) -> str:
        return el.tag.rsplit("}", 1)[-1].lower() if isinstance(el.tag, str) else ""

    def child(el: ET.Element, *names: str) -> ET.Element | None:
        for want in names:
            for c in el:
                if name(c) == want:
                    return c
        return None

    def content(el: ET.Element | None) -> str:
        return "" if el is None else "".join(el.itertext()) if len(el) else (el.text or "")

    if name(root) not in ("rss", "rdf", "feed"):
        raise ValueError("not an RSS or Atom feed")
    channel = child(root, "channel")
    title = source or _plain(content(child(channel if channel is not None else root, "title")))
    items = []
    for el in root.iter():
        if name(el) not in ("item", "entry"):
            continue
        headline = _plain(content(child(el, "title")))
        if not headline:
            continue
        summary = _plain(content(child(el, "description", "summary", "encoded", "content")))
        paper = _plain(content(child(el, "source")))
        if paper and headline.endswith(" - " + paper):  # Google News: "Headline - Newspaper"
            headline = headline[:-len(paper) - 3]
        else:
            paper = ""
        if summary.startswith("Article URL:") or summary.lower().startswith(headline.lower()):  # only links, or the headline again
            summary = ""
        link = next((c.get("href") or c.text or "" for c in el if name(c) == "link" and c.get("rel", "alternate") == "alternate"), "").strip()
        image, small = _feed_picture(el)
        items.append({
            "title": headline[:300],
            "summary": summary[:600],
            "source": (paper or title)[:40],
            "link": link, "image": image, "small": small,
            "time": _feed_time(content(child(el, "pubdate", "published", "updated", "date"))),
        })
        if len(items) >= limit:
            break
    return items


def merge_news(feeds: list[list[dict[str, Any]]], limit: int = 40) -> list[dict[str, Any]]:
    """Interleave feeds so one busy source cannot crowd out the others; drop duplicate headlines."""
    queues = [sorted(f, key=lambda i: -i["time"]) for f in feeds if f]
    queues.sort(key=lambda q: -q[0]["time"])
    out, seen = [], set()
    while any(queues) and len(out) < limit:
        for q in queues:
            while q:
                item = q.pop(0)
                key = re.sub(r"\W+", "", item["title"].lower())
                if key not in seen:
                    seen.add(key)
                    out.append(item)
                    break
    return out[:limit]


# --- On this day --------------------------------------------------------------------

def parse_history(raw: dict[str, Any], limit: int = 6) -> list[dict[str, Any]]:
    items = [{"year": int(e["year"]), "text": _plain(e.get("text"))} for e in raw.get("selected") or []
             if isinstance(e.get("year"), int) and e.get("text")]
    items = [i for i in items if 20 <= len(i["text"]) <= 220]
    if len(items) > limit:  # spread the picks across the centuries
        items.sort(key=lambda i: i["year"])
        items = [items[round(k * (len(items) - 1) / (limit - 1))] for k in range(limit)]
    return sorted(items, key=lambda i: i["year"])


# --- quotes ---------------------------------------------------------------------------
# Public-domain texts and translations only (Long, Gummere, Basore, Legge, Arnold, Trotter).
QUOTES: list[tuple[str, str]] = [
    ("If it is not right, do not do it: if it is not true, do not say it.", "Marcus Aurelius, Meditations"),
    ("The best way of avenging thyself is not to become like the wrong doer.", "Marcus Aurelius, Meditations"),
    ("No longer talk at all about the kind of man that a good man ought to be, but be such.", "Marcus Aurelius, Meditations"),
    ("Such as are thy habitual thoughts, such also will be the character of thy mind; for the soul is dyed by the thoughts.", "Marcus Aurelius, Meditations"),
    ("Look within. Within is the fountain of good, and it will ever bubble up, if thou wilt ever dig.", "Marcus Aurelius, Meditations"),
    ("The universe is transformation: life is opinion.", "Marcus Aurelius, Meditations"),
    ("Men are disturbed not by the things which happen, but by the opinions about the things.", "Epictetus, Enchiridion"),
    ("It is not the man who has too little, but the man who craves more, that is poor.", "Seneca, Moral Letters"),
    ("We suffer more often in imagination than in reality.", "Seneca, Moral Letters"),
    ("While we are postponing, life speeds by.", "Seneca, Moral Letters"),
    ("As long as you live, keep learning how to live.", "Seneca, Moral Letters"),
    ("It is not that we have a short time to live, but that we waste a lot of it.", "Seneca, On the Shortness of Life"),
    ("The journey of a thousand li commenced with a single step.", "Lao Tzu, Tao Te Ching"),
    ("He who knows other men is discerning; he who knows himself is intelligent.", "Lao Tzu, Tao Te Ching"),
    ("Let right deeds be thy motive, not the fruit which comes from them.", "Bhagavad Gita, tr. Edwin Arnold"),
    ("Things do not change; we change.", "Henry David Thoreau, Walden"),
    ("To affect the quality of the day, that is the highest of arts.", "Henry David Thoreau, Walden"),
    ("Only that day dawns to which we are awake.", "Henry David Thoreau, Walden"),
    ("If you have built castles in the air, your work need not be lost; that is where they should be. Now put the foundations under them.", "Henry David Thoreau, Walden"),
    ("Nothing great was ever achieved without enthusiasm.", "Ralph Waldo Emerson, Circles"),
    ("The only way to have a friend is to be one.", "Ralph Waldo Emerson, Friendship"),
    ("Nothing can bring you peace but yourself.", "Ralph Waldo Emerson, Self-Reliance"),
    ("Hitch your wagon to a star.", "Ralph Waldo Emerson"),
    ("Well done is better than well said.", "Benjamin Franklin, Poor Richard's Almanack"),
    ("Lost time is never found again.", "Benjamin Franklin, Poor Richard's Almanack"),
    ("Little strokes fell great oaks.", "Benjamin Franklin, Poor Richard's Almanack"),
    ("There is nothing either good or bad, but thinking makes it so.", "William Shakespeare, Hamlet"),
    ("Our doubts are traitors, and make us lose the good we oft might win, by fearing to attempt.", "William Shakespeare, Measure for Measure"),
    ("Hope is the thing with feathers that perches in the soul.", "Emily Dickinson"),
    ("Forever is composed of nows.", "Emily Dickinson"),
    ("I am large, I contain multitudes.", "Walt Whitman, Song of Myself"),
    ("If you shed tears when you miss the sun, you also miss the stars.", "Rabindranath Tagore, Stray Birds"),
    ("Let life be beautiful like summer flowers and death like autumn leaves.", "Rabindranath Tagore, Stray Birds"),
    ("The butterfly counts not months but moments, and has time enough.", "Rabindranath Tagore, Fireflies"),
    ("To see a World in a Grain of Sand and a Heaven in a Wild Flower.", "William Blake, Auguries of Innocence"),
    ("No bird soars too high, if he soars with his own wings.", "William Blake, The Marriage of Heaven and Hell"),
    ("What is now proved was once only imagined.", "William Blake, The Marriage of Heaven and Hell"),
    ("The heart has its reasons, which reason does not know.", "Blaise Pascal, Pensées"),
    ("What do we live for, if it is not to make life less difficult to each other?", "George Eliot, Middlemarch"),
    ("There is no charm equal to tenderness of heart.", "Jane Austen, Emma"),
    ("I am no bird; and no net ensnares me.", "Charlotte Brontë, Jane Eyre"),
    ("If I have seen further it is by standing on the shoulders of giants.", "Isaac Newton, letter to Robert Hooke"),
    ("A man who dares to waste one hour of time has not discovered the value of life.", "Charles Darwin, letter to Susan Darwin"),
    ("In the fields of observation chance favors only the prepared mind.", "Louis Pasteur"),
]


def quote_for(day: date, offset: int = 0) -> tuple[str, str]:
    # A stride coprime with the list length visits every quote before repeating, without neighbours clustering by author.
    return QUOTES[((day.toordinal() + offset) * 17) % len(QUOTES)]


def day_bounds(now: datetime, days: int) -> tuple[datetime, datetime]:
    start = datetime.combine(now.date(), dtime(0), now.tzinfo)
    return start, start + timedelta(days=days)
