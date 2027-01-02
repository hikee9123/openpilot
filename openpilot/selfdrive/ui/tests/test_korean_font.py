import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fontTools.ttLib import TTFont

from openpilot.common.korean_alerts import ALERT_CHARS, REASONS, AlertText
from openpilot.selfdrive.ui.translations.potools import parse_po


class TestKoreanFont(unittest.TestCase):
  def test_translated_glyphs(self):
    ui = Path(__file__).resolve().parents[1]
    _, entries = parse_po(ui / "translations/app_ko.po")
    # 단수와 복수 번역 모두 검사하고, 줄바꿈 등 공백은 제외한다.
    required = {char for entry in entries for text in (entry.msgstr, *entry.msgstr_plural.values())
                for char in text if not char.isspace()}
    self.assertTrue(any("가" <= c <= "힣" for c in required), "한국어 번역을 읽을 수 없습니다.")

    ascii_chars = set(map(chr, range(32, 127)))
    for template in (*REASONS.values(), *AlertText):
      text = template.format(speed="30 km/h", minutes=12, value=-1.2, error=3.4)
      self.assertFalse(set(text) - ALERT_CHARS - ascii_chars, text)
      required.update(text)

    with TTFont(ui.parent / "assets/fonts/unifont.otf") as font:
      cmap = font.getBestCmap()
      missing = sorted(char for char in required if cmap.get(ord(char), ".notdef") == ".notdef")
    self.assertFalse(missing, "한국어 폰트에 없는 문자 " + " ".join(f"{c}(U+{ord(c):04X})" for c in missing))
    # 번역에 새 글자가 추가되어도 폰트를 다시 만들 필요가 없도록 한글 완성형 전체를 확인한다.
    hangul = range(ord("가"), ord("힣") + 1)
    self.assertEqual(sum(cmap.get(code, ".notdef") != ".notdef" for code in hangul), len(hangul))

  def test_korean_alerts_in_english_ui(self):
    from openpilot.system.ui.lib import application as app

    def load_font(path, size, codes, count):
      return SimpleNamespace(name=Path(path).name, chars=set(map(chr, codes[:count])), texture=object())

    with (patch.object(app, "rl") as rl, patch.object(app.multilang, "_language", "en"),
          patch.dict(app.gui_app._fonts), patch.object(app.gui_app, "_font_chars")):
      rl.load_font_ex.side_effect = load_font
      app.gui_app._load_fonts()
      normal = app.gui_app.font()
      korean = app.font_fallback(normal, AlertText.PARK)
      self.assertEqual(korean.name, "unifont.otf")
      self.assertTrue(ALERT_CHARS <= korean.chars)
      self.assertLess(len(korean.chars), 11172)
      self.assertIs(app.font_fallback(normal, "Gear not D"), normal)
