import math


class GasSet5:
  """가속 중 5km/h 경계당 SET을 한 번 요청하고 SCC의 응답을 기다린다."""

  ACK_TIMEOUT_NS = 1_000_000_000
  SIGNAL_TIMEOUT_NS = 300_000_000

  def __init__(self):
    self.armed = False
    self.prev_gas = False
    self.last_speed = None
    self.pending = None
    self.failed = False

  def inhibit(self):
    # 페달 해제를 관측하기 전에는 재진입하지 않는다.
    self.armed = False
    self.prev_gas = True
    self.failed = True

  def update(self, *, gas, allowed, speed, vset, scc_timestamp, now_ns):
    if not gas:
      self.armed = True
      self.prev_gas = False
      self.last_speed = None
      self.pending = None
      self.failed = False
      return False

    if not self.prev_gas:
      self.prev_gas = True
      self.failed = not self.armed
      self.armed = False
      self.last_speed = speed if allowed else None
      if not allowed:
        self.failed = True
      return False

    if not allowed or not math.isfinite(speed) or not math.isfinite(vset):
      self.failed = True
    if self.failed:
      return False

    previous = self.last_speed
    self.last_speed = speed
    if self.pending is not None:
      sent_ns, old_vset, expected = self.pending
      if now_ns - sent_ns > self.ACK_TIMEOUT_NS:
        self.failed = True
      elif scc_timestamp > sent_ns and abs(vset - old_vset) >= 0.5:
        # 예상 방향이나 값과 다르면 이번 페달 입력에서는 재요청하지 않는다.
        if vset <= old_vset or abs(vset - expected) > 2.0:
          self.failed = True
        self.pending = None
      return False

    if previous is None or speed <= previous or not (30 <= vset < speed <= 180):
      return False
    threshold = math.ceil(previous / 5.0) * 5.0
    if speed > threshold:
      self.pending = (now_ns, vset, speed)
      return True
    return False
