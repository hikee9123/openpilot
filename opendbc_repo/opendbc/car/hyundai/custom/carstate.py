import copy
import math
import time

from opendbc.car import structs as car
from opendbc.custom import loger as trace1
from opendbc.car.hyundai.custom.speed_candidate import SpeedCandidate
from opendbc.car.hyundai.custom.tpms import tpms_values
from opendbc.car.common.conversions import Conversions as CV
from opendbc.car.hyundai.values import Buttons, HyundaiFlags


class CarStateCustom:
  # ----------------------------
  # Tunables / Guard constants
  # ----------------------------
  INIT_DELAY_FRAMES = 500           # 초기 5s 동안 강제 disengage
  SIGNAL_TIMEOUT_NS = 300_000_000
  RESUME_LONGPRESS_FRAMES = 55      # 버튼 길게 누름 임계
  TARGET_MIN_KPH = 30               # SCC 세트 최소 속도

  # ===== 튜닝 상수 =====
  LANE_PROB_TH      = 0.50          # 차선 인식 확률 임계값
  LANE_HOLD_TICKS   = 50            # 차선 가시 타이머 초기값
  WAIT_SYNC_TICKS   = 200           # 좌/우 깜빡이 동시 입력 시 대기

  # Curve penalty (kph)
  CURVE_Y_ABS_RANGE: tuple[float, float] = (10.0, 60.0)   # |y| 편차 맵 구간
  CURVE_PENALTY_RANGE: tuple[float, float] = (0.0, 10.0)  # 감속량 맵

  def __init__(self, CP, CS):
    self.CS = CS
    self.CP = CP

    from openpilot.cereal import log, messaging
    from openpilot.selfdrive.car.cruise import V_CRUISE_MAX

    self.max_cruise_kph = V_CRUISE_MAX

    services = ['uICustom'] if CP.flags & HyundaiFlags.CANFD else ['longitudinalPlan', 'modelV2', 'pandaStates', 'uICustom']
    self.sm = messaging.SubMaster(services, ignore_avg_freq=['uICustom'])
    self.cars = [str(CP.carFingerprint)] if CP.carFingerprint else []
    self.speed_candidate = SpeedCandidate()
    self.speed_candidate_kph = 0
    self.button_target_kph: float | None = None
    self.button_target_time_ns = 0
    self.button_target_following = False
    self.debug_command: tuple[bool, bool, bool, int, str] | None = None
    self.LaneChangeState = log.LaneChangeState

    # 상태/타이머
    self.frame = 0
    self.timer_init = self.INIT_DELAY_FRAMES

    # ACC/크루즈 상태
    self.acc_active = 0
    self.standstill_resume_sent = False
    self.oldCruiseStateEnabled = False
    self.controlsAllowed = 0

    # 버튼/세트 속도
    self.cruise_buttons_old = 0
    self.prev_cruise_btn = 0
    self.cruise_buttons_time = 0
    self._driver_max_kph: int | None = None
    self._speed_inputs_valid = False
    self._acc_started_ns = 0
    self._cancel_pending = False
    self._wait_button_release = True
    self.VSetDis = 0.0
    self.lead_distance = 0.0
    self.gapSet = 0
    self._cencel_button = True

    # 차량/주행 상태
    self.clu_Vanz = 0.0
    self.is_highway = False
    self.steeringAngle = 0.0
    self.modelxDistance = 0.0
    self.modelyDistance = 0.0
    self.model_v2 = None
    self.laneChangeState = self.LaneChangeState.off
    self.laneLineProbs = []
    self.brakePos = 0.0
    self.clu_Main = 0
    self.mainMode_ACC = False

    # 외부/플래너 파생
    self.speed_plan_kph = 0.0
    self.speed_plan_valid = False
    self.control_mode = 0
    self.Cruise_Limit_Status = 0  # 속도 제한(ISA/크루즈 제한) 기능의 활성/유효 여부. 0=비활성, 1=활성 같은 토글.
    self.Cruise_Limit_Target = 0  # 제한 속도 목표값(보통 km/h). 표지판 인식/맵 기반 제한 속도가 여기 들어올 수 있음.

    # 좌/우 차선변경 헬퍼(유지)
    self.leftLaneTime = self.LANE_HOLD_TICKS
    self.rightLaneTime = self.LANE_HOLD_TICKS
    self.lanechange_wait = 100

    self._reset_ui_settings()

  def _reset_ui_settings(self):
    self.cruise_settings_valid = False
    self.cruise_set_mode = 0
    self.cruiseGap = 0
    self.curveSpeedLimit = 70
    self.autoEngage = 30
    self.autoLaneChange = 0
    self.gas_set_5 = False
    self.menu_debug = 0

  def _current_cruise_button(self):
    buttons = self.CS.cruise_buttons
    return buttons[-1] if buttons else Buttons.NONE

  # ----------------------------
  # Misc
  # ----------------------------
  @staticmethod
  def _safe_vl_map(cp, msg: str):
    """메시지 맵 복사 (없을 경우 빈 dict)"""
    try:
      return cp.vl[msg]
    except Exception:
      return {}

  # ----------------------------
  # Helpers: CAN value access
  # ----------------------------
  @staticmethod
  def _vl(cp, msg: str, sig: str, default=0):
    """안전한 단일 신호 읽기"""
    try:
      return cp.vl[msg][sig]
    except Exception:
      return default

  @staticmethod
  def _vla(cp, msg: str, sig: str, default=0):
    """안전한 배열형 신호 읽기 (vl_all)"""
    try:
      return cp.vl_all[msg][sig]
    except Exception:
      return default

  @staticmethod
  def _finite_or(v, fb=0.0):
    try:
      return v if math.isfinite(v) else fb
    except Exception:
      return fb

  @staticmethod
  def curvature_to_steering_angle(curvature, wheelbase_m=2.7):
      """
      curvature : float, 모델 출력 desiredCurvature [1/m]
      wheelbase_m : 차량 휠베이스 [m] (기본값 2.7m 예시)

      return: steering angle [deg]
      """
      if not math.isfinite(curvature):
          return 0.0

      angle_rad = math.atan(wheelbase_m * curvature)
      angle_deg = math.degrees(angle_rad)
      angle_deg *= 16.0
      return angle_deg

  # ----------------------------
  # Model-based helpers
  # ----------------------------
  @staticmethod
  def _max_model_distance(model_v2):
    """modelV2 position의 마지막 포인트를 가져와 범위를 클램프"""
    if model_v2 is None or getattr(model_v2, "position", None) is None:
      return None, None

    xs = getattr(model_v2.position, "x", []) or []
    ys = getattr(model_v2.position, "y", []) or []

    last_x = xs[-1] if xs else None
    last_y = ys[-1] if ys else None

    x = min(max(float(last_x), 10.0), 500.0) if last_x is not None else None
    y = min(max(float(last_y), -60.0), 60.0) if last_y is not None else None
    return x, y

  # ----------------------------
  # Public-ish helpers
  # ----------------------------
  def _update_controls_allowed(self):
    """pandaStates 기반 제어 허용 플래그 업데이트"""
    self.controlsAllowed = 1 if any(ps.controlsAllowed for ps in self.sm['pandaStates']) else 0

  # ----------------------------
  # SubMaster ingestion
  # ----------------------------
  def _ui_settings_live(self) -> bool:
    return self.sm.valid['uICustom'] and 0 <= time.monotonic() - self.sm.recv_time['uICustom'] < 3.0

  def send_canfd_trace(self, ret):
    # CAN FD bypasses the classic CAN controller. Only forward explicit traces.
    self.sm.update(0)
    if self._ui_settings_live() and self.sm['uICustom'].userInterface.showDebugMessage == 1:
      trace1.write_to(ret.carSCustom)

  def _update_from_submaster(self):
    self.sm.update(0)

    speeds = self.sm['longitudinalPlan'].speeds
    self.speed_plan_valid = bool(len(speeds) and self.sm.all_checks(['longitudinalPlan']) and
                                 math.isfinite(speeds[-1]) and speeds[-1] > 0)
    self.speed_plan_kph = float(speeds[-1]) * CV.MS_TO_KPH if self.speed_plan_valid else 0.0

    # uICustom is an on-demand service. An old sample must not keep controls active.
    self.cruise_settings_valid = self._ui_settings_live()
    if not self.cruise_settings_valid:
      self._reset_ui_settings()
    elif self.sm.updated['uICustom']:
      msg = self.sm['uICustom']
      comm = msg.community
      self.cruise_set_mode = comm.cruiseMode if 0 <= comm.cruiseMode <= 15 else 0
      self.cruiseGap = comm.cruiseGap if 0 <= comm.cruiseGap <= 4 else 0
      self.curveSpeedLimit = comm.curveSpeedLimit if 30 <= comm.curveSpeedLimit <= 100 else 70
      self.autoEngage = comm.autoEngage if self.cruise_set_mode and 30 <= comm.autoEngage <= 100 else 30
      self.autoLaneChange = comm.autoLaneChange if comm.autoLaneChange in range(50, 501, 50) else 0
      self.gas_set_5 = bool(comm.gasSet5)
      self.menu_debug = msg.userInterface.showDebugMessage == 1

    # 모델 곡률/이격은 modelV2가 갱신된 주기에만 다시 계산합니다.
    if self.sm.updated.get("modelV2", False):
      mdl = self.sm['modelV2']
      self.model_v2 = mdl
      self.laneChangeState = getattr(mdl.meta, 'laneChangeState', None)
      self.laneLineProbs = list(getattr(mdl, 'laneLineProbs', []))

      try:
        desired_curv = float(mdl.action.desiredCurvature)
        if not math.isfinite(desired_curv):
          desired_curv = 0.0
      except Exception:
        desired_curv = 0.0

      # 곡률 → 조향각(도)
      wb = self._finite_or(getattr(self.CP, 'wheelbase', 2.7), 2.7)
      self.steeringAngle = self.curvature_to_steering_angle(desired_curv, wb)

      x_d, y_d = self._max_model_distance(mdl)
      # None 대비 기본값 0.0
      self.modelxDistance = x_d if x_d is not None else 0.0  # 앞차와의 거리
      self.modelyDistance = y_d if y_d is not None else 0.0  # 곡률

    if self.clu_Vanz > self.curveSpeedLimit:
      # 곡률 기반 속도 페널티(간단한 예: 곡률 y 편차 10~60 → 0~10 kph 감속)
      y_abs = abs(self.modelyDistance)
      x0, x1 = self.CURVE_Y_ABS_RANGE
      p0, p1 = self.CURVE_PENALTY_RANGE
      ratio = min(max((y_abs - x0) / (x1 - x0), 0.0), 1.0) if x1 > x0 else 0.0
      spd_penalty = p0 + (p1 - p0) * ratio
      self.speed_plan_kph = max(0.0, self.speed_plan_kph - spd_penalty)

  # ----------------------------
  # Longitudinal mode & cruise speed
  # ----------------------------
  def _update_longitudinal_mode_and_speed(self, ret, cp, cp_cruise):
    """OP Long on/off 분기 + cruiseState.speed 관리."""
    if self.CP.openpilotLongitudinalControl:
      # OP long ON: vehicle ACC signals are informational only
      self.mainMode_ACC = (self._vl(cp, "TCS13", "ACCEnable", 1) == 0)
      self.acc_active = (self._vl(cp, "TCS13", "ACC_REQ", 0) == 1)
      self.lead_distance = 0.0
      # ret.cruiseState.speed is managed by OP
    else:
      # Stock SCC path
      self.mainMode_ACC = (self._vl(cp_cruise, "SCC11", "MainMode_ACC", 0) == 1)
      self.acc_active = (self._vl(cp_cruise, "SCC12", "ACCMode", 0) != 0)
      self.lead_distance = self._vl(cp_cruise, "SCC11", "ACC_ObjDist", 0.0)
      self.gapSet = self._vl(cp_cruise, "SCC11", "TauGapSet", 0)
      self.VSetDis = self._vl(cp_cruise, "SCC11", "VSetDis", 0.0)  # kph

      self._update_driver_max(ret, cp, cp_cruise)
      if self.CS.is_metric and (self.cruise_set_mode or self._driver_max_kph is not None):
        ret.cruiseState.speed = (self.driver_max_speed_kph or 0) * CV.KPH_TO_MS
      elif not self.acc_active:
        ret.cruiseState.speed = 0.0

      # Only when stock main ACC is OFF, allow menu toggle via buttons
      if not self.mainMode_ACC:
        self._cruise_control_mode_toggle()

  def _cruise_control_mode_toggle(self):
    """RES/SET 버튼으로 메뉴 모드 토글(기존 로직 유지)"""
    cruise_buttons = getattr(self.CS, "prev_cruise_buttons", 0)
    if cruise_buttons == self.cruise_buttons_old:
      return

    self.cruise_buttons_old = cruise_buttons
    if cruise_buttons == Buttons.RES_ACCEL:
      self.control_mode += 1
    elif cruise_buttons == Buttons.SET_DECEL:
      self.control_mode -= 1

    if self.control_mode < 0 or self.control_mode > 5:
      self.control_mode = 0

  # ----------------------------
  # Cruise set-speed via buttons
  # ----------------------------
  @property
  def driver_max_speed_kph(self) -> int | None:
    return self._driver_max_kph if self._speed_inputs_valid else None

  def _reset_max_press(self, button=None):
    self.prev_cruise_btn = Buttons.NONE
    self.cruise_buttons_time = 0
    self._wait_button_release = button != Buttons.NONE

  def _update_driver_max(self, ret, cp, cp_cruise):
    """Capture the initial stock setting once. Only driver input can edit the active limit."""
    button = self._current_cruise_button()
    self._speed_inputs_valid = False
    if not self.acc_active or not self.mainMode_ACC or not ret.cruiseState.standstill:
      self.standstill_resume_sent = False
    if not self.acc_active or not self.mainMode_ACC:
      self._driver_max_kph = None
      self._acc_started_ns = 0
      self._cancel_pending = False
      self._reset_max_press()
      return
    if button == Buttons.CANCEL:
      self._cancel_pending = True
    if not self.CS.is_metric or (self.cruise_settings_valid and not self.cruise_set_mode):
      self._driver_max_kph = None
      self._reset_max_press()
      return
    if self._cancel_pending or (not self.cruise_settings_valid and self._driver_max_kph is None):
      self._reset_max_press()
      return

    now = time.monotonic_ns()
    try:
      vset_ns = cp_cruise.ts_nanos["SCC11"]["VSetDis"]
      active_ns = cp_cruise.ts_nanos["SCC12"]["ACCMode"]
      times = (cp.ts_nanos["CLU11"]["CF_Clu_CruiseSwState"], cp.ts_nanos["CLU11"]["CF_Clu_Vanz"], vset_ns, active_ns)
      fresh = all(t > 0 and 0 <= now - t <= self.SIGNAL_TIMEOUT_NS for t in times)
    except (AttributeError, KeyError, TypeError, AssertionError):
      fresh = False
    if not fresh or self._vl(cp_cruise, "SCC12", "ACCMode") not in (1, 2) or ret.accFaulted:
      self._reset_max_press()
      return
    if not self._acc_started_ns:
      self._acc_started_ns = active_ns
    if vset_ns < self._acc_started_ns or not self.TARGET_MIN_KPH <= self.VSetDis <= 210:
      self._reset_max_press()
      return

    self._speed_inputs_valid = True
    if not self.cruise_settings_valid:
      # Keep the last limit on screen, but ignore button presses until settings return.
      self._reset_max_press(button)
      return
    if self._driver_max_kph is None:
      self._driver_max_kph = min(int(self.VSetDis), self.max_cruise_kph)
      self._cencel_button = False
      self._wait_button_release = True

    # Engagement and resume buttons must be released before editing MAX.
    if (self._wait_button_release or self.clu_Main or ret.brakePressed or ret.regenBraking or
        ret.standstill or ret.cruiseState.standstill):
      self._reset_max_press(button)
      return

    previous = self.prev_cruise_btn
    self.prev_cruise_btn = button
    target = self._driver_max_kph
    if button in (Buttons.RES_ACCEL, Buttons.SET_DECEL):
      self.cruise_buttons_time = self.cruise_buttons_time + 1 if previous == button else 1
      if button == Buttons.SET_DECEL and previous == Buttons.NONE and ret.gasPressed:
        if self.TARGET_MIN_KPH <= self.clu_Vanz <= 210:
          target = int(self.clu_Vanz)
        self._reset_max_press(button)
      elif self.cruise_buttons_time % self.RESUME_LONGPRESS_FRAMES == 0:
        target = (target // 10 + 1) * 10 if button == Buttons.RES_ACCEL else (target - 1) // 10 * 10
      else:
        return
    else:
      short_press = button == Buttons.NONE and 0 < self.cruise_buttons_time < self.RESUME_LONGPRESS_FRAMES
      self.cruise_buttons_time = 0
      if not short_press:
        return
      target += 1 if previous == Buttons.RES_ACCEL else -1
    self._driver_max_kph = max(self.TARGET_MIN_KPH, min(target, self.max_cruise_kph))

  # ----------------------------
  # Engage management (LFA/ACC)
  # ----------------------------
  def lfa_engage(self, ret):
    self._update_controls_allowed()

    # 초기 쿨다운
    ret.carSCustom.mainEngageDelay = self.timer_init > 0
    if self.timer_init > 0:
      self.timer_init -= 1
      ret.cruiseState.enabled = False
      return

    # OP Long on이면 여기서 추가 처리 없음 (원 코드 의도 유지)
    if self.CP.openpilotLongitudinalControl:
      return

    # 안전 조건 불만족 시 타이머 재가동 & 이전 상태 해제
    unsafe = (
      ret.parkingBrake or
      ret.doorOpen or
      ret.seatbeltUnlatched or
      ret.gearShifter != car.CarState.GearShifter.drive
    )
    if unsafe:
      self.oldCruiseStateEnabled = False
      self.timer_init = self.INIT_DELAY_FRAMES  # 주석과 동작 일치
      return

    # 메인 ACC 사용불가 → 표시만 on
    if not ret.cruiseState.available:
      self.oldCruiseStateEnabled = True
      return

    # 이전에 enable 표시를 켰다면 유지
    if self.oldCruiseStateEnabled:
      ret.cruiseState.enabled = True

  # ----------------------------
  # Auto lane change
  # ----------------------------
  def _lane_visibility_bits(self, probs: list[float]) -> tuple[int, int]:
    """
    Returns (left_bits, right_bits).
    bit1: outer, bit2: inner (원 코드 호환을 위해 동일 비트 사용)
    """
    left_vis, right_vis = 0, 0
    if probs and len(probs) >= 4:
      p0, p1, p2, p3 = map(float, probs[:4])
      if p3 > self.LANE_PROB_TH:
        right_vis |= 2
      if p2 > self.LANE_PROB_TH:
        right_vis |= 1
      if p1 > self.LANE_PROB_TH:
        left_vis  |= 1
      if p0 > self.LANE_PROB_TH:
        left_vis  |= 2
    return left_vis, right_vis

  def _auto_lane_change(self, ret):
    if not self.autoLaneChange or not self.sm.all_checks(["modelV2"]):
      self.lanechange_wait = self.autoLaneChange
      self.leftLaneTime = self.rightLaneTime = 0
      return
    # ===== 차선 가시성 계산 =====
    left_vis, right_vis = self._lane_visibility_bits(self.laneLineProbs)

    # “안쪽” 차선이 보이면 타이머 리셋
    if (left_vis  & 2):
      self.leftLaneTime  = self.LANE_HOLD_TICKS
    if (right_vis & 2):
      self.rightLaneTime = self.LANE_HOLD_TICKS

    # ===== 타이머 갱신 =====
    self.lanechange_wait = max(0, self.lanechange_wait - 1)
    self.leftLaneTime    = max(0, self.leftLaneTime - 1)
    self.rightLaneTime   = max(0, self.rightLaneTime - 1)

    leftBlinker  = bool(getattr(ret, "leftBlinker", False))
    rightBlinker = bool(getattr(ret, "rightBlinker", False))

    # 안전한 토크 임계값
    steer_th = self.CS.params.STEER_THRESHOLD

    # ===== 상태 머신 =====
    if self.laneChangeState == self.LaneChangeState.off:
      # 양쪽 깜빡이 동시: 동기화 대기 진입
      if leftBlinker and rightBlinker:
        self.lanechange_wait = self.WAIT_SYNC_TICKS
        # 기존 코드 유지: 즉시 해제 (불필요하면 주석처리)
        ret.leftBlinker = False
        ret.rightBlinker = False
      # 최소 대기 보장
      elif self.lanechange_wait < self.autoLaneChange:
        self.lanechange_wait = self.autoLaneChange
      return

    if self.laneChangeState == self.LaneChangeState.preLaneChange:
      # 토크 가압 조건: 해당 방향 차선이 일정 시간 보였고(wait==0)
      if leftBlinker and self.leftLaneTime > 0 and self.lanechange_wait <= 0:
        ret.steeringTorque = steer_th
        ret.steeringPressed = True
      elif rightBlinker and self.rightLaneTime > 0 and self.lanechange_wait <= 0:
        ret.steeringTorque = -steer_th
        ret.steeringPressed = True
      return

    return

  # ----------------------------
  # Vehicle state aggregation
  # ----------------------------
  def _update_vehicle_general_states(self, ret, cp, cp_cam) -> None:
    self.brakePos   = float(self._vl(cp, "E_EMS11", "Brake_Pedal_Pos", 0.0))
    ret.deprecated.engineRpm = float(self._vl(cp, "E_EMS11", "N", 0.0)) # opkr
    self.Cruise_Limit_Status = int(self._vl(cp, "E_EMS11", "Cruise_Limit_Status", 0))
    self.Cruise_Limit_Target = int(self._vl(cp, "E_EMS11", "Cruise_Limit_Target", 0))
    self.is_highway = bool(self._vl(cp_cam, "LFAHDA_MFC", "HDA_Icon_State", 0))
    self.clu_Vanz   = float(self._vl(cp, "CLU11", "CF_Clu_Vanz", 0.0))  # kph
    self.clu_Main   = int(self._vl(cp, "CLU11", "CF_Clu_CruiseSwMain", 0))

  # ----------------------------
  # Debug / telemetry
  # ----------------------------
  def _printf_scc(self, ret, following):
    # card publishes carState before applying control. Consume the previous decision once.
    command = self.debug_command
    enabled, cancel, can_valid, button, state = command or (False, False, False, Buttons.NONE, "IDLE")
    maximum = self.driver_max_speed_kph
    data = ret.carSCustom
    if not self.cruise_set_mode:
      reason = "MODE_OFF"
    elif not self.CS.is_metric:
      reason = "NON_METRIC"
    elif cancel or self._cancel_pending:
      reason = "CANCEL"
    elif ret.brakePressed or ret.regenBraking:
      reason = "BRAKE"
    elif ret.gasPressed:
      reason = "GAS"
    elif self._current_cruise_button() or self.clu_Main:
      reason = "DRIVER_BTN"
    elif not self.acc_active or not ret.cruiseState.available:
      reason = "SCC_OFF"
    elif ret.cruiseState.standstill:
      reason = "SCC_STOP"
    elif ret.standstill:
      reason = "STOP"
    elif command is None:
      reason = "NO_CONTROL"
    elif not enabled:
      reason = "OP_OFF"
    elif not can_valid or ret.accFaulted or maximum is None:
      reason = "NO_SPEED"
    elif not self.controlsAllowed:
      reason = "PANDA_BLOCK"
    elif following and not self.speed_plan_valid:
      reason = "NO_PLAN"
    elif state == "COOLDOWN":
      reason = "COOLDOWN"
    elif self.VSetDis > maximum:
      reason = "OVER_MAX"
    elif not following:
      reason = "GAP_MISMATCH"
    else:
      reason = "OK"

    active = reason in ("OK", "OVER_MAX", "GAP_MISMATCH")
    target = data.buttonTargetKph if data.buttonTargetValid and active else None
    if not active:
      state = "STANDSTILL" if reason == "SCC_STOP" else "IDLE"
      if not ((reason == "CANCEL" and button == Buttons.CANCEL) or (reason == "SCC_STOP" and button == Buttons.RES_ACCEL)):
        button = Buttons.NONE
    name = {Buttons.RES_ACCEL: "RES+", Buttons.SET_DECEL: "SET-", Buttons.CANCEL: "CANCEL"}.get(button, "NONE")
    scc = f"{self.VSetDis:.0f}" if self.acc_active and self.CS.is_metric and self.TARGET_MIN_KPH <= self.VSetDis <= 210 else "--"
    car = self.clu_Vanz * (1.0 if self.CS.is_metric else CV.MPH_TO_KPH)
    mpc = f"{self.speed_plan_kph:.1f}" if self.speed_plan_valid else "--"
    ai = self.sm["modelV2"].action.desiredAcceleration
    accel = self.sm["longitudinalPlan"].aTarget
    ai_text = f"{ai:.2f}" if self.sm.all_checks(["modelV2"]) and math.isfinite(ai) else "--"
    accel_text = f"{accel:.2f}" if self.sm.all_checks(["longitudinalPlan"]) and math.isfinite(accel) else "--"

    trace1.printf1(f"MAX:{maximum if maximum is not None else '--'} SCC:{scc} CAR:{car:.0f}", default_for=data)
    trace1.printf2(f"MPC:{mpc} GAP:{self.cruiseGap}/{data.gapSet}", default_for=data)
    trace1.printf3(f"AI:{ai_text} aT:{accel_text}", default_for=data)
    trace1.printf4(f"TGT:{target:.1f} ERR:{target - self.VSetDis:+.1f}" if target is not None else "TGT:-- ERR:--", default_for=data)
    trace1.printf5(f"BTN:{name} STATE:{state}", default_for=data)
    trace1.printf6(f"OP:{int(enabled)} SCC:{int(self.acc_active)} CA:{self.controlsAllowed} {reason}", default_for=data)

  def _send_debug(self, ret, cp):

    carSCustom = ret.carSCustom
    carSCustom.supportedCars = self.cars
    carSCustom.breakPos = float(self.brakePos)
    carSCustom.leadDistance = float(self.lead_distance)
    carSCustom.gapSet = int(self.gapSet)
    carSCustom.speedCandidateKph = self.speed_candidate_kph
    target = getattr(self, 'button_target_kph', None)
    age = time.monotonic_ns() - getattr(self, 'button_target_time_ns', 0)
    following = getattr(self, 'cruiseGap', 0) > 0 and self.cruiseGap == self.gapSet
    valid_target = (target is not None and math.isfinite(target) and 30 <= target <= 210 and
                    0 <= age <= 200_000_000 and self.acc_active and self.cruise_set_mode != 0 and
                    getattr(self, 'button_target_following', False) == following and
                    (not following or self.speed_plan_valid) and
                    not ret.brakePressed and not ret.regenBraking and not ret.gasPressed and
                    self._current_cruise_button() == Buttons.NONE and not self.clu_Main)
    carSCustom.buttonTargetValid = valid_target
    carSCustom.buttonTargetKph = float(target) if valid_target else 0.0
    carSCustom.electGearStep = int(self._vl(cp, "ELECT_GEAR", "Elect_Gear_Step", 0))

    # 단위가 확인되기 전에는 원시값으로 전달하며 0은 표시 불가를 뜻한다.
    carSCustom.tpms.fl, carSCustom.tpms.fr, carSCustom.tpms.rl, carSCustom.tpms.rr = tpms_values(cp, time.monotonic_ns())

    cruise_buttons = self._current_cruise_button()
    if cruise_buttons in (Buttons.CANCEL, Buttons.RES_ACCEL, Buttons.SET_DECEL):
      carSCustom.touched += 1
      if cruise_buttons == Buttons.CANCEL:
        self._cencel_button = True
    elif self.acc_active and ret.gasPressed:
      carSCustom.touched += 1

    if self.menu_debug and not self.CP.openpilotLongitudinalControl:
      self._printf_scc(ret, following)
    elif self.menu_debug:
      ignition = self._vl(cp, "E_EMS11", "IG_Reactive_Stat", 0)
      limit = self._vl(cp, "E_EMS11", "Cruise_Limit_Target", 0)
      trace1.write_to(carSCustom, (
        f"MD={self.control_mode} CA={self.controlsAllowed} CB={int(self._cencel_button)}",
        f"SA={self.steeringAngle:.2f} ACC={int(self.mainMode_ACC)}",
        f"IG={ignition:.0f} CL={limit:.0f}",
      ))

  # ----------------------------
  # Update (entry point from CarState)
  # ----------------------------
  def update(self, ret, CS, cp, cp_cruise, cp_cam):
    self._update_vehicle_general_states(ret, cp, cp_cam)
    # SubMaster는 여기서만 업데이트
    self._update_from_submaster()

    # Longitudinal split (OP long on/off)
    self._update_longitudinal_mode_and_speed(ret, cp, cp_cruise)

    # 원본 프레임 보관
    self.lfahda = copy.copy(self._safe_vl_map(cp_cam, "LFAHDA_MFC"))
    self.mdps12 = copy.copy(self._safe_vl_map(cp, "MDPS12"))

    self.speed_candidate_kph = self.speed_candidate.update(
      ret.gasPressed, ret.brakePressed, ret.regenBraking, cp, cp_cruise, time.monotonic_ns(),
      blocked=self._current_cruise_button() != Buttons.NONE or bool(self.clu_Main))

    # LFA/Engage 관리
    self.lfa_engage(ret)
    self._auto_lane_change(ret)

    # 디버그 전송
    self._send_debug(ret, cp)
    self.debug_command = None
