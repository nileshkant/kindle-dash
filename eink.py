"""E-Ink drawing toolkit: fonts with glyph fallback, crisp text, anti-aliased shapes, icons.

Everything is drawn dark-on-light in 8-bit gray. Dark mode is produced by inverting the
finished frame, so screens never need to know which theme is active.
"""

from __future__ import annotations

import io
import math
import re
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable

from PIL import Image, ImageDraw, ImageFont, ImageOps

try:
    import uharfbuzz as hb
except ImportError:  # no ready-made package for this computer: such text is still drawn, only less well
    hb = None

# The panel shows 16 grays: every constant is a multiple of 17 so it maps to exactly one of them.
INK = 0
SOFT = 68      # secondary text
MUTE = 102     # tertiary text (still > 5:1 on paper)
FAINT = 170    # disabled / decorative
RULE = 204     # hairlines
FILL = 238     # card background
PAPER = 255

_MAC = "/System/Library/Fonts/"
_WIN = "C:/Windows/Fonts/"
_DJV = "/usr/share/fonts/truetype/dejavu/"
_LIB = "/usr/share/fonts/truetype/liberation/"

FONT_CANDIDATES: dict[str, list[tuple[str, int]]] = {
    "regular": [(_MAC + "Avenir Next.ttc", 7), (_MAC + "HelveticaNeue.ttc", 0), (_WIN + "segoeui.ttf", 0), (_LIB + "LiberationSans-Regular.ttf", 0), (_DJV + "DejaVuSans.ttf", 0)],
    "medium": [(_MAC + "Avenir Next.ttc", 5), (_MAC + "HelveticaNeue.ttc", 10), (_WIN + "segoeui.ttf", 0), (_LIB + "LiberationSans-Regular.ttf", 0), (_DJV + "DejaVuSans.ttf", 0)],
    "demi": [(_MAC + "Avenir Next.ttc", 2), (_MAC + "HelveticaNeue.ttc", 1), (_WIN + "seguisb.ttf", 0), (_LIB + "LiberationSans-Bold.ttf", 0), (_DJV + "DejaVuSans-Bold.ttf", 0)],
    "bold": [(_MAC + "Avenir Next.ttc", 0), (_MAC + "HelveticaNeue.ttc", 1), (_WIN + "segoeuib.ttf", 0), (_LIB + "LiberationSans-Bold.ttf", 0), (_DJV + "DejaVuSans-Bold.ttf", 0)],
    "heavy": [(_MAC + "Avenir Next.ttc", 8), (_MAC + "HelveticaNeue.ttc", 9), (_WIN + "seguibl.ttf", 0), (_LIB + "LiberationSans-Bold.ttf", 0), (_DJV + "DejaVuSans-Bold.ttf", 0)],
    "serif": [(_MAC + "Supplemental/Baskerville.ttc", 0), (_WIN + "georgia.ttf", 0), (_LIB + "LiberationSerif-Regular.ttf", 0), (_DJV + "DejaVuSerif.ttf", 0)],
    "serif_demi": [(_MAC + "Supplemental/Baskerville.ttc", 4), (_WIN + "georgiab.ttf", 0), (_LIB + "LiberationSerif-Bold.ttf", 0), (_DJV + "DejaVuSerif-Bold.ttf", 0)],
    "serif_bold": [(_MAC + "Supplemental/Baskerville.ttc", 1), (_WIN + "georgiab.ttf", 0), (_LIB + "LiberationSerif-Bold.ttf", 0), (_DJV + "DejaVuSerif-Bold.ttf", 0)],
    "serif_italic": [(_MAC + "Supplemental/Baskerville.ttc", 2), (_WIN + "georgiai.ttf", 0), (_LIB + "LiberationSerif-Italic.ttf", 0), (_DJV + "DejaVuSerif.ttf", 0)],
}

