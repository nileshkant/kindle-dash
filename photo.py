"""Photo preparation for E-Ink: smart crop, tone mapping, 16-gray dithering, and a persistent cache."""

from __future__ import annotations

import hashlib
import math
import threading
from collections import OrderedDict
from pathlib import Path

from PIL import Image, ImageEnhance, ImageFilter, ImageOps, ImageStat

from storage import CACHE_DIR

Image.MAX_IMAGE_PIXELS = 120_000_000
_PIPELINE = "3"  # bump to invalidate prepared images on disk
_KEEP_ON_DISK = 500


def _smart_center(img: Image.Image, w: int, h: int) -> tuple[float, float]:
    """Crop towards the detail in the picture instead of blindly at its centre."""
    thumb = img.copy()
    thumb.thumbnail((160, 160))
    edges = thumb.filter(ImageFilter.FIND_EDGES).crop((2, 2, thumb.width - 2, thumb.height - 2))
    want = w / h
    have = thumb.width / thumb.height
    if abs(have - want) < 0.02:
        return 0.5, 0.5
    horizontal = have > want
    size = edges.width if horizontal else edges.height
    window = max(1, min(size, round((edges.height * want) if horizontal else (edges.width / want))))
    line = edges.resize((size, 1) if horizontal else (1, size), Image.Resampling.BOX)
    energy = list(line.tobytes())
    slack = size - window
    if slack <= 0:
        return 0.5, 0.5

    def score(off: int) -> float:
        centred = 1 - abs(off / slack - 0.5) * 0.35  # stay near the middle unless detail clearly pulls away
        return sum(energy[off:off + window]) * centred

    best = max(range(slack + 1), key=score) / slack
    return (best, 0.5) if horizontal else (0.5, best)


def _tone(img: Image.Image, tone: str) -> Image.Image:
    if tone == "soft":
        return ImageOps.autocontrast(img, cutoff=0.2)
    img = ImageOps.autocontrast(img, cutoff=0.6)
    median = ImageStat.Stat(img).median[0] / 255
    # E-Ink midtones read darker than on an LCD: lift dark photos, leave bright ones almost alone.
    target = 0.52 if tone != "contrast" else 0.48
    if 0.02 < median < 0.98:
        gamma = max(0.62, min(1.18, math.log(target) / math.log(median)))
        img = img.point([round(255 * (i / 255) ** gamma) for i in range(256)])
    if tone == "contrast":
        img = ImageEnhance.Contrast(img).enhance(1.38)
    elif tone == "auto":
        img = ImageEnhance.Contrast(img).enhance(1.10)
    amount = {"auto": 80, "crisp": 170, "contrast": 100}[tone]
    return img.filter(ImageFilter.UnsharpMask(radius=1.6, percent=amount, threshold=2))


def _palette16() -> Image.Image:
    pal = [v for i in range(16) for v in (i * 17,) * 3]
    img = Image.new("P", (1, 1))
    img.putpalette(pal + pal[-3:] * 240)
    return img


def dither16(img: Image.Image, dither: bool = True) -> Image.Image:
    mode = Image.Dither.FLOYDSTEINBERG if dither else Image.Dither.NONE
    return img.convert("RGB").quantize(palette=_palette16(), dither=mode).convert("L")


