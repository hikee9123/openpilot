import raylib_nb as rl

from openpilot.selfdrive.ui.custom_settings import vehicle_info_lines
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import FontWeight
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.label import gui_label


class CustomVehicleInfo(Widget):
  def _render(self, rect):
    lines = []
    if ui_state.received_since_started("carState") and ui_state.sm.all_checks(["carState"]):
      state = ui_state.sm["carState"]
      if rect.height <= 340:
        # The full diagnostics panel starts below the compact camera viewport.
        data = state.carSCustom
        if ui_state.custom_settings["ShowDebugMessage"] and data.buttonTargetValid and data.speedComparison.valid:
          x, y = rect.x + rect.width - 124, rect.y + rect.height - 78
          rl.draw_rectangle_rounded(rl.Rectangle(x, y, 116, 56), 0.15, 10, rl.Color(0, 0, 0, 170))
          for i, (label, value) in enumerate((("BTN", data.buttonTargetKph), ("SIM", data.speedComparison.shadowKph))):
            gui_label(rl.Rectangle(x + 8, y + 4 + i * 24, 100, 24), f"{label} {value:.1f}", 17,
                      color=rl.WHITE, font_weight=FontWeight.MEDIUM)
        return
      lines = vehicle_info_lines(state, ui_state.custom_settings, tr)
    if ui_state.custom_settings["ShowSystemInfo"] and ui_state.received_since_started("deviceState") and ui_state.sm.all_checks(["deviceState"]):
      device = ui_state.sm["deviceState"]
      cpu = list(device.cpuUsagePercent)
      cpu_text = f"{sum(cpu) / len(cpu):.0f}%" if cpu else "--"
      lines.append(f"CPU {cpu_text}  MEM {device.memoryUsagePercent}%")
    if not lines:
      return
    width = min(520, rect.width * 0.45)
    height = len(lines) * 45 + 30
    x, y = rect.x + rect.width - width - 30, rect.y + 340
    rl.draw_rectangle_rounded(rl.Rectangle(x, y, width, height), 0.15, 10, rl.Color(0, 0, 0, 170))
    for i, line in enumerate(lines):
      gui_label(rl.Rectangle(x + 16, y + 12 + i * 45, width - 32, 40), line, 32, color=rl.WHITE, font_weight=FontWeight.MEDIUM)
