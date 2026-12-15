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
    self.rl.load_font_ex.side_effect = lambda path, size, codes, count: SimpleNamespace(
      name=Path(path).name, texture=SimpleNamespace(id=self.rl.load_font_ex.call_count), codes=set(codes), advance=10)
    self.rl.measure_text_ex.side_effect = self.measure
    self.bold = SimpleNamespace(texture=SimpleNamespace(id=500), advance=6)
    self.text = korean.KoreanText(files("openpilot.selfdrive").joinpath("assets", "fonts"), "한글 속도")
    self.addCleanup(self.text.close)

  def measure(self, font, text, size, spacing):
    if hasattr(font, "codes"):
      assert all(ord(c) in font.codes for c in text)
    lines = text.split("\n")
    width = max(len(line) * font.advance + (len(line) - 1) * spacing for line in lines)
    return self.rl.Vector2(width, len(lines) * size + (len(lines) - 1) * 2)

  def test_mixed_text_spacing_and_weight(self):
    assert self.text.layout(self.bold, "100 km/h", 24, 0) is None
    layout = self.text.layout(self.bold, "속도 80", 24, 2)
    assert layout is not None
    assert [r.text for r in layout.runs] == ["속도", " 80"]
    assert layout.runs[0].font.name == "SUIT-Medium.otf"
    assert layout.runs[1].font is self.bold
    assert layout.runs[1].x == 24
    assert layout.size.x == 46
    assert self.text.layout(self.bold, "속도 80", 24, 2) is layout
    assert self.text.layout(self.bold, "속도 80", 24, 0) is not layout

  def test_dynamic_pages_and_empty_outlines(self):
    layout = self.text.layout(self.bold, "감속 갂", 24, 0)
    assert layout is not None
    assert layout.runs[0].font.name == "SUIT-Medium.otf"
    assert layout.runs[-1].font.name == "unifont.otf"
    count = self.rl.load_font_ex.call_count
    self.text.layout(self.bold, "갂 감속", 32, 1)
    assert self.rl.load_font_ex.call_count == count
    self.text.close()
    assert self.rl.unload_font.call_count == count

  def test_newlines_and_decomposed_hangul(self):
    layout = self.text.layout(self.bold, "A\n\n\u1112\u1161\u11ab글", 24, 0)
    assert layout is not None
    assert layout.runs[-1].text == "한글"
    assert layout.runs[-1].x == 0
    assert layout.runs[-1].y == 52
    assert (layout.size.x, layout.size.y) == (20, 76)
