class CommunityMonitor:
  """그랜저 IG HEV 순정 SCC의 조향 상태와 차량 측 CAN 송신 결과를 감시한다."""

  FRESH_NS = 30_000_000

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
    self._main_on = False
    self._main_off_ns: int | None = None
    self._main_pressed = False
    self._require_main_press = False
    self.release_pending = False
    self.entry_blocked = False
    self._mdps_idle_ns: int | None = None
    self._camera_idle_ns: int | None = None
    self._stock_frame: bytes | None = None
    self._stock_ns = 0
    self._stock_echo: int | None = None
    self.awaiting_sync = False
    self.handover_counter: int | None = None
    self.rejected_counter: int | None = None

  @property
  def inhibit_control(self):
    return self.release_pending or self.entry_blocked

  @property
  def steer_fault(self):
    return self.camera_fault or self.mdps_fault

  @property
  def buttons_ready(self):
    return self._bus_ready and not self.can_fault and not self.steer_fault and not self.inhibit_control

  def _fresh(self, now: int, timestamp: int | None) -> bool:
    return timestamp is not None and 0 <= now - timestamp <= self.FRESH_NS

  @staticmethod
  def _camera_idle(data: bytes) -> bool:
    # 조향 요청과 토크가 모두 해제되고 상태 15도 해소되어야 한다.
    return data[2] == 0 and (data[3] & 0x1F) == 4 and (data[0] & 0x3C) != 0x3C

  def _stock_idle(self, now: int) -> bool:
    return (self._bus_ready and not self.can_fault and self._fresh(now, self._main_off_ns) and
            self._fresh(now, self._mdps_idle_ns) and self._fresh(now, self._camera_idle_ns))

  def _observe_packet(self, timestamp, frames):
    was_on = self._main_on
    if not self._fresh(timestamp, self._returned_ns):
      self.returned_counter = None
      self._stock_echo = None
    if not self._fresh(timestamp, self._stock_ns):
      self._stock_frame = None
    previous_stock = self._stock_frame
    echo = None
    for address, data, src in frames:
      if src == 0 and address == 0x4F1 and len(data) == 4:
        # 버튼을 누르고 있는 동안 ON으로 바뀌어도 다시 OFF 요청으로 간주하지 않는다.
        pressed = bool(data[0] & 8)
        if was_on and pressed and not self._main_pressed:
          self.release_pending = True
        if not was_on and pressed and not self._main_pressed and not self.camera_fault:
          self._require_main_press = False
        self._main_pressed = pressed
      elif src == 0 and address == 0x420 and len(data) == 8:
        self._main_on = bool(data[0] & 1)
        self._main_off_ns = None if self._main_on else timestamp
      elif src == 0 and address == 0x251 and len(data) == 8:
        # MDPS12 체크섬, 조향 불가·작동·이상·실패 상태를 모두 확인한다.
        valid = (sum(data) - data[3]) % 256 == data[3]
        self._mdps_idle_ns = timestamp if valid and not (data[1] & 0xF0) else None
      elif address == 0x340 and len(data) == 8:
        valid = (sum(data[:6]) + data[7]) % 256 == data[6]
        count = data[4] >> 4
        if src == 2:
          self._camera_idle_ns = timestamp if valid and self._camera_idle(data) else None
          if not self._main_on:
            self._stock_frame = data if valid else None
            self._stock_ns = timestamp
        elif src == 0x80 and valid:
          if self.returned_counter is not None and count != (self.returned_counter + 1) % 16:
            self.counter_errors += 1
            self._stock_echo = None
          self.returned_counter = count
          self._returned_ns = timestamp
          echo = data
        elif src == 0xC0 and valid:
          self.rejected_counter = count

    if not self._main_on:
      # 순정 프레임 전달 자체는 지연하지 않는다.
      self.release_pending = self.entry_blocked = False
      self.handover_counter = None
      if was_on:
        self.awaiting_sync = True
        self._stock_echo = None
      # OFF 시 임의로 카운터를 건너뛰거나 순정 송신을 지연하지 않는다.
      # 카메라와 일치하는 연속 2건의 송신 완료를 확인한 뒤에만 재진입을 허용한다.
      if self.camera_fault and (not self._stock_idle(timestamp) or (echo is not None and not self._camera_idle(echo))):
        self._stock_echo = None
      elif self.awaiting_sync and echo is not None:
        if echo in (self._stock_frame, previous_stock):
          if self._stock_echo is not None and self.returned_counter == (self._stock_echo + 1) % 16:
            self.awaiting_sync = False
            self.camera_fault = False
          self._stock_echo = self.returned_counter
        else:
          self._stock_echo = None
    elif not was_on:
      idle = self._fresh(timestamp, self._camera_idle_ns) and self._fresh(timestamp, self._mdps_idle_ns)
      self.entry_blocked = self._require_main_press or self.awaiting_sync or not idle
      # ON 뒤에 수신된 카메라 프레임은 이미 Panda가 차단했을 수 있다.
      self.handover_counter = self.returned_counter
      if self.handover_counter is None and self._stock_frame is not None:
        self.handover_counter = self._stock_frame[4] >> 4

  def observe(self, can_packets):
    # 0x80은 Panda가 차량 버스 0으로 송신을 완료한 프레임이다.
    # 순정 카메라 입력(2)과 거절된 송신(0xC0)은 다음 카운터의 근거가 아니다.
    self.rejected_counter = None
    self.handover_counter = None
    if not can_packets:
      self.returned_counter = None
      self._stock_echo = None
    for timestamp, frames in can_packets:
      self._observe_packet(timestamp, frames)

  def update_faults(self, camera_faults, mdps_faults):
    # 카메라 이상은 즉시 차단하고 MAIN OFF에서 순정 복귀를 새로 확인한다.
    # 정상 비트 수신만으로 해제하지 않는다. MDPS 실패는 주행 내내 유지한다.
    if any(camera_faults):
      self.camera_fault = True
      self._require_main_press = True
      self.awaiting_sync = True
      self._stock_echo = None
      self._camera_idle_ns = self._mdps_idle_ns = self._main_off_ns = None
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
