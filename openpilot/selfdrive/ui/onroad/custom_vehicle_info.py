import raylib_nb as rl

from openpilot.selfdrive.ui.custom_params import button_target_speed, vehicle_info_lines
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import FontWeight
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.label import gui_label


class CustomVehicleInfo(Widget):
  def __init__(self, *, preview: bool = False):
    super().__init__()
    self._preview = preview

  def _render(self, rect):
    sm = ui_state.sm
    settings = ui_state.custom_settings
    lines = []
    if self._preview:
      # A previous drive's telemetry must never be presented as current.
      if settings["tpms"]:
        lines.extend(["FL  --     FR  --", "RL  --     RR  --"])
      if settings["ShowLeadDistance"]:
        lines.append(f"{tr('Lead distance')}  --")
      if settings["ShowCruiseGap"]:
        lines.append(f"{tr('Cruise gap')}  --")
      if settings["ShowVehicleDiagnostics"]:
        lines.append(f"{tr('Brake input')}  --")
    elif ui_state.received_since_started("carState") and sm.all_checks(["carState"]):
      car_state = sm["carState"]
      # Keep the original MAX display intact. Only report a fresh button target.
      target = button_target_speed(car_state, sm.all_checks(["selfdriveState"]), ui_state.engaged)
      if settings["ParamCruiseMode"] and target is not None:
        speed = f"{target:.0f} km/h" if ui_state.is_metric else f"{target / 1.609344:.0f} mph"
        lines.append(f"{tr('Target speed')} {speed}")
      lines.extend(vehicle_info_lines(car_state, settings, tr))
    if settings["ShowSystemInfo"] and (self._preview or ui_state.received_since_started("deviceState")) and sm.all_checks(["deviceState"]):
      device = sm["deviceState"]
      cpu = list(device.cpuUsagePercent)
      cpu_text = f"{sum(cpu) / len(cpu):.0f}%" if cpu else "--"
      lines.append(f"CPU {cpu_text}  MEM {device.memoryUsagePercent}%")
    elif self._preview and settings["ShowSystemInfo"]:
      lines.append("CPU --  MEM --")
    if not lines:
      return

    compact = rect.height < 480
    row, font, pad = (19, 14, 6) if compact else (45, 32, 16)
    margin = 35 if compact else 30
    width = min(206 if compact else 545, rect.width * 0.48)
    height = len(lines) * row + 2 * pad
    if self._preview:
      margin = 8 if compact else 30
      width = min(width, 158 if compact else 465)
      y = rect.y + rect.height - height - (8 if compact else 42)
    else:
      y = rect.y + (12 if compact else 330)
    x = rect.x + rect.width - width - margin
    rl.draw_rectangle_rounded(rl.Rectangle(x, y, width, height), 0.14, 10, rl.Color(0, 0, 0, 175))
    for i, line in enumerate(lines):
      gui_label(rl.Rectangle(x + pad, y + pad + i * row, width - 2 * pad, row), line, font, color=rl.WHITE, font_weight=FontWeight.MEDIUM)
