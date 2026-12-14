"""Frame freshness for the two C3X road views, independent of camera state messages."""
import math

from openpilot.cereal import log

FRAME_TIMEOUT = .25
CONNECT_RETRY = .5


def prefer_wide(longitudinal: bool, speed: float, previous: bool) -> bool:
  return longitudinal and (speed < 5. or (previous and speed <= 10.))


def select_wide(narrow, wide, preferred: bool) -> bool:
  return wide is not None and (preferred or narrow is None)


def projection_ready(calibration, wide: bool) -> bool:
  if calibration is None or calibration.calStatus != log.ExtrinsicsCalibration.Status.calibrated:
    return False
  angles = calibration.rpyCalib
  if len(angles) != 3 or not all(map(math.isfinite, angles)):
    return False
  if calibration.height and not math.isfinite(calibration.height[0]):
    return False
  return not wide or (len(calibration.wideFromDeviceEuler) == 3 and all(map(math.isfinite, calibration.wideFromDeviceEuler)))


class RoadFeed:
  def __init__(self):
    self._retry_at = 0.
    self._last_key = None
    self.clear()

  def clear(self):
    self.frame = None
    self.updated = False
    self._received_at = 0.

  def _advance(self, client):
    # SOF is monotonic across camera restarts, even when frame IDs restart at zero.
    key = (client.timestamp_sof, client.frame_id)
    if self._last_key is not None and key <= self._last_key:
      return False
    self._last_key = key
    return True

  def discard(self, client):
    self.clear()
    if client.is_connected() and client.recv(timeout_ms=0) is not None:
      self._advance(client)

  def poll(self, client, now):
    self.updated = False
    if not client.is_connected():
      self.clear()
      if now < self._retry_at:
        return None
      self._retry_at = now + CONNECT_RETRY
      if not client.connect(False) or not client.num_buffers:
        return None

    buffer = client.recv(timeout_ms=0)
    if not client.is_connected():
      self.clear()
      return None
    if buffer is not None and self._advance(client):
      self.frame = buffer
      self.updated = True
      self._received_at = now

    # Keep the key on expiry so repeated packets cannot revive a frozen picture.
    if now - self._received_at >= FRAME_TIMEOUT:
      self.frame = None
    return self.frame
