import math
from dataclasses import dataclass

import raylib_nb as rl

from openpilot.common.constants import CV
from openpilot.selfdrive.ui.custom import display_gear, gps_values, scc_status
from openpilot.selfdrive.ui.onroad.lead_tracking import Target, radar_healthy, track_leads
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import FontWeight, gui_app
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.lib.text_measure import measure_text_cached

BACKGROUND = rl.Color(8, 18, 27, 178)
LABEL = rl.Color(203, 218, 230, 255)
CAUTION = rl.Color(255, 199, 75, 255)
HIGH = rl.Color(255, 95, 85, 255)
LANES = {"EGO": CAUTION, "LEFT": rl.Color(99, 185, 255, 255), "RIGHT": rl.Color(98, 231, 159, 255)}
METRIC_KEYS = ("kegmanCPU", "kegmanGPULoad", "kegmanGPS", "kegmanAngle", "kegmanDistance", "kegmanSpeed", "kegmanEngine", "kegmanLag")


def target_color(lane: str, target: Target):
  return HIGH if target.distance < 8 or target.speed < -5 else LANES[lane]


def _fresh(service):
  sm = ui_state.sm
  if sm.valid[service] and sm.alive[service] and ui_state.received_since_started(service):
    return sm[service]
  return None


def radar_inputs():
  tracks, radar = _fresh("radarTracks"), _fresh("radarState")
  if not radar_healthy(tracks, radar) or (tracks is None and ui_state.received_since_started("radarTracks")):
    return None, None
  return tracks, radar


def tracked_vehicles() -> dict[str, Target]:
  if ui_state.custom["ShowCarTracking"] and (model := _fresh("modelV2")) is not None:
    car = _fresh("carState")
    return track_leads(model, *radar_inputs(), ego_speed=car.vEgo if car is not None else None)
  return {}


def _distance(value):
  return f"{value:.1f} m" if ui_state.is_metric else f"{value / .3048:.0f} ft"


def _speed(value):
  return f"{value * CV.MS_TO_KPH:+.1f} km/h" if ui_state.is_metric else f"{value * CV.MS_TO_MPH:+.1f} mph"


def _threshold(value, warning, high):
  return HIGH if value > high else CAUTION if value > warning else rl.WHITE


@dataclass(frozen=True)
class Measure:
  label: str
  value: str
  color: rl.Color
  detail: str = ""
  detail_color: rl.Color | None = None


def _processor(label, temps, loads):
  temp = max((v for v in temps if math.isfinite(v) and 0 < v <= 150), default=0)
  load = max((v for v in loads if 0 <= v <= 100), default=-1)
  return Measure(label, f"{temp:.1f}°C" if temp else "--", _threshold(temp, 60, 90),
                 f"{load}%" if load >= 0 else "--", _threshold(load, 80, 92))


