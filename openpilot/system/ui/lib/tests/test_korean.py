import unittest
from importlib.resources import files
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from openpilot.system.ui.lib import korean


class TestKoreanText(unittest.TestCase):
  def setUp(self):
    self.rl = self.enterContext(patch.object(korean, "rl"))
    self.rl.Vector2.side_effect = lambda x, y: SimpleNamespace(x=x, y=y)
    self.rl.load_font_ex.side_effect = self.load_page
    self.rl.measure_text_ex.side_effect = self.measure
    chars = set(map(chr, range(32, 127))) | set("한글 속도\n")
    self.shared = SimpleNamespace(codes=set(map(ord, chars)))
    self.text = korean.KoreanText(files("openpilot.selfdrive").joinpath("assets", "fonts", "unifont.otf"), self.shared, chars)
    self.addCleanup(self.text.close)

  def load_page(self, path, size, codes, count):
    assert Path(path).name == "unifont.otf"
    assert size == 16
    assert 0 < count == len(codes) <= korean.PAGE_SIZE
    return SimpleNamespace(codes=set(codes))

  def measure(self, font, text, size, spacing):
    assert all(ord(c) in font.codes for c in text)
    lines = text.split("\n")
    width = max(sum(6 if c.isascii() else 10 for c in line) + (len(line) - 1) * spacing for line in lines)
    return self.rl.Vector2(width, len(lines) * size + (len(lines) - 1) * 2)

  def test_translated_labels_use_shared_atlas(self):
    assert self.text.layout("100 km/h", 24, 0) is None
    assert self.text.layout("속도 80", 24, 2) is None
    self.rl.load_font_ex.assert_not_called()

  def test_mixed_text_spacing(self):
    layout = self.text.layout("감속 80", 24, 2)
    assert layout is not None
    assert [r.text for r in layout.runs] == ["감", "속 80"]
    assert layout.runs[1].font is self.shared
    assert layout.runs[1].x == 12
    assert layout.size.x == 46
    assert self.text.layout("감속 80", 24, 2) is layout
    assert self.text.layout("감속 80", 24, 0) is not layout

  def test_dynamic_pages_share_glyphs_and_leave_shared_font_loaded(self):
    layout = self.text.layout("감속 갂", 24, 0)
    assert layout is not None
    assert layout.runs[0].font is layout.runs[-1].font
    self.text.layout("갂 감속", 32, 1)
    self.rl.load_font_ex.assert_called_once()
    self.text.close()
    self.rl.unload_font.assert_called_once_with(layout.runs[0].font)

  def test_newlines_and_decomposed_hangul(self):
    layout = self.text.layout("A\n\n\u1112\u1161\u11ab글", 24, 0)
    assert layout is not None
    assert layout.runs[-1].text == "한글"
    assert layout.runs[-1].x == 0
    assert layout.runs[-1].y == 52
    assert (layout.size.x, layout.size.y) == (20, 76)
