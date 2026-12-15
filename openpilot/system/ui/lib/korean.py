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
  """Use SUIT for Hangul and keep the caller's font for numbers, Latin text and punctuation."""

  def __init__(self, font_dir: Traversable, translations: str):
    self._dir = font_dir
    # sun-typeface/SUIT@55118d98 (2.040) maps every syllable, but many have no outline. The list contains
    # only glyphs with non-empty bounds (fontTools BoundsPen), not the entire cmap.
    coverage = font_dir.joinpath("SUIT-Medium.hangul").read_text(encoding="utf-8")
    self._suit = set(HANGUL.findall(coverage))
    self._fonts: list[rl.Font] = []
    self._glyphs: dict[str, rl.Font] = {}
    self._layouts: dict[tuple[int, str, float, float], KoreanLayout] = {}
    initial = set(HANGUL.findall(normalize("NFC", translations))) | set("한국어")
    self._load(initial & self._suit, True)
    self._load(initial - self._suit, False)

  def _load(self, chars: set[str], suit: bool):
    if not chars:
      return
    codepoints = sorted(map(ord, chars))
    with as_file(self._dir.joinpath("SUIT-Medium.otf" if suit else "unifont.otf")) as path:
      font = rl.load_font_ex(path.as_posix(), 48 if suit else 16, codepoints, len(codepoints))
    if suit:
      rl.set_texture_filter(font.texture, rl.TextureFilter.TEXTURE_FILTER_BILINEAR)
    self._fonts.append(font)
    self._glyphs.update(dict.fromkeys(chars, font))

  def _font_for(self, char: str) -> rl.Font | None:
    if not HANGUL.fullmatch(char):
      return None
    if char not in self._glyphs:
      # Keep existing atlases alive for queued draw calls. Bound extra loads by Unicode page.
      start = ord(char) // PAGE_SIZE * PAGE_SIZE
      chars = {chr(cp) for cp in range(start, start + PAGE_SIZE) if HANGUL.fullmatch(chr(cp))}
      suit = char in self._suit
      self._load((chars & self._suit if suit else chars - self._suit).difference(self._glyphs), suit)
    return self._glyphs[char]

  def layout(self, font: rl.Font, text: str, size: float, spacing: float) -> KoreanLayout | None:
    text = normalize("NFC", text)
    if not HANGUL.search(text):
      return None
    key = (font.texture.id, text, size, spacing)
    if key in self._layouts:
      return self._layouts[key]

    # Measure each run once and reuse the exact offsets for drawing and wrapping.
    runs = []
    width = y = 0.0
    line_step = 0.0
    if "\n" in text:
      line_step = rl.measure_text_ex(font, "A\nA", size, 0).y - size  # noqa: TID251
    for line in text.split("\n"):
      x = 0.0
      for i, (hangul_font, chars) in enumerate(groupby(line, self._font_for)):
        if i:
          x += spacing
        part = "".join(chars)
        face = font if hangul_font is None else hangul_font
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
    self._glyphs.clear()
    for font in self._fonts:
      rl.unload_font(font)
    self._fonts.clear()