# Tried in order for any character the primary face has no glyph for (₹, Devanagari, CJK, arrows…).
# (path, regular face index, bold face index)
FALLBACKS: list[tuple[str, int, int]] = [
    (_MAC + "HelveticaNeue.ttc", 0, 1),
    (_MAC + "Kohinoor.ttc", 0, 3),
    (_MAC + "NotoSansKannada.ttc", 3, 6),
    (_MAC + "KohinoorTelugu.ttc", 0, 3),
    (_MAC + "KohinoorBangla.ttc", 0, 3),
    (_MAC + "Hiragino Sans GB.ttc", 0, 2),
    (_MAC + "Supplemental/Arial Unicode.ttf", 0, 0),
    (_MAC + "Apple Symbols.ttf", 0, 0),
    *((_WIN + name, 0, 0) for name in ("Nirmala.ttc", "Nirmala.ttf", "YuGothR.ttc", "msyh.ttc", "malgun.ttf", "seguisym.ttf")),
    (_DJV + "DejaVuSans.ttf", 0, 0),
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 0, 0),
    *((f"/usr/share/fonts/truetype/noto/NotoSans{script}-Regular.ttf", 0, 0) for script in ("Devanagari", "Kannada", "Telugu", "Tamil", "Bengali", "Arabic", "Symbols2")),
]
# A traditional, high-contrast Devanagari beside the serif Latin of headlines.
SERIF_FALLBACKS: list[tuple[str, int, int]] = [
    (_MAC + "Supplemental/ITFDevanagari.ttc", 4, 1),
    ("/usr/share/fonts/truetype/noto/NotoSerifDevanagari-Regular.ttf", 0, 0),
]
_EMOJI_FONT = _MAC + "Apple Color Emoji.ttc"
_EMOJI_STRIKE = 160
_NOTDEF_PROBE = "\U0010fffe"


@lru_cache(maxsize=512)
def _load(path: str, index: int, size: int) -> ImageFont.FreeTypeFont | None:
    if not Path(path).exists():
        return None
    try:
        return ImageFont.truetype(path, size, index=index)
    except OSError:
        return None


@lru_cache(maxsize=512)
def get_font(style: str, size: int) -> Any:
    for path, idx in FONT_CANDIDATES.get(style, FONT_CANDIDATES["regular"]):
        font = _load(path, idx, size)
        if font:
            return font
    return ImageFont.load_default(size)


@lru_cache(maxsize=8192)
def _has_glyph(path: str, index: int, ch: str) -> bool:
    font = _load(path, index, 32)
    if font is None:
        return False
    mask = font.getmask(ch)
    if mask.size[0] == 0:
        return False
    missing = font.getmask(_NOTDEF_PROBE)
    return mask.size != missing.size or bytes(mask) != bytes(missing)


def _primary(style: str) -> tuple[str, int] | None:
    for path, idx in FONT_CANDIDATES.get(style, FONT_CANDIDATES["regular"]):
        if _load(path, idx, 32):
            return path, idx
    return None


def _is_emoji(ch: str) -> bool:
    cp = ord(ch)
    return cp >= 0x1F000 or 0x2600 <= cp <= 0x27BF or cp in (0x2B50, 0x2B55, 0x231A, 0x231B, 0x23F0, 0x23F3)


_OPENING = re.compile(r"(?:(?<=[\s(\[“])|^)'(?=\S)")
_CLOSING = re.compile(r"(?<=\S)'")  # also the apostrophe in don't


_JOINERS = "\u200c\u200d"
_COMPLEX = re.compile("[\u0590-\u109f\u1780-\u18af\ua8e0-\ua8ff\ufb1d-\ufdff\ufe70-\ufefc]")


def is_complex(text: str) -> bool:
    """True for scripts whose letters change shape or order next to each other."""
    return _COMPLEX.search(text) is not None


def leading_for(text: str, leading: float) -> float:
    """Signs above and below the letters need more room between lines than Latin text."""
    return max(leading, 1.32) if is_complex(text) else leading


def _cut(text: str, i: int) -> int:
    """Move a cut to the left until it no longer separates a letter from its signs."""
    while 0 < i < len(text) and (unicodedata.category(text[i])[0] == "M" or text[i] in _JOINERS or text[i - 1] in _JOINERS
                                 or unicodedata.combining(text[i - 1]) == 9):
        i -= 1
    return i


