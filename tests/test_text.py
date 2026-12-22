"""Text: quotes, and scripts whose letters join."""

import unittest

from PIL import Image

import common  # noqa: F401  (throwaway folders)
import eink
from eink import Canvas, clean_text, text_width, truncate, wrap

HINDI = "केंद्रीय विद्यार्थियों की किताबें"


class Text(unittest.TestCase):
    def test_quotes(self):
        self.assertEqual(clean_text("'King' isn't the dogs' ('x')"), "‘King’ isn’t the dogs’ (‘x’)")

    def test_joiners_survive_only_where_they_mean_something(self):
        self.assertEqual(clean_text("क्\u200dष a\u200db"), "क्\u200dष ab")


@unittest.skipIf(eink.hb is None, "no text shaping on this computer")
class Joined(unittest.TestCase):
    def setUp(self):
        if eink._face_for("regular", "क") is None:
            self.skipTest("no Devanagari font on this computer")

    def test_letters_join(self):
        for style in ("regular", "bold", "serif", "serif_bold"):
            (font, chunk), = eink._runs(style, 40, HINDI)
            self.assertIsInstance(font, eink.Shaped)
            self.assertEqual(chunk, HINDI)
            self.assertLess(text_width("क्ष", style, 40), text_width("क", style, 40) + text_width("ष", style, 40))
            self.assertNotIn(0, [g.codepoint for g in font._shape(HINDI).glyph_infos], "a glyph is missing")

    def test_drawn_where_it_was_measured(self):
        img = Image.new("L", (900, 120), 255)
        width = Canvas(img).text(20, 80, HINDI, "regular", 40)
        x1, y1, x2, y2 = Image.eval(img, lambda v: 255 - v).getbbox()
        self.assertTrue(12 <= x1 <= 28 and abs(x2 - 20 - width) < 12 and 30 < y1 < 60 and 78 < y2 < 105, (x1, y1, x2, y2, width))

    def test_never_cut_inside_a_letter(self):
        for room in range(40, text_width(HINDI, "regular", 40), 7):
            kept = truncate(HINDI, "regular", 40, room)[:-1]
            rest = HINDI[len(kept):].lstrip()
            for part in (rest, *wrap("विद्यार्थियोंकीकिताबें", "regular", 40, max(room, 90))):
                self.assertFalse(part and (eink.unicodedata.category(part[0])[0] == "M" or part[-1:] == "्"), (room, part))


if __name__ == "__main__":
    unittest.main()
