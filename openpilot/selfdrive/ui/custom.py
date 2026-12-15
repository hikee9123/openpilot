"""C3X display settings and offroad timers. No control or vehicle commands."""
import math

# Keep the legacy CustomParam keys. Only display options are consumed here.
TOGGLES = {
  "kegman": True, "kegmanCPU": True, "kegmanGPULoad": True, "kegmanBattery": True,
  "kegmanGPS": False, "kegmanAngle": False, "kegmanDistance": False, "kegmanSpeed": False,
  "kegmanLag": False, "ShowCarTracking": False, "DUAL_CAMERA_VIEW": False,
  "VehicleMotion": False, "RearLamps": False,
  "RearBrakeAI": False, "RearBrake11": False, "RearTurnAI": False,
  "tpms": True, "kegmanEngine": False, "ShowDebugMessage": False, "BrakeLights": True, "StockSccDisplay": True,
  "PedalColors": True, "ParamScreenOffAfterFade": True,
  "DepartureAlert": False, "DepartureLead": True, "DeparturePrediction": False,
  "DepartureMessage": True, "DepartureSound": True,
  "SignalDetection": False, "SignalTiny": False, "SignalDisplay": True, "SignalBox": False,
  "SignalAlerts": False, "SignalChime": False, "SignalLeft": False, "SignalDebug": False, "SignalLog": False,
}
# Default, minimum, maximum. Screen fade uses 10-second steps.
RANGES = {
  "ParamBrightness": (-12, -20, 5),
  "ParamAutoScreenOff": (8, 0, 120),
  "PowerOffSeconds": (0, 0, 3600),
  "DepartureVolume": (50, 10, 100), "DepartureStopSeconds": (3, 1, 10), "DepartureMessageSeconds": (3, 1, 10),
}


def _migrate_settings(raw) -> dict:
  values = raw.copy() if isinstance(raw, dict) else {}
  # Only migrate known UI keys. Preserve unrelated settings, including explicit zeroes.
  for old, new in (("kegmanGPU", "kegmanGPS"), ("ParamDebug", "ShowDebugMessage")):
    if old in values:
      values.setdefault(new, values.pop(old))
  # Previous master used minutes. The original fork used seconds despite its UI label.
  for old, scale in (("PowerOffMinutes", 60), ("ParamPowerOff", 1)):
    if old in values:
      value = values.pop(old)
      values.setdefault("PowerOffSeconds", _bounded_int(value, 0, 0, 60) * scale)
  return values


def _bounded_int(value, default, low, high):
  try:
    number = int(value) if isinstance(value, (str, int)) and not isinstance(value, bool) else default
  except (TypeError, ValueError, OverflowError):
    return default
  return number if low <= number <= high else default


def updated_settings(raw, key: str, value: int | bool) -> dict:
  values = _migrate_settings(raw)
  values[key] = value
  return values


def display_settings(raw) -> dict[str, int | bool]:
  values = _migrate_settings(raw)
  result: dict[str, int | bool] = {}
  for key, default in TOGGLES.items():
    value = values.get(key, default)
    if isinstance(value, str):
      text = value.strip().lower()
      value = True if text in ("1", "true", "on", "yes") else False if text in ("0", "false", "off", "no", "") else default
    result[key] = bool(value) if isinstance(value, int) or (isinstance(value, float) and math.isfinite(value)) else default
  for key, (default, low, high) in RANGES.items():
    result[key] = _bounded_int(values.get(key), default, low, high)
  return result


def display_is_current(now: float, started: float, received: float, published_ns: int) -> bool:
  # Both SubMaster.recv_time and the Python vehicleDisplay publisher use CLOCK_MONOTONIC.
  return (started <= received <= now and now - received < .35 and published_ns > 0
          and int(started * 1e9) <= published_ns <= int(received * 1e9)
          and int(now * 1e9) - published_ns < 350_000_000)


def display_gear(state, step: int) -> str:
  if state is None:
    return "--"
  gear = str(state.gearShifter)
  if gear in ("drive", "sport", "manumatic") and step > 0:
    return f"G{step}"
  return {"park": "P", "reverse": "R", "neutral": "N", "drive": "D", "sport": "S",
          "low": "L", "brake": "B", "eco": "ECO", "manumatic": "M"}.get(gear, "--")


def scc_status(state) -> str | None:
  if state is None:
    return None
  cruise = state.cruiseState
  if cruise.nonAdaptive or not cruise.available:
    return "OFF"
  return "ACTIVE" if cruise.enabled else "READY"


def gps_values(fix) -> tuple[float | None, float | None]:
  if fix is None or not fix.hasFix:
    return None, None
  # qcomgpsd writes VDOP to verticalAccuracy, which is not a distance.
  accuracy = fix.horizontalAccuracy if 0 < fix.horizontalAccuracy < math.inf else None
  altitude = fix.altitude if math.isfinite(fix.altitude) else None
  return accuracy, altitude


def gps_vdop(fix) -> float | None:
  if fix is not None and fix.hasFix and str(fix.source) == "qcomdiag" and 0 < fix.verticalAccuracy < 500:
    return fix.verticalAccuracy
  return None