class Shaped:
    """A font at one size, laid out and drawn by HarfBuzz."""

    def __init__(self, path: str, index: int, size: int) -> None:
        self.font = hb.Font(hb.Face(hb.Blob.from_file_path(path), index))
        self.font.scale = (size * 64, size * 64)

    def _shape(self, text: str) -> Any:
        buf = hb.Buffer()
        buf.add_str(text)
        buf.guess_segment_properties()
        hb.shape(self.font, buf)
        return buf

    @lru_cache(maxsize=4096)
    def getlength(self, text: str) -> float:
        return sum(p.x_advance for p in self._shape(text).glyph_positions) / 64

    def draw(self, img: Image.Image, x: float, y: float, text: str, fill: int) -> None:
        buf, pen, at = self._shape(text), hb.RasterDraw(), 0
        pen.scale_factor = (64, 64)
        for glyph, pos in zip(buf.glyph_infos, buf.glyph_positions):
            pen.transform = (1, 0, 0, 1, at + pos.x_offset, pos.y_offset)
            pen.draw_glyph(self.font, glyph.codepoint)
            at += pos.x_advance
        out = pen.render()
        box = out.extents
        if box.width and box.height:
            mask = Image.frombytes("L", (box.width, box.height), out.buffer, "raw", "L", box.stride, -1)
            img.paste(fill, (round(x) + box.x_origin, round(y) - box.y_origin - box.height), mask)


@lru_cache(maxsize=256)
def _shaped(path: str, index: int, size: int) -> Shaped:
    return Shaped(path, index, size)


def clean_text(text: Any) -> str:
    """Drop control / zero-width characters and collapse whitespace."""
    out: list[str] = []
    for ch in str(text or ""):
        if ch in "\t\n\r":
            out.append(" ")
        elif ch in _JOINERS and out and is_complex(out[-1]):
            out.append(ch)  # these choose between two spellings in Indic and Persian text
        elif ch in "\u200d\ufe0e\ufe0f\u20e3" or 0x1F3FB <= ord(ch) <= 0x1F3FF:
            continue
        elif unicodedata.category(ch) in ("Cc", "Cf", "Cs", "Co", "Cn"):
            continue
        else:
            out.append(ch)
    return _CLOSING.sub("’", _OPENING.sub("‘", " ".join("".join(out).split())))


@lru_cache(maxsize=8192)
def _face_for(style: str, ch: str) -> tuple[str, int] | str | None:
    """Return (path, index) able to draw `ch`, 'emoji', or None if nothing on this system can."""
    prim = _primary(style)
    if ch.isspace() or prim is None or (ch.isascii() and ch.isprintable()):
        return prim
    if _has_glyph(*prim, ch):
        return prim
    if ord(ch) >= 0x1F000 and Path(_EMOJI_FONT).exists():
        return "emoji"
    bold = style in ("demi", "bold", "heavy", "serif_demi", "serif_bold")
    for path, regular, heavy in (SERIF_FALLBACKS if style.startswith("serif") else []) + FALLBACKS:
        idx = heavy if bold else regular
        if bold:
            other = path.replace("-Regular.", "-Bold.").replace("Nirmala.ttf", "NirmalaB.ttf")
            path = other if Path(other).exists() else path
        if _has_glyph(path, idx, ch):
            return path, idx
    if _is_emoji(ch) and Path(_EMOJI_FONT).exists():
        return "emoji"
    return None


@lru_cache(maxsize=4096)
def _runs(style: str, size: int, text: str) -> tuple[tuple[Any, str], ...]:
    """Split text into (font | 'emoji', substring) runs; characters nothing can draw are dropped."""
    if text.isascii():
        return ((get_font(style, size), text),)
    runs: list[list[Any]] = []
    for ch in text:
        if runs and is_complex(runs[-1][1]) and (ch in _JOINERS or unicodedata.category(ch)[0] == "M"):
            runs[-1][1] += ch  # a sign belongs to the letter before it
            continue
        face = _face_for(style, ch)
        if face is None and _primary(style) is not None:
            continue
        if runs and (runs[-1][0] == face or (ch.isspace() and runs[-1][0] != "emoji")):
            runs[-1][1] += ch
        else:
            runs.append([face, ch])
    out = []
    for face, chunk in runs:
        if face == "emoji":
            out.append(("emoji", chunk))
        elif face and hb and is_complex(chunk):
            out.append((_shaped(face[0], face[1], size), chunk))
        else:
            out.append((_load(face[0], face[1], size) if face else get_font(style, size), chunk))
    return tuple(out)


