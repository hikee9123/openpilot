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
  """Use SUIT Medium for the Korean UI, with extra Hangul pages loaded on demand."""

  INTER_CHARS = "‑–−•£§çêñü↳⇧⌫␣→"

  def __init__(self, font_dir: Traversable, suit: rl.Font, inter: rl.Font, chars: set[str]):
    self._dir = font_dir
    self._suit = suit
    self._inter = inter
    # SUIT 2.040 maps every syllable, including empty glyphs. Only use those with non-empty outlines.
    coverage = font_dir.joinpath("SUIT-Medium.hangul").read_text(encoding="utf-8")
    self._coverage = set(HANGUL.findall(coverage))
    self._chars = {c for c in chars if c not in self.INTER_CHARS and (not HANGUL.fullmatch(c) or c in self._coverage)}
    self._pages: dict[tuple[int, str], rl.Font] = {}
    self._layouts: dict[tuple[str, float, float], KoreanLayout] = {}

  def _font_for(self, char: str) -> rl.Font:
    if char in self.INTER_CHARS:
      return self._inter
    if char in self._chars or not HANGUL.fullmatch(char):
      return self._suit
    start = ord(char) // PAGE_SIZE * PAGE_SIZE
    suit = char in self._coverage
    filename = "SUIT-Medium.otf" if suit else "Pretendard-Medium.otf"
    key = (start, filename)
    if key not in self._pages:
      chars = {chr(cp) for cp in range(start, start + PAGE_SIZE) if HANGUL.fullmatch(chr(cp))}
      codes = sorted(map(ord, (chars & self._coverage if suit else chars - self._coverage) - self._chars))
      with as_file(self._dir.joinpath(filename)) as path:
        font = rl.load_font_ex(path.as_posix(), 48, codes, len(codes))
      rl.set_texture_filter(font.texture, rl.TextureFilter.TEXTURE_FILTER_BILINEAR)
      self._pages[key] = font
    return self._pages[key]

  def layout(self, text: str, size: float, spacing: float) -> KoreanLayout | None:
    if self._chars.issuperset(text):
      return None
    normalized = normalize("NFC", text).replace("✕", "×")
    key = (normalized, size, spacing)
    if key in self._layouts:
      return self._layouts[key]

    # Measure each run once and reuse the exact offsets for drawing and wrapping.
    runs = []
    width = y = 0.0
    line_step = 0.0
    if "\n" in normalized:
      line_step = rl.measure_text_ex(self._suit, "A\nA", size, 0).y - size  # noqa: TID251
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
