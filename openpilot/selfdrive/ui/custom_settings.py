import json
import math


# 주행 기능의 초기값은 비활성화한다. 밝기와 타임아웃은 기본 동작을 유지한다.
DEFAULTS = {
  "ParamCruiseMode": 0, "ParamCruiseGap": 0, "ParamCurveSpeedLimit": 70,
  "ParamAutoEngage": 30, "ParamAutoLaneChange": 0, "ParamGasSet5": 0,
  "ParamBrightness": 0, "ParamAutoScreenOff": 0,
  "ShowCarTracking": 0, "ShowDebugMessage": 0, "ShowSystemInfo": 0,
  "tpms": 0, "ShowLeadDistance": 0, "ShowCruiseGap": 0, "ShowVehicleDiagnostics": 0,
}

RANGES = {
  "ParamCruiseMode": (0, 15), "ParamCruiseGap": (0, 4), "ParamCurveSpeedLimit": (30, 100),
  "ParamAutoEngage": (30, 100), "ParamAutoLaneChange": (0, 500),
  "ParamBrightness": (-20, 5), "ParamAutoScreenOff": (0, 120),
  "ShowCarTracking": (0, 1), "ShowDebugMessage": (0, 1), "ShowSystemInfo": (0, 1),
  "tpms": (0, 1), "ShowLeadDistance": (0, 1), "ShowCruiseGap": (0, 1), "ShowVehicleDiagnostics": (0, 1),
  "ParamGasSet5": (0, 1),
}

DISPLAY_SETTINGS = {
  "ParamBrightness", "ParamAutoScreenOff", "ShowCarTracking", "ShowDebugMessage", "ShowSystemInfo",
  "tpms", "ShowLeadDistance", "ShowCruiseGap", "ShowVehicleDiagnostics",
}


