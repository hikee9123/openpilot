import raylib_nb as rl

from openpilot.selfdrive.ui.custom_params import debug_lines
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import FontWeight
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.label import gui_label


class CustomDebugBox(Widget):
  def __init__(self, *, preview: bool = False):
    super().__init__()
    self._preview = preview

  def _render(self, rect: rl.Rectangle):
    if not ui_state.custom_settings["ShowDebugMessage"]:
      return

    if self._preview:
      lines = [(i, f"TEST {i}") for i in range(1, 7)]
    else:
      sm = ui_state.sm
      if not ui_state.received_since_started("carState") or not sm.all_checks(["carState"]):
        return
      lines = debug_lines(sm["carState"])
    if not lines:
      return

    # Leave the right column to vehicle info and the lower edge to the torque bar.
    compact = rect.height < 480
    if compact:
      x, y = rect.x + 8, rect.y + 12
      width = min(206, rect.width * 0.52 - 50)
      pad, row, index_width, font = 6, 19, 17, 14
    else:
      x, y = rect.x + 30, rect.y + 330
      width = min(650, rect.width * 0.44)
      pad, row, index_width, font = 16, 45, 48, 32

    height = len(lines) * row + 2 * pad
    if self._preview:
      width = min(width, 147 if compact else 440)
      y = rect.y + rect.height - height - (8 if compact else 42)
    rl.draw_rectangle_rounded(rl.Rectangle(x, y, width, height), 0.14, 10, rl.Color(5, 15, 23, 200))
    accent = rl.Color(103, 222, 220, 255)
    for i, (slot, text) in enumerate(lines):
      top = y + pad + i * row
      gui_label(rl.Rectangle(x + pad, top, index_width, row), f"{slot:02}", 11 if compact else 24,
                color=accent, font_weight=FontWeight.BOLD)
      gui_label(rl.Rectangle(x + pad + index_width, top, width - 2 * pad - index_width, row), text, font,
                color=rl.WHITE, font_weight=FontWeight.MEDIUM)
