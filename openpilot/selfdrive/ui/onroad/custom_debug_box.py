import raylib_nb as rl

from openpilot.selfdrive.ui.custom_params import debug_lines
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import FontWeight, gui_app
from openpilot.system.ui.lib.text_measure import measure_text_cached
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
      # Use fixed samples so the preview cannot expose a previous drive.
      lines = list(enumerate(("MAX:100 SCC:95 CAR:92", "MPC:80 TGT:80 GAP:2/2", "AI:-0.85 aT:-0.65",
                              "BTN:SET- ERR:-15.0", "TX:12 RX:10 WAIT:140ms", "OP:1 SCC:1 CA:1 OK"), 1))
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
      x, y = rect.x + 8, rect.y + 90
      width = min(206, rect.width * 0.52 - 36)
      pad, index_width = 5, 16
      row, font = 17, 13
    else:
      x, y = rect.x + 30, rect.y + 330
      width = min(650, rect.width * 0.44)
      pad, row, index_width, font = 16, 45, 48, 32

    height = len(lines) * row + 2 * pad
    rl.draw_rectangle_rounded(rl.Rectangle(x, y, width, height), 0.14, 10, rl.Color(5, 15, 23, 200))
    accent = rl.Color(103, 222, 220, 255)
    available = width - 2 * pad - index_width
    face = gui_app.font(FontWeight.MEDIUM)
    for i, (slot, text) in enumerate(lines):
      top = y + pad + i * row
      gui_label(rl.Rectangle(x + pad, top, index_width, row), f"{slot:02}", 11 if compact else 24,
                color=accent, font_weight=FontWeight.BOLD)
      measured = measure_text_cached(face, text, font).x
      size = max(9 if compact else 20, int(font * available / max(available, measured)))
      gui_label(rl.Rectangle(x + pad + index_width, top, available, row), text, size,
                color=rl.WHITE, font_weight=FontWeight.MEDIUM)
