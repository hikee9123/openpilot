import raylib_nb as rl

from openpilot.selfdrive.ui.custom_params import VehicleInfo, button_target_speed, vehicle_info
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import FontWeight, TextAlignment
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.label import gui_label

PANEL = rl.Color(8, 12, 15, 188)
DIVIDER = rl.Color(255, 255, 255, 65)
SECONDARY = rl.Color(230, 234, 236, 255)
GAP_COLOR = rl.Color(164, 242, 177, 255)


class CustomVehicleInfo(Widget):
  def __init__(self, *, preview: bool = False):
    super().__init__()
    self._preview = preview

  def _render(self, rect: rl.Rectangle):
    sm = ui_state.sm
    settings = ui_state.custom_settings
    info = VehicleInfo()
    details = []
    if self._preview:
      info = vehicle_info(None, settings)
    elif ui_state.received_since_started("carState") and sm.all_checks(["carState"]):
      car_state = sm["carState"]
      info = vehicle_info(car_state, settings)
      # Keep the original MAX display intact. Only report a fresh button target.
      target = button_target_speed(car_state, sm.all_checks(["selfdriveState"]), ui_state.engaged)
      if settings["ParamCruiseMode"] and target is not None:
        speed = f"{target:.0f} km/h" if ui_state.is_metric else f"{target / 1.609344:.0f} mph"
        details.append((tr("Target"), speed))
    if info.brake is not None:
      details.append((tr("Brake"), info.brake))
    if settings["ShowSystemInfo"] and (self._preview or ui_state.received_since_started("deviceState")) and sm.all_checks(["deviceState"]):
      device = sm["deviceState"]
      cpu = list(device.cpuUsagePercent)
      cpu_text = f"{sum(cpu) / len(cpu):.0f}%" if cpu else "--"
      details.append(("", f"CPU {cpu_text}  MEM {device.memoryUsagePercent}%"))
    elif self._preview and settings["ShowSystemInfo"]:
      details.append(("", "CPU --  MEM --"))

    compact = rect.height < 480
    if compact and self._preview:
      # Between the preview HUD and the tap-to-close hint.
      width, margin, top = 149, 8, 90
      row, tires, detail, pad = 20, 42, 15, 4
    elif compact:
      # Leave the right edge free for the moving confidence dot.
      # Keep the card anchored even when the target expires or device data drops out.
      wide = settings["ParamCruiseMode"] or settings["ShowVehicleDiagnostics"] or settings["ShowSystemInfo"]
      width, margin, top = 164 if wide else 132, 48, 12
      row, tires, detail, pad = 27, 60, 20, 6
    else:
      width, margin, top = 430, 30, 235
      row, tires, detail, pad = 92, 184, 46, 16
    height = row * ((info.lead is not None) + (info.gap is not None)) + len(details) * detail
    if info.tires is not None:
      height += tires
    if not height:
      return

    x, y = rect.x + rect.width - margin - width, rect.y + top
    panel = rl.Rectangle(x, y, width, height + 2 * pad)
    rl.draw_rectangle_rounded(panel, min(1, 2.5 * pad / min(width, panel.height)), 10, PANEL)
    x, y, width = x + pad, y + pad, width - 2 * pad

    def section(h):
      nonlocal y
      if y > panel.y + pad:
        rl.draw_rectangle_rec(rl.Rectangle(x, y, width, 1 if compact else 2), DIVIDER)
      area = rl.Rectangle(x, y, width, h)
      y += h
      return area

    if info.lead is not None:
      area = section(row)
      unit = row * 0.55 if info.lead != "--" else 0
      gui_label(rl.Rectangle(x, area.y, width * 0.4, row), tr("Lead"), round(row * 0.5), color=SECONDARY)
      gui_label(rl.Rectangle(x + width * 0.4, area.y, width * 0.6 - unit, row), info.lead, round(row * 0.73),
                font_weight=FontWeight.BOLD, alignment=TextAlignment.RIGHT)
      if unit:
        gui_label(rl.Rectangle(x + width - unit, area.y, unit, row), "m", round(row * 0.43), alignment=TextAlignment.RIGHT)
    if info.gap is not None:
      area = section(row)
      valid = info.gap != "--"
      gui_label(rl.Rectangle(x, area.y, width * 0.35, row), tr("Gap"), round(row * 0.5), color=SECONDARY)
      gui_label(rl.Rectangle(x + width * 0.35, area.y, width * 0.65, row), tr("Level {}").format(info.gap) if valid else "--",
                round(row * 0.57), color=GAP_COLOR if valid else SECONDARY, font_weight=FontWeight.BOLD, alignment=TextAlignment.RIGHT)
    if info.tires is not None:
      self._draw_tires(section(tires), info.tires)
    for label, value in details:
      area = section(detail)
      if label:
        size = round(detail * 0.65)
        gui_label(rl.Rectangle(x, area.y, width * 0.43, detail), label, size, color=SECONDARY)
        gui_label(rl.Rectangle(x + width * 0.43, area.y, width * 0.57, detail), value, size, alignment=TextAlignment.RIGHT)
      else:
        gui_label(area, value, max(10, round(detail * 0.57)), color=SECONDARY, alignment=TextAlignment.CENTER)

  @staticmethod
  def _draw_tires(area: rl.Rectangle, values: tuple[str, str, str, str]):
    x, y, w, h = area.x, area.y, area.width, area.height
    gui_label(rl.Rectangle(x, y, w, h * 0.32), "TPMS RAW", round(h * 0.2), color=SECONDARY, alignment=TextAlignment.CENTER)
    # Front axle above rear axle. The windshield is wider than the rear window.
    cx, cy = x + w / 2, y + h * 0.66
    stroke = max(1, h * 0.016)
    body = rl.Rectangle(cx - h * 0.15, cy - h * 0.29, h * 0.3, h * 0.58)
    rl.draw_rectangle_rounded_lines_ex(body, 0.55, 8, stroke, SECONDARY)
    for offset, half_width in ((-0.12, 0.115), (0.15, 0.09)):
      window = rl.Rectangle(cx - h * half_width, cy + h * offset, h * half_width * 2, h * 0.065)
      rl.draw_rectangle_rounded(window, 0.5, 4, SECONDARY)
    for i, value in enumerate(values):
      left = x + (w * 0.62 if i % 2 else 0)
      top = y + h * (0.32 if i < 2 else 0.66)
      gui_label(rl.Rectangle(left, top, w * 0.38, h * 0.34), value, round(h * 0.26),
                font_weight=FontWeight.MEDIUM, alignment=TextAlignment.CENTER)