def _metrics():
  settings = ui_state.custom
  defaults = not any(settings[k] for k in METRIC_KEYS)
  device = _fresh("deviceState")
  if device is not None:
    if settings["kegmanCPU"] or defaults:
      yield _processor("CPU", device.cpuTempC, device.cpuUsagePercent)
    if settings["kegmanGPULoad"] or defaults:
      yield _processor("GPU", device.gpuTempC, [device.gpuUsagePercent])
  if settings["kegmanGPS"] or defaults:
    for service in ("gpsLocationExternal", "gpsLocation"):
      accuracy, altitude = gps_values(_fresh(service))
      if accuracy is not None or altitude is not None:
        yield Measure("GPS / ALT", _distance(accuracy) if accuracy is not None else "--", _threshold(accuracy or 0., 2, 5),
                      _distance(altitude) if altitude is not None else "--")
        break
  if settings["kegmanAngle"] or defaults:
    state = _fresh("carState")
    if state is not None and math.isfinite(state.steeringAngleDeg):
      angle = state.steeringAngleDeg
      yield Measure("STEERING", f"{angle:+.1f}°", _threshold(abs(angle), 30, 55))
  if settings["kegmanDistance"] or settings["kegmanSpeed"]:
    _, radar = radar_inputs()
    lead = radar.leadOne if radar is not None and radar.leadOne.present else None
    if settings["kegmanDistance"]:
      model = _fresh("modelV2")
      prediction = model.leadsV3[0] if model is not None and model.leadsV3 else None
      distance = lead.dRel if lead is not None and 0 < lead.dRel < math.inf else None
      estimate = None
      if prediction is not None and prediction.prob > .1 and prediction.x and 0 < prediction.x[0] < math.inf:
        estimate = prediction.x[0]
      if distance is not None or estimate is not None:
        color = _threshold(-distance, -15, -5) if distance is not None else LABEL
        yield Measure("DIST / MODEL", _distance(distance) if distance is not None else "--", color,
                      _distance(estimate) if estimate is not None else "--")
    if settings["kegmanSpeed"] and lead is not None and math.isfinite(lead.vRel):
      yield Measure("REL SPEED", _speed(lead.vRel), _threshold(-lead.vRel, 0, 5))
  if settings["kegmanEngine"] and (display := ui_state.vehicle_display()) is not None:
    gear = display_gear(_fresh("carState"), display.gearStep)
    rpm = display.engineRpm
    if display.electric:
      yield Measure("MOTOR / GEAR", "EV", LANES["RIGHT"], gear, LANES["LEFT"])
    elif rpm >= 0 or gear != "--":
      yield Measure("RPM / GEAR", f"{rpm:.0f}" if rpm >= 0 else "--", _threshold(rpm, 2000, 3000), gear, LANES["LEFT"])
  if settings["kegmanLag"] or defaults:
    yield Measure("UI FRAME", f"{rl.get_frame_time() * 1000:.1f} ms", rl.WHITE)


def _text(text, x, y, width, size, color):
  font = gui_app.font(FontWeight.SEMI_BOLD)
  length = measure_text_cached(font, text, size).x
  if length > width:
    size = max(1, int(size * width / length))
    length = measure_text_cached(font, text, size).x
  rl.draw_text_ex(font, text, rl.Vector2(x + (width - length) / 2, y), size, 0, color)


def draw_no_camera(rect):
  _text(tr("Camera feed unavailable"), rect.x, rect.y + rect.height / 2 - 30, rect.width, 52, rl.WHITE)


