import re
from typing import NamedTuple
import raylib_nb as rl
from openpilot.system.ui.lib.application import FONT_SCALE, SUIT_INTER_CHARS, SUIT_UNIFONT_CHARS, FontWeight, font_fallback, gui_app
from openpilot.system.ui.lib.multilang import multilang

_cache: dict[int, rl.Vector2] = {}

_SYMBOL_RUN = re.compile(f"([{re.escape(SUIT_INTER_CHARS)}]+|[{re.escape(SUIT_UNIFONT_CHARS)}]+)")


class SymbolLayout(NamedTuple):
  size: rl.Vector2
  runs: list[tuple[rl.Font, str, float, float]]


def korean_symbol_layout(font: rl.Font, text: str, font_size: float, spacing: float) -> SymbolLayout | None:
  """Use identical font runs for measuring and drawing mixed Korean text."""
  if multilang.language != "ko" or text.isascii() or not _SYMBOL_RUN.search(text) or font is gui_app.font(FontWeight.UNIFONT):
    return None

  size = font_size * FONT_SCALE
  runs = []
  width = y = 0.0
  line_step = rl.measure_text_ex(font, "\n", size, spacing).y - size if "\n" in text else 0.0  # noqa: TID251
  for index, line in enumerate(text.split("\n")):
    x, y = 0.0, index * line_step
    for part in _SYMBOL_RUN.split(line):
      if not part:
        continue
      run_font = font
      if part[0] in SUIT_INTER_CHARS:
        run_font = gui_app.font(FontWeight.MEDIUM)
      elif part[0] in SUIT_UNIFONT_CHARS:
        run_font = gui_app.font(FontWeight.UNIFONT)
      if x:
        x += spacing
      runs.append((run_font, part, x, y))
      x += rl.measure_text_ex(run_font, part, size, spacing).x  # noqa: TID251
    width = max(width, x)
  return SymbolLayout(rl.Vector2(width, y + size), runs)


def measure_text_cached(font: rl.Font, text: str, font_size: int, spacing: float = 0) -> rl.Vector2:
  """Caches text measurements to avoid redundant calculations."""
  font = font_fallback(font)
  spacing = round(spacing, 4)
  key = hash((font.texture.id, text, font_size, spacing))
  if key in _cache:
    return _cache[key]

  layout = korean_symbol_layout(font, text, font_size, spacing)
  result = layout.size if layout is not None else rl.measure_text_ex(font, text, font_size * FONT_SCALE, spacing)  # noqa: TID251

  _cache[key] = result
  return result