@lru_cache(maxsize=256)
def _emoji_glyph(ch: str, size: int) -> Image.Image | None:
    font = _load(_EMOJI_FONT, 0, _EMOJI_STRIKE)
    if font is None:
        return None
    canvas = Image.new("RGBA", (_EMOJI_STRIKE + 40, _EMOJI_STRIKE + 40), (255, 255, 255, 0))
    try:
        ImageDraw.Draw(canvas).text((10, 10), ch, font=font, embedded_color=True)
    except Exception:
        return None
    box = canvas.getbbox()
    if not box:
        return None
    glyph = canvas.crop(box)
    glyph.thumbnail((size, size), Image.Resampling.LANCZOS)
    return glyph


@lru_cache(maxsize=8192)
def text_width(text: str, style: str, size: int, track: int = 0) -> int:
    total, spaced = 0.0, 0
    for font, chunk in _runs(style, size, text):
        spaced += 0 if isinstance(font, Shaped) else len(chunk)
        total += len(chunk) * size * 1.12 if font == "emoji" else font.getlength(chunk)
    return math.ceil(total + track * max(0, spaced - 1))


def truncate(text: str, style: str, size: int, max_w: int) -> str:
    if text_width(text, style, size) <= max_w:
        return text
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if text_width(text[:mid].rstrip() + "…", style, size) <= max_w:
            lo = mid
        else:
            hi = mid - 1
    return text[:_cut(text, lo)].rstrip(" ,.;:-–—") + "…"


def wrap(text: str, style: str, size: int, max_w: int, max_lines: int = 99) -> list[str]:
    """Greedy word wrap. Over-long words are split; overflow past max_lines ends in an ellipsis."""
    words = text.split()
    lines: list[str] = []
    cur = ""
    while words:
        word = words.pop(0)
        trial = f"{cur} {word}" if cur else word
        if text_width(trial, style, size) <= max_w:
            cur = trial
            continue
        if cur:
            if len(lines) == max_lines - 1:
                lines.append(truncate(" ".join([cur, word, *words]), style, size, max_w))
                return lines
            lines.append(cur)
            cur = ""
            words.insert(0, word)
            continue
        cut = len(word)
        while cut > 1 and text_width(word[:cut], style, size) > max_w:
            cut -= 1
        cut = _cut(word, cut) or cut
        cur = word[:cut]
        if word[cut:]:
            words.insert(0, word[cut:])
    if cur:
        lines.append(cur)
    return lines


def fit_size(text: str, style: str, max_w: int, sizes: tuple[int, ...]) -> int:
    for size in sizes:
        if text_width(text, style, size) <= max_w:
            return size
    return sizes[-1]


_SS = 4  # shape supersampling


