"""Read-only HUD estimates. Neither vehicle motion nor signaling establishes driver intent."""
import math
import time
from collections import deque
from dataclasses import dataclass, field, replace
from itertools import pairwise

import numpy as np

from openpilot.selfdrive.modeld.lamp_models import enabled_models
from openpilot.selfdrive.ui.departure_alert import camera_monotonic, fresh, quiet
from openpilot.selfdrive.ui.onroad.lamp_evidence import Evidence, assignments
from openpilot.selfdrive.ui.onroad.lead_tracking import Target, radar_healthy
from openpilot.selfdrive.ui.onroad.rear_lamps import LampHistory, Lamps, RoadImage


@dataclass(frozen=True)
class Cue:
  slowing: bool = False
  hard: bool = False
  inward: bool = False
  merging: bool = False
  lamps: Lamps = Lamps.NONE
  ai: Lamps = Lamps.NONE


@dataclass(frozen=True)
class Observation:
  stamp: float
  target: Target
  speed: float
  gap: float | None

  def continues(self, last):
    t, old = self.target, last.target
    dt = self.stamp - last.stamp
    return (0 < dt <= .19 and t.source == old.source and t.track_id == old.track_id
            and abs(t.distance - old.distance - old.speed * dt) < .65 + dt
            and abs(t.lateral - old.lateral) < .28 + 2 * dt and abs(self.speed - last.speed) <= .6 + 10 * dt)


def boundary_gap(model, lane, target):
  if lane == "EGO" or len(model.laneLines) < 3 or len(model.laneLineProbs) < 3:
    return None
  edges = []
  for i in (1, 2):
    line = model.laneLines[i]
    if (not .65 <= model.laneLineProbs[i] <= 1. or len(line.x) < 2 or len(line.x) != len(line.y)
        or not line.x[0] <= target.distance <= line.x[-1] or not all(a < b for a, b in pairwise(line.x))):
      return None
    edges.append(float(np.interp(target.distance, line.x, line.y)))
  left, right = edges
  if not 2.6 <= right - left <= 4.6:
    return None
  return left + target.lateral if lane == "LEFT" else -target.lateral - right


