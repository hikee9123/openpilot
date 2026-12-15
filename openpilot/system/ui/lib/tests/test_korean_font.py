import unittest
from importlib.resources import as_file
from unittest.mock import patch

from openpilot.system.ui.lib import application as app, text_measure
from openpilot.system.ui.lib.multilang import TRANSLATIONS_DIR, load_translations, multilang


class TestKoreanFont(unittest.TestCase):
  def test_font_coverage(self):
    try:
      from fontTools.ttLib import TTFont
    except ImportError:
      self.skipTest("fontTools is available with the tools dependencies")

    def check_font(name, chars):
      with as_file(app.FONT_DIR.joinpath(name)) as path, TTFont(path) as font:
        missing = set(chars) - set(map(chr, font.getBestCmap()))
        self.assertFalse(missing, f"{name} lacks {sorted(missing)}")

    translations, plurals = load_translations(TRANSLATIONS_DIR.joinpath("app_ko.po"))
    strings = [*translations.values(), *(form for forms in plurals.values() for form in forms)]
    chars = set("".join(strings) + app.EXTRA_FONT_CHARS + "커스텀 조향각 타이어 공기압 … →")
    chars.difference_update(app.SUIT_INTER_CHARS, app.SUIT_UNIFONT_CHARS, "\n\r\t")
    check_font(app.FALLBACK_FONTS["ko"], chars)
    check_font(app.FontWeight.MEDIUM, app.SUIT_INTER_CHARS)
    check_font(app.FontWeight.UNIFONT, app.SUIT_UNIFONT_CHARS)

  def test_symbol_runs(self):
    suit, inter, unifont = object(), object(), object()
    fonts = {app.FontWeight.MEDIUM: inter, app.FontWeight.UNIFONT: unifont}

    def measure(font, text, size, spacing):
      width = len(text) * (10 if font is suit else 5) + (len(text) - 1) * spacing
      return app.rl.Vector2(width, size * (1 + text.count("\n")))

    with patch.object(multilang, "_language", "ko"), patch.object(app.gui_app, "font", fonts.__getitem__), \
         patch.object(text_measure.rl, "measure_text_ex", measure):
      self.assertIs(app.font_fallback(unifont), unifont)
      self.assertIsNone(text_measure.korean_symbol_layout(suit, "화면 밝기 보정", 40, 0))
      layout = text_measure.korean_symbol_layout(suit, "Wi‑Fi\nSET− 확인•⚙", 40, 1)
      assert layout is not None
      self.assertEqual([(font, part) for font, part, _, _ in layout.runs],
                       [(suit, "Wi"), (inter, "‑"), (suit, "Fi"), (suit, "SET"), (inter, "−"), (suit, " 확인"), (inter, "•"), (unifont, "⚙")])
      self.assertEqual([x for _, _, x, _ in layout.runs], [0, 22, 28, 0, 33, 39, 72, 78])
      self.assertEqual(layout.size.x, 83)
      self.assertAlmostEqual(layout.size.y, 2 * 40 * app.FONT_SCALE, places=4)

    with patch.object(multilang, "_language", "en"):
      self.assertIsNone(text_measure.korean_symbol_layout(inter, "Wi‑Fi", 40, 0))
