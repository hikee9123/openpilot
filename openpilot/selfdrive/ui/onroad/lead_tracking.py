"""Display-only association. Use radar coordinates (left positive) throughout."""
import math
from dataclasses import dataclass, replace

import numpy as np

RADAR_TO_CAMERA = 1.52  # m, same origin shift as radard
MAX_SPEED_DIFFERENCE = 5.  # m/s, display association only


def model_distance(x: float) -> float:
  return x - RADAR_TO_CAMERA


@dataclass(frozen=True)
class Target:
  distance: float
  lateral: float
  speed: float
  source: str
  probability: float = 0.
  track_id: int = -1

  def valid(self):
    return (0.75 <= self.distance <= 120 and math.isfinite(self.lateral)
            and math.isfinite(self.speed) and 0 <= self.probability <= 1)


def _interpolate(line, distance):
  if len(line.x) and len(line.x) == len(line.y):
    y = float(np.interp(distance, line.x, line.y))
    if math.isfinite(y):
      return y
  return None


def classify(model, target: Target) -> str | None:
  # Model y increases to the right. Use the predicted path if either lane boundary is uncertain.
  x, y = target.distance, -target.lateral
  if len(model.laneLines) >= 3 and len(model.laneLineProbs) >= 3 and model.laneLineProbs[1] >= .25 and model.laneLineProbs[2] >= .25:
    left = _interpolate(model.laneLines[1], x)
    right = _interpolate(model.laneLines[2], x)
    if left is not None and right is not None and 2 <= right - left <= 5:
      if left - .25 <= y <= right + .25:
        return "EGO"
      if left - (right - left) <= y <= right + (right - left):
        return "LEFT" if y < left else "RIGHT"
      return None
  offset = y - (_interpolate(model.position, x) or 0.)
  if abs(offset) <= 1.2:
    return "EGO"
  if abs(offset) <= 5.25:
    return "LEFT" if offset < 0 else "RIGHT"
  return None


def radar_fault(errors) -> bool:
  return errors.canError or errors.radarFault or errors.wrongConfig or errors.radarUnavailableTemporary


def radar_healthy(tracks, radar_state) -> bool:
  return not ((tracks is not None and radar_fault(tracks.errors)) or
              (radar_state is not None and radar_fault(radar_state.radarErrors)))


def track_leads(model, tracks=None, radar_state=None, ego_speed=None) -> dict[str, Target]:
  camera = []
  if model.velocity.x and math.isfinite(model.velocity.x[0]):
    ego_speed = model.velocity.x[0]
  for lead in model.leadsV3:
    if lead.prob >= .35 and lead.x and lead.y and lead.v and ego_speed is not None:
      target = Target(model_distance(lead.x[0]), -lead.y[0], lead.v[0] - ego_speed, "CAMERA", lead.prob)
      if target.valid():
        camera.append(target)

  radar = []
  if not radar_healthy(tracks, radar_state):
    tracks = radar_state = None
  if tracks is not None:
    for point in tracks.points:
      target = Target(point.dRel, point.yRel, point.vRel, "RADAR", track_id=point.trackId)
      if target.valid():
        radar.append(target)

  # Assign each radar point at most once, even if multiple model predictions describe the same lead.
  matches = []
  for i, vision in enumerate(camera):
    lane = classify(model, vision)
    if lane is None:
      continue
    for j, point in enumerate(radar):
      dx, dy = abs(vision.distance - point.distance), abs(vision.lateral - point.lateral)
      dv = abs(vision.speed - point.speed)
      limit = max(5., vision.distance * .25)
      if dx <= limit and dy <= 1.5 and dv <= MAX_SPEED_DIFFERENCE and classify(model, point) == lane:
        matches.append((dx / limit + dy / 1.5 + dv / MAX_SPEED_DIFFERENCE, -vision.probability, i, j))
  used = set()
  for _, _, i, j in sorted(matches):
    if i not in used and radar[j].source == "RADAR":
      used.add(i)
      radar[j] = replace(radar[j], source="FUSED", probability=camera[i].probability)

  candidates = radar + [t for i, t in enumerate(camera) if i not in used]
  fallback = []
  if radar_state is not None:
    for lead in (radar_state.leadOne, radar_state.leadTwo):
      if not lead.present:
        continue
      source = "FUSED" if lead.radar and lead.modelProb > 0 else "RADAR" if lead.radar else "CAMERA"
      target = Target(lead.dRel, lead.yRel, lead.vRel, source, lead.modelProb, lead.radarTrackId if lead.radar else -1)
      if target.valid():
        fallback.append(target)

  # Prefer direct observations, then fill empty lanes using the same ranking.
  # A delayed radarState can place an already displayed track across a lane boundary.
  selected: dict[str, Target] = {}
  displayed_ids = set()
  priority = {"FUSED": 0, "CAMERA": 1, "RADAR": 2}
  for group in (candidates, fallback):
    for target in sorted(group, key=lambda t: (priority[t.source], t.distance)):
      if target.track_id in displayed_ids:
        continue
      lane = classify(model, target)
      if lane is not None and lane not in selected:
        selected[lane] = target
        if target.track_id >= 0:
          displayed_ids.add(target.track_id)
  return selected