def shutdown_step(held: float) -> int:
  return 60 if held >= 5 else 10 if held >= 3 else 5 if held >= 1 else 1


def recording_active(sm, started_frame: int) -> bool:
  key = "managerState"
  if not (sm.valid[key] and sm.alive[key] and sm.recv_frame[key] > started_frame):
    return False
  running = {p.name for p in sm[key].processes if p.running and p.shouldBeRunning}
  return {"loggerd", "micd"} <= running


def fill_ui_settings(info, settings):
  for key in TOGGLES:
    if key.startswith("kegman"):
      setattr(info, key, int(settings[key]))
  info.tpms = int(settings["tpms"])
  info.showDebugMessage = info.debug = int(settings["ShowDebugMessage"])
  info.brakeLights = bool(settings["BrakeLights"])
  info.stockSccDisplay = bool(settings["StockSccDisplay"])
  info.showCarTracking = int(settings["ShowCarTracking"])
  info.autoScreenOff = int(settings["ParamAutoScreenOff"])
  info.brightness = int(settings["ParamBrightness"])
  info.dualCameraView = bool(settings["DUAL_CAMERA_VIEW"])
  info.pedalColors = bool(settings["PedalColors"])
  info.screenOffAfterFade = bool(settings["ParamScreenOffAfterFade"])
  info.powerOffSeconds = int(settings["PowerOffSeconds"])
  info.departureVolume = int(settings["DepartureVolume"])


def adjusted_brightness(base: float, offset: int) -> float:
  return min(100., max(1., base * max(.2, 1. + .05 * offset)))


def idle_brightness(base: float, timeout: int, remaining: float) -> float:
  window = min(2., max(1., timeout / 5.))
  if timeout <= 0 or remaining > window:
    return base
  scale = .1 + .2 * max(0., remaining / window)
  return min(base, max(5., base * scale))


class DisplayFade:
  """Smoothly reverse an in-progress fade from its current level."""
  def __init__(self):
    self.level = 1.
    self.last_update: float | None = None
    self._start = 0.
    self._origin = self._target = 1.

  def update(self, now: float, awake: bool, ignition: bool, power_down: bool) -> float:
    target = 1. if awake or ignition else (0. if power_down else .1)
    if ignition:
      self.level = self._origin = self._target = 1.
    if target != self._target:
      self._start = self.last_update if self.last_update is not None else now
      self._origin, self._target = self.level, target
    self.last_update = now
    t = min(1., max(0., (now - self._start) / (1. if awake else 60.)))
    self.level = target if t == 1. else self._origin + (target - self._origin) * t * t * (3. - 2. * t)
    return self.level


def harness_connected(sm) -> bool:
  from openpilot.cereal import log
  pandas = sm["pandaStates"]
  return len(pandas) > 0 and pandas[0].harnessStatus in (log.PandaState.HarnessStatus.normal, log.PandaState.HarnessStatus.flipped)


def model_offroad(sm, now: float) -> bool:
  from openpilot.cereal import log
  # A stale false ignition flag alone is insufficient, including while the UI stalls.
  for key, age in (("deviceState", 2.), ("pandaStates", 1.)):
    if not sm.alive[key] or not sm.valid[key] or not 0 <= now - sm.recv_time[key] <= age:
      return False
  # A standalone device has no carState stream. If present, motion still vetoes model work.
  if sm.alive.get("carState") and sm.valid["carState"] and sm["carState"].vEgo != 0:
    return False
  pandas = sm["pandaStates"]
  return (not sm["deviceState"].started and len(pandas) > 0
          and all(p.pandaType != log.PandaState.PandaType.unknown and not p.ignitionLine and not p.ignitionCan for p in pandas))


def shutdown_allowed(params, compiling: bool = False) -> bool:
  if compiling:
    return False
  if not params.get_bool("IsOffroad") or params.get_bool("DisablePowerDown") or params.get_bool("IsEngaged"):
    return False
  updater = params.get("UpdaterState")
  return updater == "idle" or (updater is None and params.get_bool("DisableUpdates"))


class OffroadTimer:
  """Arm after driving, then count only uninterrupted, confirmed ignition-off time."""
  def __init__(self):
    self.disarm()

  def disarm(self):
    self.armed = False
    self.deadline: float | None = None
    self.remaining: int | None = None
    self.duration = 0
    self._cancelled = False
    self._parked = False

  def cancel(self):
    if self.armed:
      driving_trip = not self._parked
      self.disarm()
      self._cancelled = driving_trip

  def update(self, now: float, seconds: int, *, ignition: bool, driving: bool, confirmed_offroad: bool,
             allow_shutdown: bool = True) -> bool:
    if seconds <= 0:
      self.disarm()
    elif ignition:
      if self._parked:
        self.disarm()
      if not self._cancelled:
        self.armed |= driving
      self.deadline = self.remaining = None
    elif not confirmed_offroad:
      self.deadline = self.remaining = None
    else:
      self._parked = True
      if not self.armed:
        return False
      if self.deadline is None:
        self.duration = seconds
        self.deadline = now + self.duration
      self.remaining = max(0, math.ceil(self.deadline - now))
      if not self.remaining and allow_shutdown:
        self.disarm()
        return True
    return False