def _draw_tires(rect, display):
  pressures = (display.pressureFL, display.pressureFR, display.pressureRL, display.pressureRR)
  if not any(psi > 0 for psi in pressures):
    return
  # Keep the face icon clear on both left- and right-hand-drive layouts.
  right = ui_state.sm["driverMonitoringState"].isRHD
  x = rect.x + (rect.width - 460 if right else 235)
  y = rect.y + rect.height - 174
  rl.draw_rectangle_rounded(rl.Rectangle(x, y, 225, 148), .25, 10, BACKGROUND)
  _text("TPMS   PSI", x + 8, y + 7, 209, 26, LABEL)
  for i, psi in enumerate(pressures):
    color = LABEL if psi < 0 else HIGH if psi < 30 else rl.WHITE
    _text(f"{psi:.0f}" if psi > 0 else "--", x + 6 + (i % 2) * 108, y + 38 + (i // 2) * 50, 105, 43, color)


def _draw_scc(rect, display):
  if not display.stockScc or (display.leadDistance < 0 and display.gapSet < 0):
    return
  status = scc_status(_fresh("carState"))
  if status is None:
    return
  x = rect.x + 46
  y = rect.y + (606 if ui_state.custom["ShowCarTracking"] else 290)
  rl.draw_rectangle_rounded(rl.Rectangle(x, y, 458, 64), .35, 10, BACKGROUND)
  if status == "OFF":
    _text(tr("SCC OFF"), x + 10, y + 12, 438, 33, LABEL)
    return
  active = status == "ACTIVE"
  distance = display.leadDistance
  color = _threshold(-distance, -18, -8) if active and distance > 0 else LABEL
  gap = str(display.gapSet) if display.gapSet > 0 else "--"
  _text(tr("SCC ACTIVE") if active else tr("SCC READY"), x + 8, y + 13, 176, 31, LANES["RIGHT"] if active else LABEL)
  _text(_distance(distance) if distance > 0 else "--", x + 188, y + 12, 136, 33, color)
  _text(f"GAP  {gap}", x + 328, y + 12, 120, 33, rl.WHITE if active else LABEL)


def _draw_trace(rect, display):
  # Bound the panel between the outer instrument areas, even with the sidebar open.
  x, y, width = rect.x + 478, rect.y + rect.height - 174, rect.width - 956
  if width < 300:
    return
  if display is not None:
    tracks, _ = radar_inputs()
    count = str(len(tracks.points)) if tracks is not None else "--"
    state = _fresh("carState")
    steering = f"{state.steeringAngleDeg:.1f}" if state is not None and math.isfinite(state.steeringAngleDeg) else "--"
    main = str(int(state.cruiseState.available)) if state is not None else "--"
    lines = (f"{display.trace1}   RADAR {count}", f"SA {steering}   MAIN {main}   {display.trace2}", display.trace3)
  else:
    params = _fresh("carParams")
    name = params.carFingerprint if params is not None else "--"
    lines = (f"CAR  {name}", tr("No fresh vehicle display signals"), "CAN  --")
  rl.draw_rectangle_rounded(rl.Rectangle(x, y, width, 148), .2, 10, BACKGROUND)
  for i, line in enumerate(lines):
    _text(line[:100], x + 16, y + 9 + 44 * i, width - 32, 34, LABEL if i else rl.WHITE)


def draw_custom_hud(rect, targets: dict[str, Target]):
  display = ui_state.vehicle_display()
  if display is not None:
    if ui_state.custom["tpms"]:
      _draw_tires(rect, display)
    if ui_state.custom["StockSccDisplay"]:
      _draw_scc(rect, display)
  if ui_state.custom["ShowDebugMessage"]:
    _draw_trace(rect, display)

  if ui_state.custom["kegman"]:
    metrics = list(_metrics())
    if metrics:
      x, y = rect.x + rect.width - 286, rect.y + 42
      rl.draw_rectangle_rounded(rl.Rectangle(x, y, 248, 94 * len(metrics) + 16), .15, 10, BACKGROUND)
      for row in metrics:
        _text(row.label, x + 12, y + 9, 224, 28, LABEL)
        _text(row.value, x + 12, y + 39, 108 if row.detail else 224, 42, row.color)
        if row.detail:
          _text(row.detail, x + 128, y + 39, 108, 42, row.detail_color if row.detail_color is not None else rl.WHITE)
        y += 94

  if ui_state.custom["ShowCarTracking"]:
    x, y = rect.x + 46, rect.y + 290
    rl.draw_rectangle_rounded(rl.Rectangle(x, y, 458, 304), .18, 10, BACKGROUND)
    status = "CAR TRACKING"
    if _fresh("modelV2") is None:
      status = "NO MODEL DATA"
    elif not radar_healthy(_fresh("radarTracks"), _fresh("radarState")):
      status = "RADAR FAULT"
    elif ui_state.received_since_started("radarTracks") and _fresh("radarTracks") is None:
      status = "NO RADAR DATA"
    _text(status, x + 10, y + 9, 438, 26, LABEL if status == "CAR TRACKING" else CAUTION)
    y += 38
    for lane, lane_color in LANES.items():
      target = targets.get(lane)
      _text(lane, x + 10, y + 10, 104, 33, target_color(lane, target) if target else lane_color)
      if target is None:
        _text("--" if status == "NO MODEL DATA" else tr("None"), x + 122, y + 10, 143, 33, LABEL)
      else:
        color = HIGH if target.distance < 8 or target.speed < -5 else CAUTION if target.distance < 18 or target.speed < -2 else rl.WHITE
        _text(_distance(target.distance), x + 122, y + 10, 143, 33, color)
        _text(_speed(target.speed), x + 272, y + 10, 174, 33, color)
        detail = target.source
        if target.track_id >= 0:
          detail += f"   #{target.track_id}"
        detail += f"   p{target.probability:.0%}"
        _text(detail, x + 10, y + 48, 438, 26, LABEL)
      y += 84
