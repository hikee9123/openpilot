import unittest
from pathlib import Path

from fontTools.ttLib import TTFont

from openpilot.selfdrive.ui.translations.potools import parse_po


class TestKoreanFont(unittest.TestCase):
  def test_translated_glyphs(self):
    ui = Path(__file__).resolve().parents[1]
    _, entries = parse_po(ui / "translations/app_ko.po")
    # 단수와 복수 번역 모두 검사하고, 줄바꿈 등 공백은 제외한다.
    required = {char for entry in entries for text in (entry.msgstr, *entry.msgstr_plural.values())
                for char in text if not char.isspace()}
    self.assertTrue(any("가" <= c <= "힣" for c in required), "한국어 번역을 읽을 수 없습니다.")

    with TTFont(ui.parent / "assets/fonts/NotoSansKR-Regular.otf") as font:
      cmap = font.getBestCmap()
      missing = sorted(char for char in required if cmap.get(ord(char), ".notdef") == ".notdef")
    self.assertFalse(missing, "한국어 폰트에 없는 문자 " + " ".join(f"{c}(U+{ord(c):04X})" for c in missing))
    # 번역에 새 글자가 추가되어도 폰트를 다시 만들 필요가 없도록 한글 완성형 전체를 확인한다.
    hangul = range(ord("가"), ord("힣") + 1)
    self.assertEqual(sum(cmap.get(code, ".notdef") != ".notdef" for code in hangul), len(hangul))