class Canvas:
    def __init__(self, img: Image.Image) -> None:
        self.img = img
        self.w, self.h = img.size
        self.d = ImageDraw.Draw(img)

    # --- text -----------------------------------------------------------------
    def text(self, x: float, y: float, text: str, style: str = "regular", size: int = 36, fill: int = INK,
             align: str = "l", max_w: int | None = None, track: int = 0) -> int:
        """Draw text with its *baseline* at y. Returns the advance width."""
        if max_w is not None:
            text = truncate(text, style, size, max_w)
        width = text_width(text, style, size, track)
        if align == "r":
            x -= width
        elif align == "c":
            x -= width / 2
        x0 = x
        for font, chunk in _runs(style, size, text):
            if font == "emoji":
                for ch in chunk:
                    glyph = _emoji_glyph(ch, int(size * 1.02))
                    if glyph:
                        self.img.paste(glyph.convert("L"), (round(x), round(y - size * 0.84)), glyph.getchannel("A"))
                    x += size * 1.12
            elif isinstance(font, Shaped):
                font.draw(self.img, x, y, chunk, fill)
                x += font.getlength(chunk)
            elif track:
                for ch in chunk:
                    self.d.text((round(x), y), ch, font=font, fill=fill, anchor="ls")
                    x += font.getlength(ch) + track
            else:
                self.d.text((round(x), y), chunk, font=font, fill=fill, anchor="ls")
                x += font.getlength(chunk)
        return math.ceil(width if x0 is not None else 0)

    def vtext(self, x: float, cy: float, text: str, style: str = "regular", size: int = 36, **kw: Any) -> int:
        """Draw text optically centred (on cap height) around cy."""
        return self.text(x, round(cy + size * 0.355), text, style, size, **kw)

    def para(self, x: float, y: float, text: str, style: str, size: int, max_w: int, max_lines: int = 99,
             leading: float = 1.28, fill: int = INK, align: str = "l") -> float:
        """Draw a wrapped paragraph whose first baseline is y. Returns the y of the next baseline."""
        for line in wrap(text, style, size, max_w, max_lines):
            self.text(x, y, line, style, size, fill=fill, align=align)
            y += round(size * leading_for(text, leading))
        return y

    def label(self, x: float, y: float, text: str, size: int = 27, fill: int = INK, align: str = "l") -> int:
        """Tracked small-caps style section label."""
        return self.text(x, y, text.upper(), "bold", size, fill=fill, align=align, track=2)

    # --- shapes ---------------------------------------------------------------
    def rule(self, x1: float, y: float, x2: float, fill: int = RULE, width: int = 2) -> None:
        self.d.rectangle([round(x1), round(y), round(x2), round(y) + width - 1], fill=fill)

    def vrule(self, x: float, y1: float, y2: float, fill: int = RULE, width: int = 2) -> None:
        self.d.rectangle([round(x), round(y1), round(x) + width - 1, round(y2)], fill=fill)

    def aa(self, box: tuple[float, float, float, float], paint: Callable[[ImageDraw.ImageDraw, Callable[[float], float], Callable[[float], float]], None], fill: int = INK) -> None:
        """Paint an anti-aliased mask. `paint(draw, X, Y)` receives page→mask coordinate mappers."""
        x1, y1 = math.floor(box[0]) - 2, math.floor(box[1]) - 2
        x2, y2 = math.ceil(box[2]) + 3, math.ceil(box[3]) + 3
        mask = Image.new("L", ((x2 - x1) * _SS, (y2 - y1) * _SS), 0)
        paint(ImageDraw.Draw(mask), lambda x: (x - x1) * _SS, lambda y: (y - y1) * _SS)
        self.img.paste(fill, (x1, y1, x2, y2), mask.reduce(_SS))

    def round_rect(self, box: tuple[float, float, float, float], radius: float = 16, fill: int | None = None,
                   outline: int | None = None, width: int = 3) -> None:
        def body(inset: float) -> Callable[..., None]:
            def paint(d: ImageDraw.ImageDraw, X: Any, Y: Any) -> None:
                d.rounded_rectangle([X(box[0] + inset), Y(box[1] + inset), X(box[2] - inset), Y(box[3] - inset)],
                                    radius=max(0, radius - inset) * _SS, fill=255)
            return paint

        if box[2] <= box[0] or box[3] <= box[1]:
            return
        if outline is not None:
            self.aa(box, body(0), outline)
            self.aa(box, body(width), PAPER if fill is None else fill)
        elif fill is not None:
            self.aa(box, body(0), fill)

    def circle(self, cx: float, cy: float, r: float, fill: int | None = INK, outline: int | None = None, width: int = 3) -> None:
        self.round_rect((cx - r, cy - r, cx + r, cy + r), r, fill, outline, width)

    def stroke(self, pts: list[tuple[float, float]], width: float = 4, fill: int = INK) -> None:
        """Anti-aliased polyline with round joins and caps."""
        if len(pts) < 2:
            return
        r = width / 2
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]

        def paint(d: ImageDraw.ImageDraw, X: Any, Y: Any) -> None:
            mapped = [(X(a), Y(b)) for a, b in pts]
            d.line(mapped, fill=255, width=max(1, round(width * _SS)), joint="curve")
            rr = r * _SS
            for px, py in (mapped[0], mapped[-1]):
                d.ellipse([px - rr, py - rr, px + rr, py + rr], fill=255)

        self.aa((min(xs) - r, min(ys) - r, max(xs) + r, max(ys) + r), paint, fill)

    def arc(self, cx: float, cy: float, r: float, start: float, end: float, width: float, fill: int = INK) -> None:
        """Ring segment, degrees clockwise from 12 o'clock."""
        if end - start <= 0:
            return

        def paint(d: ImageDraw.ImageDraw, X: Any, Y: Any) -> None:
            d.arc([X(cx - r), Y(cy - r), X(cx + r), Y(cy + r)], start - 90, end - 90, fill=255, width=round(width * _SS))

        self.aa((cx - r, cy - r, cx + r, cy + r), paint, fill)

    def polygon(self, pts: list[tuple[float, float]], fill: int) -> None:
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        self.aa((min(xs), min(ys), max(xs), max(ys)), lambda d, X, Y: d.polygon([(X(a), Y(b)) for a, b in pts], fill=255), fill)

    # --- small components -----------------------------------------------------
    def pill(self, x: float, cy: float, text: str, size: int = 26, filled: bool = True, pad: int = 16, height: int | None = None,
             align: str = "l", min_w: int = 0) -> int:
        width = max(min_w, text_width(text, "bold", size) + pad * 2)
        height = height or round(size * 1.65)
        if align == "r":
            x -= width
        self.round_rect((x, cy - height / 2, x + width, cy + height / 2), height * 0.28, fill=INK if filled else PAPER,
                        outline=None if filled else INK, width=3)
        self.vtext(x + width / 2, cy, text, "bold", size, fill=PAPER if filled else INK, align="c")
        return width

    def checkbox(self, x: float, cy: float, size: int, checked: bool, heavy: bool = False) -> None:
        box = (x, cy - size / 2, x + size, cy + size / 2)
        if checked:
            self.round_rect(box, size * 0.24, fill=MUTE)
            top = cy - size / 2
            self.stroke([(x + size * 0.24, top + size * 0.53), (x + size * 0.43, top + size * 0.71), (x + size * 0.77, top + size * 0.31)], size * 0.11, PAPER)
        else:
            self.round_rect(box, size * 0.24, fill=PAPER, outline=INK, width=6 if heavy else 3)

    def sparkline(self, box: tuple[float, float, float, float], series: list[float], width: float = 4,
                  area: int | None = FILL, dot: bool = True) -> None:
        if len(series) < 2:
            return
        x1, y1, x2, y2 = box
        lo, hi = min(series), max(series)
        span = (hi - lo) or 1.0
        pad = 8
        pts = [(x1 + i / (len(series) - 1) * (x2 - x1 - pad), y2 - pad - (v - lo) / span * (y2 - y1 - 2 * pad)) for i, v in enumerate(series)]
        if area is not None:
            self.polygon([(pts[0][0], y2), *pts, (pts[-1][0], y2)], area)
        self.stroke(pts, width)
        if dot:
            self.circle(pts[-1][0], pts[-1][1], width * 1.7)

    def battery(self, right: float, cy: float, level: int, charging: bool = False) -> int:
        """Small battery glyph, right edge at `right`. Returns its total width including the number."""
        bw, bh = 44, 22
        x = right - bw - 5
        self.round_rect((x, cy - bh / 2, x + bw, cy + bh / 2), 6, fill=PAPER, outline=SOFT, width=3)
        self.round_rect((x + bw + 1, cy - 5, x + bw + 5, cy + 5), 2, fill=SOFT)
        inner = max(3, (bw - 12) * max(0, min(100, level)) / 100)
        self.round_rect((x + 6, cy - bh / 2 + 6, x + 6 + inner, cy + bh / 2 - 6), 2, fill=INK if level <= 20 else SOFT)
        if charging:
            self.polygon([(x + 26, cy - 15), (x + 13, cy + 3), (x + 21, cy + 3), (x + 18, cy + 15), (x + 31, cy - 3), (x + 23, cy - 3)], INK)
        tw = self.vtext(x - 10, cy, f"{level}%", "medium", 26, fill=SOFT, align="r")
        return bw + 15 + tw

    def icon(self, cx: float, cy: float, size: int, kind: str) -> None:
        mask = _icon_mask(kind, int(size))
        self.img.paste(INK, (round(cx - size / 2), round(cy - size / 2)), mask)


