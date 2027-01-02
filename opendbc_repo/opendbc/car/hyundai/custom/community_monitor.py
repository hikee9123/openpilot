class CommunityMonitor:
  """그랜저 IG HEV 순정 SCC의 조향 상태와 차량 측 CAN 송신 결과를 감시한다."""

  def __init__(self):
    self.returned_counter: int | None = None
    self._returned_ns = 0
    self.counter_errors = 0
    self.camera_fault = False
    self.mdps_fault = False
    self.can_fault = False
    self.total_errors = 0
    self._bus_counts = None
    self._bus_ready = False

  @property
  def steer_fault(self):
    return self.camera_fault or self.mdps_fault

  @property
  def buttons_ready(self):
    return self._bus_ready and not self.can_fault and not self.steer_fault

  def observe(self, can_packets):
    # 0x80은 Panda가 차량 버스 0으로 송신을 완료한 프레임이다.
    # 순정 카메라 입력(2)과 거절된 송신(0xC0)은 다음 카운터의 근거가 아니다.
    if not can_packets:
      self.returned_counter = None
    for timestamp, frames in can_packets:
      if not 0 <= timestamp - self._returned_ns <= 30_000_000:
        self.returned_counter = None
      for address, data, src in frames:
        if src != 0x80 or address != 0x340 or len(data) != 8:
          continue
        if (sum(data[:6]) + data[7]) % 256 != data[6]:
          continue
        count = data[4] >> 4
        if self.returned_counter is not None and count != (self.returned_counter + 1) % 16:
          self.counter_errors += 1
        self.returned_counter = count
        self._returned_ns = timestamp

  def update_faults(self, camera_faults, mdps_faults):
    # 한 묶음 안에서 사라진 이상도 기록한다. MAIN 재조작으로 조향이 반복 진입하지 않도록 한다.
    self.camera_fault |= any(camera_faults)
    self.mdps_fault |= any(mdps_faults)

  def update_bus(self, bus):
    self._bus_ready = bus is not None
    if bus is None:
      return
    # 시작 전 누적치는 기준으로만 사용한다. 재설정이나 오류 증가 후에는 자동 버튼을 재시도하지 않는다.
    counts = (bus.totalErrorCnt, bus.totalTxLostCnt, bus.totalRxLostCnt, bus.busOffCnt, bus.canCoreResetCnt)
    self.can_fault |= bus.busOff or bus.errorPassive or bus.errorWarning or (self._bus_counts is not None and counts != self._bus_counts)
    self._bus_counts = counts
    self.total_errors = bus.totalErrorCnt
