"""Read-only departure reminders. A predicted path cannot establish a traffic light's color."""
import math
import time
from enum import IntEnum
from itertools import pairwise

import numpy as np

from openpilot.selfdrive.modeld.traffic_light import Light
from openpilot.selfdrive.ui.onroad.lead_tracking import Target, radar_healthy, track_leads


class Departure(IntEnum):
  NONE = 0
  LEAD = 1
  CHECK = 2
  SIGNAL = 3


def camera_monotonic(stamp: int) -> int:
  # camerad uses CLOCK_BOOTTIME, which includes time suspended. Python publishers use monotonic time.
  clock = getattr(time, "CLOCK_BOOTTIME", None)
  if clock is not None:
    offset = time.clock_gettime_ns(clock) - time.monotonic_ns()
    if offset > 1_000_000:
      return stamp - offset
  return stamp


def fresh(sm, key: str, now: float, started: float = 0.) -> bool:
  stamp = sm.logMonoTime[key]
  if key == "narrowRoadCameraState":
    stamp = camera_monotonic(stamp)
  return (sm.valid[key] and sm.alive[key] and started <= sm.recv_time[key] <= now
          and now - sm.recv_time[key] < .3 and stamp > 0 and int(started * 1e9) <= stamp <= int(now * 1e9)
          and int(now * 1e9) - stamp < 300_000_000)


def stopped(car) -> bool:
  return (car.canValid and car.standstill and abs(car.vEgo) <= .3 / 3.6 and str(car.gearShifter) == "drive"
          and not (car.parkingBrake or car.doorOpen or car.gasPressed))


def quiet(ss) -> bool:
  return ss.alertSize == 0 and ss.alertSound == 0


def current_signal(sm, now, started, settings):
  if not (settings["SignalDetection"] and fresh(sm, "trafficLight", now, started)
          and fresh(sm, "carState", now, started) and stopped(sm["carState"])
          and fresh(sm, "selfdriveState", now, started) and quiet(sm["selfdriveState"])
          and fresh(sm, "narrowRoadCameraState", now, started) and fresh(sm, "modelV2", now, started)):
    return None
  signal = sm["trafficLight"]
  stamp = signal.captureMonoTime
  if (signal.tiny != settings["SignalTiny"] or not int(started * 1e9) <= stamp <= int(now * 1e9) or int(now * 1e9) - stamp >= 450_000_000
      or signal.light not in (Light.RED, Light.GREEN, Light.YELLOW, Light.LEFT) or not .75 <= signal.score <= 1.
      or not 0 < signal.x < 1 or not 0 < signal.y < 1 or not 0 < signal.width < 1 or not 0 < signal.height < 1):
    return None
  return signal


def signal_direction(signal, car, settings):
  if signal is None or car.rightBlinker:
    return False
  if car.leftBlinker:
    return settings["SignalLeft"] and signal.light == Light.LEFT
  return signal.light == Light.GREEN


def predicted_motion(model) -> bool | None:
  """Require agreement between the 3-second plan and the model's current action."""
  t, x, v = model.position.t, model.position.x, model.velocity.x
  if len(t) < 2 or len(t) != len(x) or len(t) != len(v) or not t[0] <= 3. <= t[-1]:
    return None
  if not all(math.isfinite(a) for seq in (t, x, v) for a in seq) or any(b <= a for a, b in pairwise(t)):
    return None
  distance = np.interp(3., t, x) - x[0]
  speed = np.interp(3., t, v)
  accel = model.action.desiredAcceleration
  if math.isfinite(accel):
    if model.action.shouldStop and abs(distance) < 1. and abs(speed) < .5 and accel < .1:
      return False
    if not model.action.shouldStop and distance > 2. and speed > 1.2 and accel > .2:
      return True
  return None