def _prepare(path: Path, w: int, h: int, tone: str, fit: str, dither: bool) -> Image.Image:
    with Image.open(path) as src:
        src.draft("L", (w * 2, h * 2))  # lets the JPEG decoder skip most of the work for huge photos
        img = ImageOps.exif_transpose(src).convert("RGBA")
    flat = Image.new("RGBA", img.size, (255, 255, 255, 255))
    flat.alpha_composite(img)
    gray = flat.convert("L")
    if fit == "fit" and abs(gray.width / gray.height - w / h) > 0.03:
        backdrop = ImageOps.fit(gray, (w // 8, h // 8), Image.Resampling.BILINEAR).filter(ImageFilter.GaussianBlur(6)).resize((w, h), Image.Resampling.BICUBIC)
        backdrop = backdrop.point([round(110 + i * 0.5) for i in range(256)])
        inner = _tone(ImageOps.contain(gray, (w, h), Image.Resampling.LANCZOS), tone)
        backdrop.paste(inner, ((w - inner.width) // 2, (h - inner.height) // 2))
        framed = backdrop
    else:
        framed = _tone(ImageOps.fit(gray, (w, h), Image.Resampling.LANCZOS, centering=_smart_center(gray, w, h)), tone)
    return dither16(framed, dither)


class PhotoCache:
    """Memory LRU in front of prepared PNGs on disk: a photo is only ever processed once per setting."""

    def __init__(self, slots: int = 16) -> None:
        self._mem: OrderedDict[str, Image.Image] = OrderedDict()
        self._slots = slots
        self._lock = threading.Lock()
        self._busy: dict[str, threading.Lock] = {}

    def get(self, path: Path, w: int, h: int, tone: str = "auto", fit: str = "fill", dither: bool = True) -> Image.Image | None:
        """Return a private copy of the prepared photo, or None if it cannot be decoded."""
        try:
            st = path.stat()
        except OSError:
            return None
        key = hashlib.sha256(f"{_PIPELINE}|{path}|{st.st_mtime_ns}|{st.st_size}|{w}x{h}|{tone}|{fit}|{dither}".encode()).hexdigest()[:24]
        with self._lock:
            if key in self._mem:
                self._mem.move_to_end(key)
                return self._mem[key].copy()
            gate = self._busy.setdefault(key, threading.Lock())
        with gate:  # two simultaneous requests for the same photo do the work once
            with self._lock:
                if key in self._mem:
                    return self._mem[key].copy()
            disk = CACHE_DIR / "prepared" / f"{key}.png"
            img = None
            try:
                with Image.open(disk) as cached:
                    img = cached.convert("L")
                disk.touch()
            except (OSError, SyntaxError, ValueError):
                try:
                    img = _prepare(path, w, h, tone, fit, dither)
                except Exception:
                    img = None
                if img is not None:
                    self._write(disk, img)
            with self._lock:
                self._busy.pop(key, None)
                if img is None:
                    return None
                self._mem[key] = img
                while len(self._mem) > self._slots:
                    self._mem.popitem(last=False)
            return img.copy()

    @staticmethod
    def _write(disk: Path, img: Image.Image) -> None:
        try:
            disk.parent.mkdir(parents=True, exist_ok=True)
            tmp = disk.with_suffix(f".{threading.get_ident()}.tmp")
            img.save(tmp, format="PNG", compress_level=3)
            tmp.replace(disk)
            old = sorted(disk.parent.glob("*.png"), key=lambda p: p.stat().st_mtime)[:-_KEEP_ON_DISK]
            for p in old:
                p.unlink(missing_ok=True)
        except OSError:
            pass


CACHE = PhotoCache()


def calmest_corner(img: Image.Image, cw: int, ch: int, margin: int) -> tuple[str, bool]:
    """Pick the corner with the least detail for the overlay, and whether that corner is dark."""
    w, h = img.size
    corners = {
        "tl": (margin, margin), "bl": (margin, h - margin - ch),
        "tr": (w - margin - cw, margin), "br": (w - margin - cw, h - margin - ch),
    }
    best = ("tl", False, 1e9)
    for name, (x, y) in corners.items():
        # Averaging 8x8 cells first cancels the dither noise so only real detail counts.
        patch = img.crop((x, y, x + cw, y + ch)).reduce(8)
        stat = ImageStat.Stat(patch)
        cost = stat.stddev[0] * (1.0 if name in ("tl", "bl") else 1.12)
        if cost < best[2]:
            best = (name, stat.mean[0] < 118, cost)
    return best[0], best[1]