# --- weather icons ------------------------------------------------------------

@lru_cache(maxsize=256)
def _icon_mask(kind: str, size: int) -> Image.Image:
    """Geometric line icons, drawn at 4x and reduced so curves stay smooth on a 300 ppi panel."""
    n = size * _SS
    img = Image.new("L", (n, n), 0)
    d = ImageDraw.Draw(img)
    lw = max(3.0, size / 19) * _SS

    def P(v: float) -> float:
        return v * n

    def disc(x: float, y: float, r: float, fill: int) -> None:
        d.ellipse([x - r, y - r, x + r, y + r], fill=fill)

    def line(x1: float, y1: float, x2: float, y2: float, w: float = lw) -> None:
        d.line([P(x1), P(y1), P(x2), P(y2)], fill=255, width=round(w))
        disc(P(x1), P(y1), w / 2, 255)
        disc(P(x2), P(y2), w / 2, 255)

    def cloud(ox: float, oy: float, s: float) -> None:
        lobes = [(-0.27, 0.02, 0.150), (-0.02, -0.10, 0.225), (0.25, 0.01, 0.165)]
        for inset, fill in ((0.0, 255), (lw, 0)):
            for lx, ly, lr in lobes:
                disc(P(ox + lx * s), P(oy + ly * s), P(lr * s) - inset, fill)
            left, right = P(ox - 0.27 * s), P(ox + 0.25 * s)
            d.rectangle([left, P(oy - 0.02 * s), right, P(oy + 0.172 * s) - inset], fill=fill)

    def sun(ox: float, oy: float, r: float, rays: float) -> None:
        for k in range(8):
            a = math.radians(k * 45)
            line(ox + math.cos(a) * (r + rays * 0.85), oy + math.sin(a) * (r + rays * 0.85),
                 ox + math.cos(a) * (r + rays * 1.75), oy + math.sin(a) * (r + rays * 1.75))
        disc(P(ox), P(oy), P(r), 255)
        disc(P(ox), P(oy), P(r) - lw, 0)

    def moon(ox: float, oy: float, r: float) -> None:
        for inset, fill in ((0.0, 255), (lw, 0)):
            m = Image.new("L", (n, n), 0)
            md = ImageDraw.Draw(m)
            rr = P(r) - inset
            md.ellipse([P(ox) - rr, P(oy) - rr, P(ox) + rr, P(oy) + rr], fill=255)
            cr = P(r * 0.86) + inset
            cx, cy = P(ox + r * 0.52), P(oy - r * 0.38)
            md.ellipse([cx - cr, cy - cr, cx + cr, cy + cr], fill=0)
            img.paste(fill, (0, 0), m)

    if kind == "sun":
        sun(0.5, 0.5, 0.20, 0.13)
    elif kind == "moon":
        moon(0.48, 0.52, 0.32)
    elif kind == "partly":
        sun(0.36, 0.36, 0.145, 0.095)
        cloud(0.56, 0.62, 0.86)
    elif kind == "partly-night":
        moon(0.34, 0.33, 0.21)
        cloud(0.56, 0.62, 0.86)
    elif kind == "rain":
        cloud(0.5, 0.42, 0.98)
        for x in (0.31, 0.50, 0.69):
            line(x, 0.71, x - 0.055, 0.88)
    elif kind == "snow":
        cloud(0.5, 0.42, 0.98)
        for x, y in ((0.30, 0.74), (0.50, 0.86), (0.70, 0.74)):
            disc(P(x), P(y), lw * 0.95, 255)
    elif kind == "storm":
        cloud(0.5, 0.40, 0.98)
        d.polygon([(P(0.54), P(0.62)), (P(0.37), P(0.82)), (P(0.48), P(0.82)), (P(0.42), P(0.98)), (P(0.63), P(0.75)), (P(0.51), P(0.75))], fill=255)
    elif kind == "fog":
        for y, half in ((0.34, 0.26), (0.50, 0.36), (0.66, 0.30)):
            line(0.5 - half, y, 0.5 + half, y)
    else:
        cloud(0.5, 0.53, 1.12)
    return img.reduce(_SS)


# --- output -------------------------------------------------------------------

_LEVELS = [round(v / 17) * 17 for v in range(256)]


def to_16_gray(img: Image.Image) -> Image.Image:
    return img.point(_LEVELS)


def invert(img: Image.Image) -> Image.Image:
    return ImageOps.invert(img)


def encode_png(img: Image.Image) -> bytes:
    # optimize=True costs >3 s on a dithered photo for a ~5% *larger* file than level 6; level 3 is the sweet spot.
    buf = io.BytesIO()
    img.save(buf, format="PNG", compress_level=3)
    return buf.getvalue()