@dataclass
class Track:
  history: deque[Observation] = field(default_factory=lambda: deque(maxlen=18))
  lights: LampHistory = field(default_factory=LampHistory)
  lamps: Lamps = Lamps.NONE
  lamp_time: float = -1.
  evidence: dict[str, Evidence] = field(default_factory=dict)

  def motion(self):
    latest = self.history[-1]
    while latest.stamp - self.history[0].stamp > .66:
      self.history.popleft()
    if len(self.history) < 6 or latest.stamp - self.history[0].stamp < .45:
      return 0., 0.
    # Both halves must agree. A sudden position or speed correction is not a sustained trend.
    first, middle = self.history[0], self.history[len(self.history) // 2]
    accel = math.inf
    inward = math.inf if all(s.gap is not None for s in self.history) else 0.
    for a, b in ((first, middle), (middle, latest)):
      dt = b.stamp - a.stamp
      accel = min(accel, (a.speed - b.speed) / dt)
      if a.gap is not None and b.gap is not None:
        inward = min(inward, (a.gap - b.gap) / dt, (abs(a.target.lateral) - abs(b.target.lateral)) / dt)
    return accel, inward

  def observe_lamps(self, image, target, path, slowing):
    if image is not None and 0 <= image.stamp - self.lamp_time < .075:
      return
    reading = image.measure(target, path) if image is not None else None
    if reading is None:
      self.lights = LampHistory()
      self.lamps = Lamps.NONE
      self.lamp_time = -1.
    else:
      self.lamp_time = image.stamp
      self.lamps = self.lights.update(self.lamp_time, reading, slowing)


class VehicleCues:
  def __init__(self):
    self.tracks: dict[str, Track] = {}
    self.cues: dict[str, Cue] = {}
    self.last_frame = -1
    self.cooldown = 0.

  def clear(self):
    self.tracks.clear()
    self.cues.clear()
    self.last_frame = -1
    return {}

  def _apply_ai(self, sm, names, image, now, started):
    for track in self.tracks.values():
      for name in list(track.evidence):
        if name not in names or image is None or now - track.evidence[name].stamp > .55:
          del track.evidence[name]
    if not names or image is None:
      return
    key = "rearLampPredictions"
    if fresh(sm, key, now, started):
      msg = sm[key]
      stamp = msg.captureMonoTime * 1e-9
      if (msg.model in names and started <= stamp <= now and now - stamp < .28 and len(msg.boxes) <= 16
          and any(msg.model not in t.evidence or t.evidence[msg.model].frame < msg.frameId for t in self.tracks.values())):
        states = assignments(self.tracks, image, sm["modelV2"].position, msg)
        for lane, track in self.tracks.items():
          track.evidence.setdefault(msg.model, Evidence()).observe(stamp, msg.frameId, states.get(lane))
    for lane, track in self.tracks.items():
      ai = Lamps.NONE
      for name, evidence in track.evidence.items():
        ai |= evidence.estimate(now, name == "turn12", track)
      cue = self.cues[lane]
      if ai:
        self.cues[lane] = replace(cue, lamps=cue.lamps | ai, ai=ai)

  def update(self, sm, targets, settings, now, started, image: RoadImage | None) -> dict[str, Cue]:
    motion, lights = settings["VehicleMotion"], settings["RearLamps"]
    if (not targets or not (motion or lights) or not settings["ShowCarTracking"]
        or not all(fresh(sm, k, now, started) for k in ("modelV2", "carState", "selfdriveState", "narrowRoadCameraState"))
        or not quiet(sm["selfdriveState"])):
      return self.clear()
    car, model = sm["carState"], sm["modelV2"]
    if not car.canValid or str(car.gearShifter) != "drive" or not 0 <= car.vEgo <= 70:
      return self.clear()
    radar = []
    for key in ("radarTracks", "radarState"):
      valid = fresh(sm, key, now, started)
      if not valid and sm.recv_time[key] > started:
        return self.clear()
      radar.append(sm[key] if valid else None)
    if not radar_healthy(*radar):
      return self.clear()

    stamp = sm.logMonoTime["modelV2"] * 1e-9
    capture = camera_monotonic(model.timestampEof) * 1e-9 if model.timestampEof else stamp
    if not -.001 <= now - capture < .25:
      return self.clear()
    if (not lights or image is None or not started <= image.stamp <= now or now - image.stamp >= .16 or abs(image.stamp - capture) > .12
        or not sm.valid["deviceState"] or not sm.alive["deviceState"] or not 0 <= now - sm.recv_time["deviceState"] < 2.
        or sm["deviceState"].thermalStatus != 0 or not 0 < model.modelExecutionTime < .048
        or not 0 <= model.frameDropPerc < 3 or now < self.cooldown):
      image = None
    changing = car.leftBlinker or car.rightBlinker or model.meta.laneChangeState != 0
    if model.frameId < self.last_frame:
      self.clear()
    if model.frameId == self.last_frame:
      return {k: cue for k, cue in self.cues.items() if k in targets and targets[k] == self.tracks[k].history[-1].target
              and (not cue.lamps or image is not None) and (not cue.inward or (motion and not changing)) and (not cue.slowing or motion)}
    self.last_frame = model.frameId

    begin = time.monotonic()
    tracks, cues = {}, {}
    for lane, target in targets.items():
      if (not target.valid() or target.distance > 85 or (target.source == "CAMERA" and target.probability < .75)
          or (target.source == "RADAR" and target.track_id < 0)):
        continue
      ego = model.velocity.x[0] if target.source == "CAMERA" and model.velocity.x else car.vEgo
      speed = ego + target.speed
      if not -.8 <= speed <= 75:
        continue
      gap = boundary_gap(model, lane, target) if motion and not changing else None
      sample = Observation(capture, target, speed, gap)
      track = self.tracks.get(lane)
      if track is None or not sample.continues(track.history[-1]):
        track = Track()
      tracks[lane] = track
      track.history.append(sample)
      decel, inward = track.motion()
      closing = gap is not None and .25 < gap < 2.6 and inward >= .42 and car.vEgo > 2 and speed > 1.
      slowing = motion and lane == "EGO" and decel >= 1.35
      if image is not None or track.lamp_time >= 0:
        track.observe_lamps(image, target, model.position, decel >= 1.35)
        if image is not None and time.monotonic() - begin > .004:
          self.cooldown = now + 2.
          image = None
      cues[lane] = Cue(slowing, slowing and decel >= 3.5, closing, closing and gap <= 1.15 and gap / inward < 2., track.lamps)
    self.tracks, self.cues = tracks, cues
    self._apply_ai(sm, enabled_models(settings), image, now, started)
    return cues
