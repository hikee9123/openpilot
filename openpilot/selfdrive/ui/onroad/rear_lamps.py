"""Experimental rear lamp cues from small patches of the narrow road image."""
from collections import deque
from dataclasses import dataclass
from enum import IntFlag
from itertools import pairwise
import math

import numpy as np

from openpilot.selfdrive.ui.onroad.lead_tracking import RADAR_TO_CAMERA, Target


class Lamps(IntFlag):
  NONE = 0
  BRAKE = 1
  LEFT = 2
  RIGHT = 4
  HAZARDS = LEFT | RIGHT


@dataclass(frozen=True)
class Reading:
  left_red: float
  right_red: float
  center_red: float
  amber: Lamps


# Vehicle-relative grid, in metres. Sample fixed-size patches independent of image resolution.
ACROSS = np.linspace(-1.1, 1.1, 56)
ABOVE = np.linspace(1.65, .35, 32)[:, None]


@dataclass(frozen=True)
class RoadImage:
  frame: object
  frame_id: int
  stamp: float
  projection: np.ndarray
  camera_height: float

  def project(self, target: Target, path):
    buf = self.frame
    distance = target.distance + RADAR_TO_CAMERA
    if (not 7 <= distance <= 50 or not .7 <= self.camera_height <= 2.4 or len(path.x) < 2 or len(path.x) != len(path.z)
        or not path.x[0] <= distance <= path.x[-1] or not all(math.isfinite(y) and x < y for x, y in pairwise(path.x))):
      return None
    ground = float(np.interp(distance, path.x, path.z)) + self.camera_height
    # Project the four corners of the rear face. Discard clipped vehicles and very small patches.
    corners = self.projection @ np.array([[distance] * 4, [-target.lateral + dx for dx in (-1.1, 1.1, -1.1, 1.1)],
                                          [ground - h for h in (1.65, 1.65, .35, .35)]])
    if not np.isfinite(corners).all() or corners[2].min() <= 0:
      return None
    x, y = corners[:2] / corners[2]
    if (x.min() < 0 or y.min() < 0 or x.max() >= buf.width - 1 or y.max() >= buf.height - 1
        or x[1] - x[0] < 54 or y[2] - y[0] < 30 or buf.stride < buf.width or buf.uv_offset < buf.stride * buf.height):
      return None
    return distance, ground, x, y

  def measure(self, target: Target, path) -> Reading | None:
    projection = self.project(target, path)
    if projection is None:
      return None
    distance, ground, _, _ = projection
    buf = self.frame
    # Use the full projective transform, including camera roll.
    xyz = (self.projection[:, 0, None, None] * distance + self.projection[:, 1, None, None] * (ACROSS - target.lateral)
           + self.projection[:, 2, None, None] * (ground - ABOVE))
    px, py = (xyz[:2] / xyz[2]).astype(np.int32)
    data = np.frombuffer(buf.data, dtype=np.uint8)
    uv = buf.uv_offset + (py // 2) * buf.stride + (px & ~1)
    if uv.max() + 1 >= len(data) or buf.frame_id != self.frame_id:
      return None
    lum = data[py * buf.stride + px].astype(np.float32)
    u, v = data[uv].astype(np.float32) - 128., data[uv + 1].astype(np.float32) - 128.
    if buf.frame_id != self.frame_id:
      return None
    return measure_colors(lum, u, v)


def measure_colors(lum, u, v):
  # Reject broad color patches (paint, signs) and isolated hot pixels. Require localized contrast.
  red = (v > 48) & (v > -u * 1.25) & (lum > 58)
  amber = (u < -38) & (v > 12) & (v < -u * .95) & (lum > 105)
  if (red | amber).mean() > .22:
    return None
  contrast = lum - np.median(lum)
  intensity = np.where(red & (contrast > 12), lum + v, 0.)
  values = []
  turn = Lamps.NONE
  for side, region in ((Lamps.LEFT, np.s_[9:, :20]), (Lamps.RIGHT, np.s_[9:, -20:]), (Lamps.NONE, np.s_[:16, 21:35])):
    patch = intensity[region].ravel()
    values.append(float(np.partition(patch, -5)[-5]))
    if side and 6 <= np.count_nonzero(amber[region] & (contrast[region] > 30)) <= 100:
      turn |= side
  return Reading(*values, turn)


class LampHistory:
  def __init__(self):
    self.samples: deque[tuple[float, Reading]] = deque(maxlen=40)
    self.braking = False
    self.red_since: float | None = None
    self.baseline = None

  def update(self, stamp, reading: Reading, slowing: bool) -> Lamps:
    if self.samples and not 0 < stamp - self.samples[-1][0] <= .21:
      self.samples.clear()
      self.red_since = self.baseline = None
      self.braking = False
    self.samples.append((stamp, reading))
    while stamp - self.samples[0][0] > 2.6:
      self.samples.popleft()

    # Establish a lower reference level before accepting a simultaneous red increase.
    if self.baseline is None and stamp - self.samples[0][0] >= .3:
      self.baseline = self.samples[0][1]
    base = self.baseline
    if base is not None:
      pair = (reading.left_red >= max(180, base.left_red + 45) and reading.right_red >= max(180, base.right_red + 45))
      high_mount = reading.center_red >= max(175, base.center_red + 45)
      if pair and (high_mount or slowing or self.braking):
        if self.red_since is None:
          self.red_since = stamp
        self.braking = stamp - self.red_since >= .18
      else:
        self.braking = False
        self.red_since = None
        self.baseline = reading

    result = Lamps.BRAKE if self.braking else Lamps.NONE
    # Two distinct amber pulses with a dark interval, on the same side(s).
    runs = []
    for t, sample in self.samples:
      if not runs or runs[-1][1] != sample.amber:
        runs.append((t, sample.amber))
    if runs and not runs[-1][1] and stamp - runs[-1][0] <= .48:
      runs.pop()
    if len(runs) >= 3:
      (first, side), (off, dark), (second, again) = runs[-3:]
      end = next((t for t, sample in self.samples if t > second and not sample.amber), stamp)
      if (side and side == again and not dark and .15 <= off - first <= .7 and .15 <= second - off <= .7
          and .42 <= second - first <= 1.15 and .1 <= end - second <= .7):
        result |= side
    return result
