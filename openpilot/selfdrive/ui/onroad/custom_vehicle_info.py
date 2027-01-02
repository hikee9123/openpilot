import raylib_nb as rl

from openpilot.selfdrive.ui import UI_BORDER_SIZE
from openpilot.selfdrive.ui.custom_settings import debug_info_rows, scc_warning, vehicle_info_lines
from openpilot.selfdrive.ui.onroad.alert_renderer import get_alert
from openpilot.selfdrive.ui.onroad.driver_state import BTN_SIZE
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import FontWeight, TextAlignment, gui_app
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.label import gui_label


class CustomVehicleInfo(Widget):
  def _draw_scc_warning(self, rect: rl.Rectangle, text: str) -> None:
    compact = rect.height <= 340
    height = 38 if compact else 78
    width = min(rect.width - (34 if compact else 2 * (BTN_SIZE + 18)), 1080)
    if width <= 0:
      return
    size = 21 if compact else 40
    text_width = measure_text_cached(gui_app.font(FontWeight.SEMI_BOLD), text, size).x
    if text_width > width - 24:
      size = max(12, int(size * (width - 24) / text_width))
    y = rect.y + rect.height - height - (72 if compact else UI_BORDER_SIZE + 18)
    box = rl.Rectangle(rect.x + (rect.width - width) / 2, y, width, height)
    rl.draw_rectangle_rounded(box, 0.3, 10, rl.Color(25, 17, 0, 235))
    gui_label(box, text, size, color=rl.Color(255, 195, 55, 255), font_weight=FontWeight.SEMI_BOLD, alignment=TextAlignment.CENTER)

  def _draw_debug_bar(self, rect: rl.Rectangle, state) -> None:
    metrics, messages = debug_info_rows(state, ui_state.custom_settings)
    if not (metrics or messages) or get_alert(ui_state.sm) is not None:
      return

    # Reserve the driver monitoring button on the driver's side of the camera view.
    inset = BTN_SIZE + 18
    width = rect.width - 2 * UI_BORDER_SIZE - inset
    column = width / 3
    text_width = column - 24
    if text_width <= 0:
      return
    row_count = 2 if metrics and messages else 1
    height = 120 if row_count == 2 else 68
    row_height = (height - 24) / row_count
    x = rect.x + UI_BORDER_SIZE + (0 if ui_state.sm["driverMonitoringState"].isRHD else inset)
    y = rect.y + rect.height - UI_BORDER_SIZE - height
    rl.draw_rectangle_rounded(rl.Rectangle(x, y, width, height), 0.32, 10, rl.Color(0, 0, 0, 189))

    # Keep all three values and their units visible when the sidebar narrows the view.
    metric_size = 36
    if metrics:
      font = gui_app.font(FontWeight.SEMI_BOLD)
      widest = max(measure_text_cached(font, text, metric_size).x for text in metrics)
      if widest > text_width:
        metric_size = max(24, int(metric_size * text_width / widest))

    for i in range(3):
      left = x + i * column
      if i:
        rl.draw_rectangle_rec(rl.Rectangle(left - 1, y + 18, 2, height - 36), rl.Color(255, 255, 255, 70))
      if metrics:
        gui_label(rl.Rectangle(left + 12, y + 12, text_width, row_height), metrics[i], metric_size,
                  color=rl.WHITE, font_weight=FontWeight.SEMI_BOLD, alignment=TextAlignment.CENTER)
      if messages and messages[i]:
        gui_label(rl.Rectangle(left + 12, y + height - 12 - row_height, text_width, row_height), messages[i], 32,
                  color=rl.Color(201, 214, 220, 255), font_weight=FontWeight.MEDIUM, alignment=TextAlignment.CENTER)

  def _render(self, rect):
    lines = []
    if ui_state.received_since_started("carState") and ui_state.sm.all_checks(["carState"]):
      state = ui_state.sm["carState"]
      warning = scc_warning(state.carSCustom, tr, standstill=state.standstill or state.cruiseState.standstill)
      if warning and get_alert(ui_state.sm) is None:
        self._draw_scc_warning(rect, warning)
        return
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
      self._draw_debug_bar(rect, state)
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
