"""OpenLenda image preparation and conservative signal selection for the dashboard."""
from dataclasses import dataclass
from enum import IntEnum

import numpy as np


class Light(IntEnum):
  UNKNOWN = 0
  RED = 1
  GREEN = 2
  YELLOW = 3
  LEFT = 4


SIZE = 416
STRIDES = (8, 16, 32)
GRID = np.concatenate([np.indices((SIZE // s, SIZE // s))[::-1].reshape(2, -1).T for s in STRIDES])
SCALE = np.concatenate([np.full(((SIZE // s) ** 2, 1), s) for s in STRIDES])


def prepare(buf, size=SIZE):
  """Sample the padded NV12 planes directly into a top-left letterboxed BGR tensor."""
  scale = size / max(buf.width, buf.height)
  w, h = int(buf.width * scale), int(buf.height * scale)
  x = ((np.arange(w) + .5) * buf.width / w).astype(int)
  y = ((np.arange(h) + .5) * buf.height / h).astype(int)[:, None]
  data = np.frombuffer(buf.data, dtype=np.uint8)
  lum = data[y * buf.stride + x].astype(np.float32)
  uv = buf.uv_offset + y // 2 * buf.stride + (x & ~1)
  u = data[uv].astype(np.float32) - 128
  v = data[uv + 1].astype(np.float32) - 128
  result = np.full((1, 3, size, size), 114, dtype=np.float32)
  result[0, :, :h, :w] = np.clip([lum + 2.03211*u, lum - .39465*u - .58060*v, lum + 1.13983*v], 0, 255)
  return result


@dataclass(frozen=True)
class Detection:
  light: Light
  score: float
  x: float
  y: float
  width: float
  height: float

  def matches(self, other):
    return (abs(self.x - other.x) <= max(.006, self.width * .35) and abs(self.y - other.y) <= max(.006, self.height * .5)
            and .65 <= other.width / self.width <= 1.55 and .65 <= other.height / self.height <= 1.55)


def detect(raw, width, height, horizon):
  """Decode raw YOLOX heads. Reject competing signals instead of picking the brightest light."""
  if raw.shape != (len(GRID), 13) or not np.isfinite(raw).all() or not np.isfinite(horizon).all():
    return None
  hx, hy = horizon
  if not (.3 < hx < .7 and .25 < hy < .8):
    return None
  scores = raw[:, 4:5] * raw[:, 5:]
  ids = np.flatnonzero(scores.max(axis=1) >= .35)
  if len(ids) > 128:
    return None
  dims = np.array([width, height]) * (SIZE / max(width, height))
  centers = (raw[ids, :2] + GRID[ids]) * SCALE[ids] / dims
  sizes = np.exp(raw[ids, 2:4].clip(-10, 10)) * SCALE[ids] / dims
  best = None
  for j in np.argsort(-scores[ids].max(axis=1)):
    x, y = centers[j]
    w, h = sizes[j]
    if not (abs(x - hx) < .28 and 0 < y < hy):
      continue
    # Only horizontal overhead lights. Nearby side lights, even if less confident, veto a change.
    if not (.018 <= w <= .24 and .008 <= h <= .18 and 1.45 < w*width/(h*height) < 5.5):
      return None
    if abs(x - hx) > .105 or y < h/2 or y + h/2 > hy - .02:
      return None
    # OpenLenda classes can overlap: red + left is a protected arrow, never through green.
    red, green, yellow, empty, straight, left, right, other = scores[ids[j]]
    if max(empty, straight, right, other) >= .3 or sum(s >= .3 for s in (red, green, yellow)) > 1:
      return None
    if left >= .3:
      if green >= .3 or yellow >= .3:
        return None
      light, score = Light.LEFT, left
    else:
      light, score = Light(1 + int(np.argmax([red, green, yellow]))), max(red, green, yellow)
    candidate = Detection(light, float(score), float(x), float(y), float(w), float(h))
    if best is None:
      best = candidate
    elif best.light != light or not best.matches(candidate):
      return None
  return best if best is not None and best.score >= .75 else None


class SignalTracker:
  """All times refer to camera frames, never the number of times a message was polled."""
  def __init__(self):
    self.anchor: Detection | None = None
    self.last = 0.
    self.color = Light.UNKNOWN
    self.since = 0.
    self.red_since = 0.

  def update(self, obs: Detection | None, stamp: float):
    previous = self.last
    if obs is None or not 0 < stamp - self.last <= .45 or self.anchor is None or not self.anchor.matches(obs):
      self.anchor = obs
      self.red_since = 0.
      self.color = Light.UNKNOWN
    self.last = stamp
    if obs is None:
      return None
    if self.color != obs.light:
      if self.color != Light.RED or obs.light not in (Light.GREEN, Light.LEFT) or previous - self.since < 2.:
        self.red_since = 0.
      else:
        self.red_since = self.since
      self.color, self.since = obs.light, stamp
    if stamp - self.since < .35:
      return None
    return obs

  def changed(self):
    return self.red_since > 0 and 1. <= self.last - self.since < 1.6