class DepartureAlert:
  def __init__(self):
    self.notified = False
    self.saw_lead = False
    self.driving_since: float | None = None
    self.last_update = -1.
    self.last_frame = -1
    self.last_sample = -1.
    self.reset_stop()

  def reset_stop(self):
    self.visible = Departure.NONE
    self.until = 0.
    self.stop_since: float | None = None
    self.baseline: Target | None = None
    self.previous: Target | None = None
    self.stationary_since: float | None = None
    self.armed = False
    self.moving_since: float | None = None

  def _lead_moving(self, lead: Target, now: float, dt: float) -> bool:
    # Track IDs are unavailable on camera-only cars. Reject jumps and lateral drift even with a radar ID.
    prev = self.previous
    if (not lead.valid() or abs(lead.lateral) > 1.5 or lead.distance > 40.
        or (lead.source == "CAMERA" and lead.probability < .75)
        or (prev is not None and (lead.track_id != prev.track_id or abs(lead.lateral - prev.lateral) > .65
                                or abs(lead.distance - prev.distance - prev.speed * dt) > .85))):
      self.reset_stop()
      return False
    self.previous = lead
    if self.baseline is None:
      if abs(lead.speed) <= .3:
        self.baseline = lead
        self.stationary_since = now
      return False
    if abs(lead.lateral - self.baseline.lateral) > .9:
      self.reset_stop()
      return False
    if not self.armed:
      if abs(lead.speed) > .3 or abs(lead.distance - self.baseline.distance) > .6:
        self.baseline = None
        return False
      self.armed = self.stationary_since is not None and now - self.stationary_since >= .6
    return self.armed and lead.speed >= 2 / 3.6 and lead.distance > self.baseline.distance

  def _observe(self, now, dt, settings, lead, model, signal, car):
    if self.stop_since is None:
      self.stop_since = now

    if lead is not None:
      if not self.saw_lead:
        self.armed = False
        self.moving_since = self.stationary_since = None
      self.saw_lead = True
      moving = settings["DepartureLead"] and self._lead_moving(lead, now, dt)
      event, hold = Departure.LEAD, .8
    elif self.saw_lead:
      # Loss of a lead is never evidence of movement or a signal change.
      self.reset_stop()
      return Departure.NONE
    elif settings["SignalDetection"] and settings["SignalAlerts"]:
      # Never fill gaps in camera evidence with the driving model's prediction.
      if (not signal_direction(signal, car, settings) or not signal.changed
          or not int((self.stop_since - .3) * 1e9) <= signal.redSince <= signal.captureMonoTime - 3_000_000_000):
        return Departure.NONE
      moving, event, hold = True, Departure.SIGNAL, 0.
    elif settings["DeparturePrediction"]:
      motion = predicted_motion(model)
      if not self.armed:
        if motion is False:
          if self.stationary_since is None:
            self.stationary_since = now
          self.armed = now - self.stationary_since >= .8
        else:
          self.stationary_since = None
      moving = self.armed and motion is True
      event, hold = Departure.CHECK, 1.5
    else:
      return Departure.NONE

    if not moving:
      self.moving_since = None
      return Departure.NONE
    if self.moving_since is None:
      self.moving_since = now
    if now - self.moving_since < hold or now - self.stop_since < settings["DepartureStopSeconds"]:
      return Departure.NONE
    if lead is not None and (self.baseline is None or lead.distance - self.baseline.distance < 1.5):
      return Departure.NONE
    self.notified = True
    self.visible = event
    self.until = now + settings["DepartureMessageSeconds"]
    return event

  def update(self, sm, now: float, started: float, settings: dict, signal=None) -> Departure:
    """Return one pulse per stop. The banner has its own lifetime."""
    if not 0 <= now - self.last_update < .3:
      self.driving_since = None
      self.reset_stop()
    self.last_update = now
    if not fresh(sm, "carState", now, started) or not sm["carState"].canValid:
      self.driving_since = None
      self.reset_stop()
      return Departure.NONE

    car = sm["carState"]
    if str(car.gearShifter) == "drive" and not car.standstill and 1.4 <= car.vEgo < math.inf:
      if self.driving_since is None:
        self.driving_since = now
      if now - self.driving_since >= 1.:
        self.notified = self.saw_lead = False
    else:
      self.driving_since = None

    if (not settings["DepartureAlert"] or not stopped(car) or not fresh(sm, "selfdriveState", now, started)
        or not quiet(sm["selfdriveState"]) or not fresh(sm, "modelV2", now, started)
        or not fresh(sm, "narrowRoadCameraState", now, started)):
      self.reset_stop()
      return Departure.NONE
    model = sm["modelV2"]
    dt = now - self.last_sample
    if dt > .3 or dt < 0 or model.frameId < self.last_frame:
      self.reset_stop()
    if now >= self.until:
      self.visible = Departure.NONE
    if model.frameId == self.last_frame:
      return Departure.NONE
    self.last_frame, self.last_sample = model.frameId, now
    tracks, radar = (sm[k] if fresh(sm, k, now, started) else None for k in ("radarTracks", "radarState"))
    if (not radar_healthy(tracks, radar) or (tracks is None and sm.recv_time["radarTracks"] > started)
        or (radar is None and sm.recv_time["radarState"] > started)
        or not model.leadsV3 or not model.velocity.x or not math.isfinite(model.velocity.x[0])):
      self.reset_stop()
      return Departure.NONE
    if self.notified and not self.visible:
      return Departure.NONE
    lead = track_leads(model, tracks, radar, car.vEgo).get("EGO")
    if self.visible:
      # Withdraw an outdated reminder without rearming it at the same stop.
      if self.visible == Departure.SIGNAL:
        if lead is not None or not signal_direction(signal, car, settings) or not signal.redSince:
          self.visible = Departure.NONE
      elif self.visible == Departure.CHECK:
        if lead is not None or predicted_motion(model) is not True:
          self.visible = Departure.NONE
      elif lead is None or not self._lead_moving(lead, now, dt):
        self.visible = Departure.NONE
      return Departure.NONE
    return self._observe(now, dt, settings, lead, model, signal, car)