def normalize_lane_change_delay(value):
  if value <= 0:
    return 0
  return min(500, max(50, ((value + 25) // 50) * 50))


def custom_setting_editable(key, state):
  if key in DISPLAY_SETTINGS:
    return True
  if key in ("ParamCruiseGap", "ParamAutoEngage") and state.custom_settings["ParamCruiseMode"] == 0:
    return False
  if not state.started:
    return not state.ignition

  # 시동 전 수신한 정차 정보나 끊긴 제어 상태로 크루즈 설정을 열지 않는다.
  services = ["carState", "selfdriveState"]
  if not all(state.received_since_started(s) for s in services) or not state.sm.all_checks(services):
    return False
  car = state.sm["carState"]
  return car.standstill and not state.engaged and not car.cruiseState.enabled


def parse_custom_settings(raw):
  try:
    values = json.loads(raw) if raw else {}
  except (ValueError, TypeError, UnicodeDecodeError):
    values = {}
  if not isinstance(values, dict):
    values = {}
  result = dict(DEFAULTS)
  for key, default in DEFAULTS.items():
    try:
      value = int(values.get(key, default))
    except (TypeError, ValueError, OverflowError):
      value = default
    low, high = RANGES[key]
    result[key] = max(low, min(high, value))
    if key == "ParamAutoLaneChange":
      result[key] = normalize_lane_change_delay(result[key])
  return result


def update_custom_setting(params, key, value):
  if key not in DEFAULTS:
    raise KeyError(key)
  raw = params.get("CustomParam")
  try:
    saved = json.loads(raw) if raw else {}
  except (ValueError, TypeError, UnicodeDecodeError):
    saved = {}
  if not isinstance(saved, dict):
    saved = {}
  low, high = RANGES[key]
  saved[key] = max(low, min(high, int(value)))
  if key == "ParamAutoLaneChange":
    saved[key] = normalize_lane_change_delay(saved[key])
  params.put("CustomParam", json.dumps(saved, ensure_ascii=False), block=True)
  return parse_custom_settings(json.dumps(saved))


def migrate_lane_change_delay(params):
  raw = params.get("CustomParam")
  try:
    saved = json.loads(raw) if raw else {}
    value = int(saved["ParamAutoLaneChange"])
  except (ValueError, TypeError, UnicodeDecodeError, KeyError, OverflowError):
    return
  normalized = normalize_lane_change_delay(value)
  if value != normalized:
    update_custom_setting(params, "ParamAutoLaneChange", normalized)


def populate_custom_message(message, settings):
  community = message.uICustom.community
  community.cruiseMode = settings['ParamCruiseMode']
  community.cruiseGap = settings['ParamCruiseGap']
  community.curveSpeedLimit = settings['ParamCurveSpeedLimit']
  community.autoEngage = settings['ParamAutoEngage']
  community.autoLaneChange = settings['ParamAutoLaneChange']
  community.gasSet5 = bool(settings['ParamGasSet5'])
  ui = message.uICustom.userInterface
  ui.showDebugMessage = settings['ShowDebugMessage']
  ui.showCarTracking = settings['ShowCarTracking']
  ui.tpms = settings['tpms']
  ui.kegman = settings['ShowSystemInfo']
  ui.brightness = settings['ParamBrightness']
  ui.autoScreenOff = settings['ParamAutoScreenOff']


def button_target_mode(car_state):
  return bool(car_state.carSCustom.supportedCars)


def driver_max_speed(car_state, live, enabled):
  if live and enabled and button_target_mode(car_state):
    maximum = car_state.carSCustom.driverMaxSpeedKph
    if 30 <= maximum <= 145:
      return maximum
  return None


def preset_max_speed(car_state, live):
  """Standby MAX can be visible before engagement. Never expose it as an active limit."""
  data = car_state.carSCustom
  if live and button_target_mode(car_state) and car_state.cruiseState.available and not data.driverMaxSpeedKph:
    if 30 <= data.presetMaxSpeedKph <= 145:
      return data.presetMaxSpeedKph
  return None


def button_target_speed(car_state, live, enabled):
  """Return the active button-control target in km/h, or None when unavailable."""
  if not live or not enabled:
    return None
  data = car_state.carSCustom
  target = data.buttonTargetKph
  if button_target_mode(car_state) and data.buttonTargetValid and math.isfinite(target) and 30 <= target <= 210:
    return target
  return None


def scc_warning(data, tr=lambda text: text, *, standstill=False):
  if data.sccAboveMax:
    if standstill:
      return tr("SCC above MAX - adjustment paused while stopped")
    if data.sccButtonFailed and not data.buttonTargetValid:
      return tr("SCC above MAX - auto adjustment stopped")
    return tr("SCC set speed above MAX")
  if data.sccButtonFailed:
    return tr("SCC not responding - check set speed")
  return ""


def vehicle_info_lines(car_state, settings, translate=lambda text: text):
  data = car_state.carSCustom
  if len(data.supportedCars) == 0:
    return []

  def measured(value, unit):
    return f"{value:.0f}{unit}" if math.isfinite(value) and value > 0 else "--"

  lines = []
  if settings["tpms"]:
    p = data.tpms
    lines.append(f"{translate('TPMS raw')} FL {measured(p.fl, '')}  FR {measured(p.fr, '')}")
    lines.append(f"RL {measured(p.rl, '')}  RR {measured(p.rr, '')}")
  if settings["ShowLeadDistance"]:
    lines.append(translate("Lead distance") + " " + measured(data.leadDistance, " m"))
  if settings["ShowCruiseGap"]:
    lines.append(translate("Cruise gap") + " " + (str(data.gapSet) if 1 <= data.gapSet <= 4 else "--"))
  if settings["ShowVehicleDiagnostics"]:
    lines.append(translate("Brake input") + " " + (f"{data.breakPos:.0f}" if math.isfinite(data.breakPos) else "--"))
  return lines


def debug_info_rows(car_state, settings):
  """Keep each message in its own column even when an adjacent message is missing."""
  data = car_state.carSCustom
  if not settings["ShowDebugMessage"] or not data.supportedCars:
    return (), ()

  metrics = ()
  sample = data.speedComparison
  if sample.valid and data.buttonTargetValid:
    metrics = (f"BTN {data.buttonTargetKph:.1f}   SIM {sample.shadowKph:.1f} km/h",
               f"SCC {sample.sccKph:.0f}   MPC {sample.mpcKph:.1f} km/h",
               f"aT {sample.aTarget:+.2f}   aE {car_state.aEgo:+.2f} m/s²")
  messages = (data.alertTextMsg1, data.alertTextMsg2, data.alertTextMsg3)
  return metrics, messages if any(messages) else ()
