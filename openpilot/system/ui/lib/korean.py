import re
from importlib.resources import as_file
from importlib.resources.abc import Traversable
from itertools import groupby
from typing import NamedTuple
from unicodedata import normalize

import raylib_nb as rl


HANGUL = re.compile("[ㄱ-ㅣ가-힣]")
PAGE_SIZE = 128


class TextRun(NamedTuple):
  font: rl.Font
  text: str
  x: float
  y: float


class KoreanLayout(NamedTuple):
  size: rl.Vector2
  runs: list[TextRun]


class KoreanText:
  """Keep translated labels on the shared Unifont atlas. Load extra Hangul pages on demand."""

  def __init__(self, path: Traversable, unifont: rl.Font, chars: set[str]):
    self._path = path
    self._unifont = unifont
    self._chars = chars
    self._pages: dict[int, rl.Font] = {}
    self._layouts: dict[tuple[str, float, float], KoreanLayout] = {}

  def _font_for(self, char: str) -> rl.Font:
    if char in self._chars or not HANGUL.fullmatch(char):
      return self._unifont
    start = ord(char) // PAGE_SIZE * PAGE_SIZE
    if start not in self._pages:
      codes = [cp for cp in range(start, start + PAGE_SIZE) if HANGUL.fullmatch(chr(cp)) and chr(cp) not in self._chars]
      with as_file(self._path) as path:
        self._pages[start] = rl.load_font_ex(path.as_posix(), 16, codes, len(codes))
    return self._pages[start]

  def layout(self, text: str, size: float, spacing: float) -> KoreanLayout | None:
    if self._chars.issuperset(text):
      return None
    normalized = normalize("NFC", text)
    if not HANGUL.search(normalized):
      return None
    key = (normalized, size, spacing)
    if key in self._layouts:
      return self._layouts[key]

    # Measure each run once and reuse the exact offsets for drawing and wrapping.
    runs = []
    width = y = 0.0
    line_step = 0.0
    if "\n" in normalized:
      line_step = rl.measure_text_ex(self._unifont, "A\nA", size, 0).y - size  # noqa: TID251
    for line in normalized.split("\n"):
      x = 0.0
      for i, (face, chars) in enumerate(groupby(line, self._font_for)):
        if i:
          x += spacing
        part = "".join(chars)
        runs.append(TextRun(face, part, x, y))
        x += rl.measure_text_ex(face, part, size, spacing).x  # noqa: TID251
      width = max(width, x)
      y += line_step

    layout = KoreanLayout(rl.Vector2(width, y - line_step + size), runs)
    if len(self._layouts) >= 1024:
      self._layouts.clear()
    self._layouts[key] = layout
    return layout

  def close(self):
    self._layouts.clear()
    for font in self._pages.values():
      rl.unload_font(font)
    self._pages.clear()
