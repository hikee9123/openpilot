"""C3X display settings and offroad timers. No control or vehicle commands."""
import math

# Keep the legacy CustomParam keys. Only display options are consumed here.
TOGGLES = {
  "kegman": True, "kegmanCPU": True, "kegmanGPULoad": True, "kegmanBattery": True,
  "kegmanGPS": False, "kegmanAngle": False, "kegmanDistance": False, "kegmanSpeed": False,
  "kegmanLag": False, "ShowCarTracking": False, "DUAL_CAMERA_VIEW": False,
  "tpms": True, "kegmanEngine": False, "ShowDebugMessage": False, "BrakeLights": True, "StockSccDisplay": True,
  "PedalColors": True, "ParamScreenOffAfterFade": True,
}
# default, minimum, maximum. Use minutes explicitly, never reinterpret a legacy seconds timer.
RANGES = {
  "ParamBrightness": (-12, -20, 5),
  "ParamAutoScreenOff": (8, 0, 120),
  "PowerOffMinutes": (0, 0, 60),
}


def display_settings(raw) -> dict[str, int | bool]:
  values = raw if isinstance(raw, dict) else {}
  result: dict[str, int | bool] = {}
  for key, default in TOGGLES.items():
    alias = {"kegmanGPS": "kegmanGPU", "ShowDebugMessage": "ParamDebug"}.get(key, key)
    value = values.get(key, values.get(alias, default))
    if isinstance(value, str):
      text = value.strip().lower()
      value = True if text in ("1", "true", "on", "yes") else False if text in ("0", "false", "off", "no", "") else default
    result[key] = bool(value) if isinstance(value, int) or (isinstance(value, float) and math.isfinite(value)) else default
  for key, (default, low, high) in RANGES.items():
    value = values.get(key, default)
    try:
      number = int(value) if isinstance(value, (str, int)) and not isinstance(value, bool) else default
    except (TypeError, ValueError, OverflowError):
      number = default
    result[key] = number if low <= number <= high else default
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
  info.powerOffMinutes = int(settings["PowerOffMinutes"])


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


def shutdown_allowed(params) -> bool:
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

  def cancel(self):
    if self.armed:
      self.disarm()
      self._cancelled = True

  def update(self, now: float, minutes: int, *, ignition: bool, driving: bool, confirmed_offroad: bool,
             allow_shutdown: bool = True) -> bool:
    if not ignition:
      self._cancelled = False
    if minutes <= 0:
      self.disarm()
    elif self._cancelled:
      return False
    elif ignition:
      self.armed |= driving
      self.deadline = self.remaining = None
    elif not confirmed_offroad:
      self.deadline = self.remaining = None
    elif self.armed:
      if self.deadline is None:
        self.duration = minutes * 60
        self.deadline = now + self.duration
      self.remaining = max(0, math.ceil(self.deadline - now))
      if not self.remaining and allow_shutdown:
        self.disarm()
        return True
    return False
