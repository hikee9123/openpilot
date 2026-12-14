"""Associate AI vehicle boxes with a single continuously tracked rear face."""
from dataclasses import dataclass

from openpilot.selfdrive.ui.onroad.rear_lamps import Lamps


def assignments(tracks, image, path, predictions):
  stamp = predictions.captureMonoTime * 1e-9
  candidates = {}
  for lane, track in tracks.items():
    sample = min(track.history, key=lambda s: abs(s.stamp - stamp))
    if abs(sample.stamp - stamp) > .09 or stamp < track.history[0].stamp:
      continue
    projection = image.project(sample.target, path)
    if projection is None:
      continue
    _, _, x, y = projection
    cx, cy = x.mean() / image.frame.width, y.mean() / image.frame.height
    w, h = (x.max() - x.min()) / image.frame.width, (y.max() - y.min()) / image.frame.height
    for i, box in enumerate(predictions.boxes):
      if (.75 <= box.score <= 1 and 0 < box.x < 1 and 0 < box.y < 1 and .52*w <= box.width <= 1.55*w
          and .65*h <= box.height <= 2.1*h and abs(cx - box.x) < .32*w and abs(cy - box.y) < .48*h):
        candidates.setdefault(lane, []).append(i)
  # Reject both a shared detection and multiple detections on one projected target.
  used = [i for ids in candidates.values() for i in ids]
  return {lane: predictions.boxes[ids[0]].state for lane, ids in candidates.items() if len(ids) == 1 and used.count(ids[0]) == 1}


@dataclass
class Evidence:
  stamp: float = -1.
  frame: int = -1
  state: int | None = None
  count: int = 0

  def observe(self, stamp, frame, state):
    if stamp <= self.stamp or frame <= self.frame:
      return
    same = self.state == state and .12 <= stamp - self.stamp <= .55
    self.count = self.count + 1 if same else 1
    self.stamp, self.frame, self.state = stamp, frame, state

  def estimate(self, now, turn, track):
    if self.count < 2 or not 0 <= now - self.stamp < .5 or not track.lights.samples:
      return Lamps.NONE
    current = track.lights.samples[-1][1]
    if turn:
      side = {0: Lamps.RIGHT, 1: Lamps.LEFT}.get(self.state)
      if not side:
        return Lamps.NONE
      # Keep the existing two-pulse timing and hazard checks even when the AI is confident.
      if (track.lamps & Lamps.HAZARDS) == side:
        return side
    elif self.state == 1 and min(current.left_red, current.right_red) >= 180:
      return Lamps.BRAKE
    return Lamps.NONE
