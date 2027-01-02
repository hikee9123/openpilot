import copy
import math
import time
from dataclasses import replace
import numpy as np
import opendbc.custom.loger as trace1
import openpilot.cereal.messaging as messaging

from typing import  List, Tuple
from opendbc.car import structs as car
from openpilot.cereal import log
from opendbc.car.common.conversions import Conversions as CV
from opendbc.car.hyundai.values import CAR, Buttons
from opendbc.car.hyundai.custom.community_monitor import CommunityMonitor
from opendbc.car.hyundai.custom.cruisebuttonctrl import ACK_TIMEOUT_NS, AI_DECEL_DEADBAND, FEEDBACK_MAX_AGE_NS, following_target_kph
from opendbc.car.hyundai.custom.tpms import tpms_values
from opendbc.car.hyundai.custom.speed_candidate import SpeedCandidate
from opendbc.custom.params_json import read_json_file
from openpilot.common.params import Params
from openpilot.selfdrive.car.cruise import V_CRUISE_MAX

LaneChangeState = log.LaneChangeState


class CarStateCustom:
  # ----------------------------
  # Tunables / Guard constants
  # ----------------------------
  INIT_DELAY_FRAMES = 500           # 초기 5s 동안 강제 disengage
  RESUME_LONGPRESS_FRAMES = 55      # 버튼 길게 누름 임계
  SIGNAL_TIMEOUT_NS = 300_000_000
  PLAN_TIMEOUT_NS = 200_000_000  # four model periods
  TARGET_MIN_KPH = 30               # SCC 세트 최소 속도
  PRESET_EDIT_BELOW_KPH = 30
  SHADOW_HORIZON_S = 1.0
  SHADOW_ACCEL_DEADBAND = 0.05      # m/s², comparison only

  # ===== 튜닝 상수 =====
  LANE_PROB_TH      = 0.50          # 차선 인식 확률 임계값
  LANE_HOLD_TICKS   = 50            # 차선 가시 타이머 초기값
  WAIT_SYNC_TICKS   = 200           # 좌/우 깜빡이 동시 입력 시 대기

  # Curve penalty (kph)
  CURVE_Y_ABS_RANGE: Tuple[float, float] = (10.0, 60.0)   # |y| 편차 맵 구간
  CURVE_PENALTY_RANGE: Tuple[float, float] = (0.0, 10.0)  # 감속량 맵




  def __init__(self, CP, CS):
    self.CS = CS
    self.CP = CP
    self.monitor = CommunityMonitor()

    # Messaging / Params
    self.sm = messaging.SubMaster(
      ['longitudinalPlan', 'modelV2', 'pandaStates', 'uICustom'],
      ignore_avg_freq=['uICustom']
    )
    self.params = Params()

    # 상태/타이머
    self.frame = 0
    self.timer_init = self.INIT_DELAY_FRAMES


    # ACC/크루즈 상태
    self.acc_active = 0
    self.oldCruiseStateEnabled = False
    self.controlsAllowed = 0

    # 버튼/세트 속도
    self.cruise_buttons_old = 0
    self.prev_cruise_btn = 0
    self.cruise_buttons_time = 0
    self._driver_max_kph: int | None = None
    self.clear_max_preset()
    self._acc_started_ns = 0
    self._cancel_pending = False
    self._wait_button_release = True
    self.speed_inputs_valid = False
    self.cruise_settings_valid = False
    self.scc_vset_ns = 0
    self.scc_no_message = False
    self.scc_button_failed = False
    self.pending_speed_press = None  # SET retries have their own counter, independent of RES feedback.
    self.pending_res = None
    self.standstill_resume_sent = False
    self.plan_accel_allowed = False
    self.ai_accel = 0.0
    self.VSetDis = 0.0
    self.lead_distance = 0.0
    self.gapSet = 0
    self.speed_candidate = SpeedCandidate()
    self.speed_candidate_kph = 0
    self.button_target_kph = None
    self.button_target_time_ns = 0
    self.button_target_following = False
    self.gas_set_5 = False
    self.gas_set_cp = None
    self.gas_set_cp_cruise = None
    self._cencel_button = True

    # 차량/주행 상태
    self.clu_Vanz = 0.0
    self.is_highway = False
    self.steeringAngle = 0.0
    self.modelxDistance = 0.0
    self.modelyDistance = 0.0
    self.model_v2 = None
    self.brakePos = 0.0
    self.clu_Main = 0
    self.mainMode_ACC = False


    # 외부/플래너 파생
    self.speed_plan_kph = 0.0
    self.speed_plan_valid = False
    self.cruise_set_mode = 0
    self.cruiseGap = 0
    self.control_mode = 0
    self.Cruise_Limit_Status = 0  # 속도 제한(ISA/크루즈 제한) 기능의 활성/유효 여부. 0=비활성, 1=활성 같은 토글.
    self.Cruise_Limit_Target = 0  # 제한 속도 목표값(보통 km/h). 표지판 인식/맵 기반 제한 속도가 여기 들어올 수 있음.


    # 좌/우 차선변경 헬퍼(유지)
    self.leftLaneTime = self.LANE_HOLD_TICKS
    self.rightLaneTime = self.LANE_HOLD_TICKS
    self.lanechange_wait = 100


    # Custom menu (robust defaults)
    self.autoLaneChange, self.menu_debug, self.curveSpeedLimit, self.autoEngage = self._load_custom_params()



    # 지원 차량 목록
    self.cars = self._get_supported_cars(CP)


  # ----------------------------
  # Config / Params
  # ----------------------------
  def _load_custom_params(self) -> Tuple[int, int, float, int]:
    """Safely load custom menu params with robust fallbacks."""
    try:
      m_jsonobj = read_json_file("CustomParam")
      autoLaneChange = int(m_jsonobj.get("ParamAutoLaneChange", 0))
      menu_debug = int(m_jsonobj.get("ShowDebugMessage", m_jsonobj.get("ParamDebug", 0)))
      curveSpeedLimit = float(m_jsonobj.get("ParamCurveSpeedLimit", 40))
      autoEngage = int(m_jsonobj.get("ParamAutoEngage", 0))
      return autoLaneChange, menu_debug, curveSpeedLimit, autoEngage
    except Exception:
      return 0, 0, 40.0, 0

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

    x = float(np.clip(last_x, 10, 500)) if last_x is not None else None
    y = float(np.clip(last_y, -60, 60)) if last_y is not None else None
    return x, y

  # ----------------------------
  # Public-ish helpers
  # ----------------------------
  def _get_supported_cars(self, CP):
    cars = []
    for _, member in CAR.__members__.items():
      cars.append(member.value)
    return cars


  def _update_controls_allowed(self):
    """pandaStates 기반 제어 허용 플래그 업데이트"""
    pandas = self.sm['pandaStates'] if self.sm.all_checks(['pandaStates']) else []
    self.controlsAllowed = int(any(ps.controlsAllowed for ps in pandas))
    self.monitor.update_bus(pandas[0].canState0 if len(pandas) else None)

  def _current_cruise_button(self):
    # 현재 차량 상태는 버튼 입력을 deque에 보관한다.
    buttons = getattr(self.CS, "cruise_buttons", ())
    return buttons[-1] if buttons else Buttons.NONE


  # ----------------------------
  # SubMaster ingestion
  # ----------------------------
  def _update_from_submaster(self):
    """SubMaster에서 보조 신호 갱신. sm.update(0)는 여기서만 호출합니다."""
    self.sm.update(0)

    # Planner 기반 속도 (kph)
    plan = self.sm['longitudinalPlan']
    speeds = plan.speeds
    mdl = self.sm['modelV2']
    now = time.monotonic_ns()
    live = self.sm.all_checks(['longitudinalPlan', 'modelV2'])
    # Check the model used for the plan as well as the latest independent AI action.
    self.speed_plan_valid = bool(live and len(speeds) and math.isfinite(speeds[-1]) and speeds[-1] > 0 and
                                 all(0 <= now - ts <= self.PLAN_TIMEOUT_NS for ts in
                                     (plan.modelMonoTime, self.sm.logMonoTime['longitudinalPlan'], self.sm.logMonoTime['modelV2'])) and
                                 math.isfinite(plan.aTarget) and math.isfinite(mdl.action.desiredAcceleration) and
                                 not plan.shouldStop and not mdl.action.shouldStop)
    self.ai_accel = float(mdl.action.desiredAcceleration) if self.speed_plan_valid else 0.0
    self.plan_accel_allowed = bool(self.speed_plan_valid and plan.aTarget >= 0 and self.ai_accel >= -AI_DECEL_DEADBAND)
    self.speed_plan_kph = float(speeds[-1]) * CV.MS_TO_KPH if self.speed_plan_valid else 0.0

    # UI Custom
    if self.sm.updated.get("uICustom", False) and self.sm.valid['uICustom']:
      ui_comm = self.sm['uICustom'].community
      self.menu_debug = int(self.sm['uICustom'].userInterface.showDebugMessage)
      cm = int(getattr(ui_comm, 'cruiseMode', self.cruise_set_mode))
      cg = int(getattr(ui_comm, 'cruiseGap', self.cruiseGap))
      csl = float(getattr(ui_comm, 'curveSpeedLimit', self.curveSpeedLimit))
      ae = int(getattr(ui_comm, 'autoEngage', self.autoEngage))
      alc = int(getattr(ui_comm, 'autoLaneChange', self.autoLaneChange))
      self.gas_set_5 = bool(getattr(ui_comm, 'gasSet5', False))
      if self.cruise_set_mode != cm: self.cruise_set_mode = cm
      if self.cruiseGap != cg:       self.cruiseGap = cg
      if getattr(self, 'curveSpeedLimit', None) != csl: self.curveSpeedLimit = csl
      if getattr(self, 'autoEngage', None) != ae: self.autoEngage = ae
      if getattr(self, 'autoLaneChange', None) != alc: self.autoLaneChange = alc

    # 설정 송신이 끊기면 기존 자동 제어 설정을 계속 사용하지 않는다.
    self.cruise_settings_valid = self.sm.valid['uICustom'] and 0 <= time.monotonic() - self.sm.recv_time['uICustom'] <= 3.0
    if not self.cruise_settings_valid:
      self.cruise_set_mode = 0
      self.autoEngage = 30
      self.autoLaneChange = 0
      self.gas_set_5 = False


    # 모델 곡률/이격
    self.model_v2 = mdl
    self.laneChangeState = getattr(mdl.meta, 'laneChangeState', None)
    self.laneLineProbs = list(getattr(mdl, 'laneLineProbs', []))

    try:
      desired_curv = float(mdl.action.desiredCurvature)
      if not math.isfinite(desired_curv): desired_curv = 0.0
    except Exception:
      desired_curv = 0.0

    # 곡률 → 조향각(도)
    wb = self._finite_or(getattr(self.CP, 'wheelbase', 2.7), 2.7)
    self.steeringAngle = self.curvature_to_steering_angle( desired_curv, wb )

    x_d, y_d = self._max_model_distance(mdl)
    # None 대비 기본값 0.0
    self.modelxDistance = x_d if x_d is not None else 0.0  # 앞차와의 거리
    self.modelyDistance = y_d if y_d is not None else 0.0  # 곡률

    if self.clu_Vanz > self.curveSpeedLimit:
      # 곡률 기반 속도 페널티(간단한 예: 곡률 y 편차 10~60 → 0~10 kph 감속)
      y_abs = abs(self.modelyDistance)
      xp = list(self.CURVE_Y_ABS_RANGE)
      fp = list(self.CURVE_PENALTY_RANGE)
      spd_penalty = float(np.interp(y_abs, xp, fp, left=fp[0], right=fp[1]))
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
      self.acc_active = self._vl(cp_cruise, "SCC12", "ACCMode", 0) in (1, 2)
      self.lead_distance = self._vl(cp_cruise, "SCC11", "ACC_ObjDist", 0.0)
      self.gapSet = self._vl(cp_cruise, "SCC11", "TauGapSet", 0)
      self.VSetDis = self._vl(cp_cruise, "SCC11", "VSetDis", 0.0)  # kph

      self._update_driver_max(ret, cp, cp_cruise)
      # Preserve the original stock speed and unit conversion outside custom control.
      if self.cruise_set_mode and self.CS.is_metric:
        ret.cruiseState.speed = (self.driver_max_speed_kph or 0) * CV.KPH_TO_MS

      # Only when stock main ACC is OFF, allow menu toggle via buttons
      if not self.mainMode_ACC:
        self._cruise_control_mode_toggle()

  def _cruise_control_mode_toggle(self):
    """RES/SET 버튼으로 메뉴 모드 토글(기존 로직 유지)"""
    cruise_buttons = self._current_cruise_button()
    if cruise_buttons == self.cruise_buttons_old:
      return


    self.cruise_buttons_old = cruise_buttons
    if cruise_buttons == Buttons.RES_ACCEL:
      self.control_mode +=   1
    elif cruise_buttons == Buttons.SET_DECEL:
      self.control_mode -=  1

    if self.control_mode < 0 or self.control_mode > 5:
      self.control_mode = 0


  # ----------------------------
  # Cruise set-speed via buttons
  # ----------------------------
  @property
  def driver_max_speed_kph(self) -> int | None:
    return self._driver_max_kph if self.speed_inputs_valid else None

  def clear_max_preset(self):
    self.preset_max_kph: int | None = None
    self.preset_editing = False
    self._preset_ready = False
    self._preset_request_ns = 0

  def _reset_max_press(self, button=None):
    # A transition or missing sample cannot complete a press. Require neutral first.
    self.prev_cruise_btn = Buttons.NONE
    self.cruise_buttons_time = 0
    self._wait_button_release = button != Buttons.NONE

  def _update_preset(self, ret, button, button_ns, active_ns):
    # An edit below 30, even one held across the threshold, is never an engage request.
    low_speed = self.clu_Vanz < self.PRESET_EDIT_BELOW_KPH
    self.preset_editing = False
    if not self.acc_active and low_speed:
      self._preset_ready = button == Buttons.NONE and not self.clu_Main
      self._preset_request_ns = 0
      if self._wait_button_release or self.clu_Main:
        self._reset_max_press(button)
        return
      self.preset_editing = button in (Buttons.RES_ACCEL, Buttons.SET_DECEL)
      step = self._step_max(self.preset_max_kph or self.TARGET_MIN_KPH, button)
      if step is not None:
        self.preset_max_kph = step
      return

    # Above the threshold require a new physical press after neutral, followed
    # promptly by SCC12 activation. Wait for this session's SCC11 before use.
    blocked = low_speed or self.clu_Main or ret.brakePressed or ret.regenBraking or not self.controlsAllowed
    if blocked or button not in (Buttons.NONE, Buttons.RES_ACCEL, Buttons.SET_DECEL):
      self._preset_request_ns = 0
    elif self._preset_ready and button in (Buttons.RES_ACCEL, Buttons.SET_DECEL):
      self._preset_request_ns = button_ns
    self._preset_ready = not blocked and button == Buttons.NONE and not self.acc_active
    if not self.acc_active:
      self._reset_max_press(button)
    elif not self._preset_request_ns or not 0 <= active_ns - self._preset_request_ns <= self.SIGNAL_TIMEOUT_NS:
      self.clear_max_preset()

  def _update_driver_max(self, ret, cp, cp_cruise):
    """Latch SCC once per session. Only physical CLU11 inputs can edit the limit."""
    button = self._current_cruise_button()
    self.speed_inputs_valid = False
    self.scc_vset_ns = 0
    self.scc_no_message = False
    if not self.acc_active or not self.mainMode_ACC or not ret.cruiseState.standstill:
      self.standstill_resume_sent = False
    if not self.mainMode_ACC or not self.acc_active:
      self.pending_speed_press = None
      self.pending_res = None
      self.scc_button_failed = False
      if self._acc_started_ns:
        self._reset_max_press()
      self._driver_max_kph = None
      self._acc_started_ns = 0
      self._cancel_pending = False
    if button == Buttons.CANCEL:
      self._driver_max_kph = None
      self._cancel_pending = self.acc_active
    if not self.mainMode_ACC or button == Buttons.CANCEL or self._cancel_pending:
      self.clear_max_preset()
      self._reset_max_press()
      return

    now = time.monotonic_ns()
    try:
      vset_ns = cp_cruise.ts_nanos["SCC11"]["VSetDis"]
      active_ns = cp_cruise.ts_nanos["SCC12"]["ACCMode"]
      button_ns = cp.ts_nanos["CLU11"]["CF_Clu_CruiseSwState"]
      times = (button_ns, cp.ts_nanos["CLU11"]["CF_Clu_Vanz"], vset_ns, active_ns)
      fresh = all(t > 0 and 0 <= now - t <= self.SIGNAL_TIMEOUT_NS for t in times)
    except (KeyError, AttributeError, AssertionError, TypeError):
      fresh = False

    if not (self.cruise_set_mode and self.CS.is_metric and fresh):
      self.clear_max_preset()
      self._reset_max_press()
      return

    if (self._vl(cp_cruise, "SCC12", "ACCMode", None) not in (0, 1, 2) or ret.accFaulted or
        ret.gearShifter != car.CarState.GearShifter.drive or not 0 <= self.clu_Vanz <= 210):
      self.clear_max_preset()
      if not self.acc_active:
        self._reset_max_press()
    elif not self._acc_started_ns:
      self._update_preset(ret, button, button_ns, active_ns)
    if not self.acc_active:
      return

    if not self._acc_started_ns:
      self._acc_started_ns = active_ns
    if self.preset_max_kph is not None and (now - self._preset_request_ns > self.SIGNAL_TIMEOUT_NS or
                                             ret.brakePressed or ret.regenBraking or self.clu_Main or not self.controlsAllowed):
      self.clear_max_preset()
    if not (vset_ns >= self._acc_started_ns and self.TARGET_MIN_KPH <= self.VSetDis <= 210):
      # Suspend without adopting automated SCC feedback as a new limit.
      self._wait_button_release = True
      return

    self.speed_inputs_valid = True
    self.scc_vset_ns = vset_ns
    # No Message is an explicit display value, not a missing CAN frame.
    self.scc_no_message = (self._vl(cp_cruise, "SCC11", "SCCInfoDisplay", None) == 0 and
                           cp_cruise.ts_nanos["SCC11"].get("SCCInfoDisplay") == vset_ns)
    # Only a newer SCC11 reporting a higher setting acknowledges a speed increase.
    # Expired requests release headroom without counting as a confirmed increase.
    if (self.pending_res is not None and vset_ns > self.pending_res.sent_ns and
        now - vset_ns <= FEEDBACK_MAX_AGE_NS and self.VSetDis >= self.pending_res.vset + 1):
      # A delayed one-step RES may arrive after a SET. Preserve the SET deadline and attempt count.
      pending_set = self.pending_speed_press
      if pending_set is not None and pending_set.vset == self.pending_res.vset and self.VSetDis == pending_set.vset + 1:
        self.pending_speed_press = replace(pending_set, vset=self.VSetDis)
      self.pending_res = self.pending_res.acknowledge(self.VSetDis)
    if self.pending_res is not None and now - vset_ns <= FEEDBACK_MAX_AGE_NS and not self.pending_res.recent(vset_ns):
      self.pending_res = None
    if button != Buttons.NONE or self.clu_Main:
      self.pending_speed_press = None
    if self._driver_max_kph is None:
      self._driver_max_kph = self.preset_max_kph or min(int(self.VSetDis), V_CRUISE_MAX)
      self.clear_max_preset()
      self._cencel_button = False
      self._wait_button_release = True

    if self._wait_button_release or self.clu_Main or ret.brakePressed or ret.regenBraking or ret.cruiseState.standstill:
      self._reset_max_press(button)
      return

    step = self._step_max(self._driver_max_kph, button, ret.gasPressed)
    if step is not None:
      self._driver_max_kph = step

  def _step_max(self, target, button, gas_pressed=False) -> int | None:
    # Commit short presses on release. A hold steps to the next multiple without a release step.
    previous = self.prev_cruise_btn
    self.prev_cruise_btn = button
    if button in (Buttons.RES_ACCEL, Buttons.SET_DECEL):
      self.cruise_buttons_time = self.cruise_buttons_time + 1 if previous == button else 1
      if button == Buttons.SET_DECEL and previous == Buttons.NONE and gas_pressed:
        if math.isfinite(self.clu_Vanz) and self.TARGET_MIN_KPH <= self.clu_Vanz <= 210:
          target = int(self.clu_Vanz)
        self._wait_button_release = True
      elif self.cruise_buttons_time % self.RESUME_LONGPRESS_FRAMES == 0:
        step = 10
        target = (target // step + 1) * step if button == Buttons.RES_ACCEL else (target - 1) // step * step
      else:
        return None
    else:
      short_press = button == Buttons.NONE and 0 < self.cruise_buttons_time < self.RESUME_LONGPRESS_FRAMES
      self.cruise_buttons_time = 0
      if not short_press:
        return None
      target += 1 if previous == Buttons.RES_ACCEL else -1
    return max(self.TARGET_MIN_KPH, min(target, V_CRUISE_MAX))

  # ----------------------------
  # Engage management (LFA/ACC)
  # ----------------------------
  def lfa_engage(self, ret):
    # 초기 쿨다운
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
  def _lane_visibility_bits(self, probs: List[float]) -> Tuple[int, int]:
    """
    Returns (left_bits, right_bits).
    bit1: outer, bit2: inner (원 코드 호환을 위해 동일 비트 사용)
    """
    left_vis, right_vis = 0, 0
    if probs and len(probs) >= 4:
      p0, p1, p2, p3 = map(float, probs[:4])
      if p3 > self.LANE_PROB_TH: right_vis |= 2
      if p2 > self.LANE_PROB_TH: right_vis |= 1
      if p1 > self.LANE_PROB_TH: left_vis  |= 1
      if p0 > self.LANE_PROB_TH: left_vis  |= 2
    return left_vis, right_vis


  def _auto_lane_change(self, ret):
    if self.autoLaneChange == 0:
      return
    """
    자동 차선변경 보조 로직
    - 튜닝 상수 상단 집약
    - 가드절 정리
    - lane 가시성/타이머/토크 가압 분리
    - 예외/누락 필드 방어
    """
    # ===== 차선 가시성 계산 =====
    left_vis, right_vis = self._lane_visibility_bits(self.laneLineProbs)


    # “안쪽” 차선이 보이면 타이머 리셋
    if (left_vis  & 2): self.leftLaneTime  = self.LANE_HOLD_TICKS
    if (right_vis & 2): self.rightLaneTime = self.LANE_HOLD_TICKS

    # ===== 타이머 갱신 =====
    self.lanechange_wait = max(0, self.lanechange_wait - 1)
    self.leftLaneTime    = max(0, self.leftLaneTime - 1)
    self.rightLaneTime   = max(0, self.rightLaneTime - 1)

    leftBlinker  = bool(getattr(ret, "leftBlinker", False))
    rightBlinker = bool(getattr(ret, "rightBlinker", False))

    # 안전한 토크 임계값
    steer_th = self.CS.params.STEER_THRESHOLD

    # ===== 상태 머신 =====
    if self.laneChangeState == LaneChangeState.off:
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

    if self.laneChangeState == LaneChangeState.preLaneChange:
      # 토크 가압 조건: 해당 방향 차선이 일정 시간 보였고(wait==0)
      if leftBlinker and self.leftLaneTime > 0 and self.lanechange_wait <= 0:
        ret.steeringTorque =  steer_th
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
    ret.deprecated.engineRpm = float(self._vl(cp, "E_EMS11", "N", 0.0))
    self.Cruise_Limit_Status = int(self._vl(cp, "E_EMS11", "Cruise_Limit_Status", 0))
    self.Cruise_Limit_Target = int(self._vl(cp, "E_EMS11", "Cruise_Limit_Target", 0))
    self.is_highway = bool(self._vl(cp_cam, "LFAHDA_MFC", "HDA_Icon_State", 0))
    self.clu_Vanz   = float(self._vl(cp, "CLU11", "CF_Clu_Vanz", 0.0))  # kph
    self.clu_Main   = int(self._vl(cp, "CLU11", "CF_Clu_CruiseSwMain", 0))



  # ----------------------------
  # Debug / telemetry
  # ----------------------------
  def _write_speed_comparison(self, data, ret):
    """One-second projection for logs and the debug panel. Never update controller state."""
    plan = self.sm['longitudinalPlan']
    accel = plan.aTarget
    if (plan.shouldStop or ret.standstill or ret.cruiseState.standstill or not math.isfinite(accel) or
        not math.isfinite(ret.vEgo) or ret.vEgo <= 0 or not self.TARGET_MIN_KPH <= self.VSetDis <= 210):
      return

    # Compare against the actual AI-limited button target, keeping the original
    # MPC ceiling for the independent aTarget projection.
    ceiling = min(data.driverMaxSpeedKph, max(self.TARGET_MIN_KPH, round(self.speed_plan_kph, 1)))
    if not math.isclose(following_target_kph(self, ret.vEgo), data.buttonTargetKph, abs_tol=0.001):
      return

    projected = (ret.vEgo + accel * self.SHADOW_HORIZON_S) * CV.MS_TO_KPH
    if accel > self.SHADOW_ACCEL_DEADBAND:
      candidate = max(self.VSetDis, projected)
    elif accel < -self.SHADOW_ACCEL_DEADBAND:
      candidate = min(self.VSetDis, projected)
    else:
      candidate = self.VSetDis

    sample = data.init("speedComparison")
    sample.shadowKph = float(max(self.TARGET_MIN_KPH, round(min(ceiling, candidate), 1)))
    sample.sccKph = float(self.VSetDis)
    sample.mpcKph = float(plan.speeds[-1] * CV.MS_TO_KPH)
    sample.aTarget = float(accel)
    sample.modelMonoTime = plan.modelMonoTime
    sample.valid = True

  def _send_debug(self, ret, cp):

    carSCustom = car.CarState.CarSCustom.new_message()
    carSCustom.supportedCars = self.cars
    carSCustom.breakPos = float(self.brakePos)
    carSCustom.leadDistance = float(self.lead_distance)
    carSCustom.gapSet = int(self.gapSet)
    carSCustom.speedCandidateKph = self.speed_candidate_kph
    maximum = self.driver_max_speed_kph if self.acc_active else None
    carSCustom.driverMaxSpeedKph = maximum or 0
    carSCustom.sccAboveMax = maximum is not None and self.VSetDis > maximum
    # SET can resume the car. Record the live difference without queuing presses.
    if (carSCustom.sccAboveMax and ret.standstill and not ret.cruiseState.standstill and self.scc_no_message and
        0 <= time.monotonic_ns() - self.scc_vset_ns <= FEEDBACK_MAX_AGE_NS):
      carSCustom.sccStoppedExcessKph = int(self.VSetDis - maximum)
    res_timeout = (maximum is not None and self.VSetDis < maximum and self.pending_res is not None and
                   (len(self.pending_res.sent_times) > 1 or self.scc_vset_ns >= self.pending_res.sent_ns + ACK_TIMEOUT_NS))
    if not self.acc_active:
      carSCustom.presetMaxSpeedKph = self.preset_max_kph or (self.TARGET_MIN_KPH if self.preset_editing else 0)
      carSCustom.presetEditing = self.preset_editing
    target = getattr(self, 'button_target_kph', None)
    age = time.monotonic_ns() - getattr(self, 'button_target_time_ns', 0)
    following = getattr(self, 'cruiseGap', 0) > 0 and self.cruiseGap == self.gapSet
    valid_target = (target is not None and maximum is not None and (not self.scc_button_failed or carSCustom.sccAboveMax) and
                    math.isfinite(target) and 30 <= target <= maximum and
                    0 <= age <= 200_000_000 and self.acc_active and self.cruise_set_mode != 0 and
                    getattr(self, 'button_target_following', False) == following and
                    (not following or self.speed_plan_valid) and
                    not ret.brakePressed and not ret.regenBraking and not ret.gasPressed and
                    self._current_cruise_button() == Buttons.NONE and not self.clu_Main)
    # Warn during unanswered retries without reporting a stopped controller above MAX.
    pending = self.pending_speed_press if self.acc_active else None
    set_timeout = (valid_target and pending is not None and pending.attempts > 1 and
                   self.VSetDis == pending.vset and target < self.VSetDis)
    carSCustom.sccButtonFailed = self.acc_active and (self.scc_button_failed or ((set_timeout or res_timeout) and not carSCustom.sccAboveMax))
    carSCustom.buttonTargetValid = valid_target
    carSCustom.buttonTargetKph = float(target) if valid_target else 0.0
    if valid_target and following:
      self._write_speed_comparison(carSCustom, ret)
    carSCustom.electGearStep = self._vl(cp, "ELECT_GEAR", "Elect_Gear_Step", 0)

    # 단위가 확인되기 전에는 원시값으로 전달하며 0은 표시 불가를 뜻한다.
    carSCustom.tpms.fl, carSCustom.tpms.fr, carSCustom.tpms.rl, carSCustom.tpms.rr = tpms_values(cp, time.monotonic_ns())

    cruise_buttons = self._current_cruise_button()
    if cruise_buttons in (Buttons.CANCEL, Buttons.RES_ACCEL, Buttons.SET_DECEL):
      carSCustom.touched += 1
      if cruise_buttons == Buttons.CANCEL:
        self._cencel_button = True
    elif self.acc_active and ret.gasPressed:
      carSCustom.touched += 1

    ret.carSCustom = carSCustom

    if self.menu_debug == 0:
      return
    # 로그 (원 포맷 유지)
    trace1.printf1('MD={:.0f},CA={:.0f}, CB={}'.format(self.control_mode, self.controlsAllowed, self._cencel_button))
    trace1.printf2('SA={:5.2f} , {:.0f}'.format(self.steeringAngle, int(self.mainMode_ACC) ))
    trace1.printf3('IG={:.0f},{:.0f},{:.0f} CL={:.0f},{:.0f}'.format(
      self._vl(cp, "E_EMS11", "IG_Reactive_Stat", 0),
      self._vl(cp, "E_EMS11", "Gear_Change", 0),
      self._vl(cp, "E_EMS11", "Engine_Run", 0),
      self._vl(cp, "E_EMS11", "Cruise_Limit_Status", 0),
      self._vl(cp, "E_EMS11", "Cruise_Limit_Target", 0),

    ))
    ret.carSCustom.alertTextMsg1 = trace1.global_alertTextMsg1
    ret.carSCustom.alertTextMsg2 = trace1.global_alertTextMsg2
    ret.carSCustom.alertTextMsg3 = trace1.global_alertTextMsg3
    monitor = getattr(self, 'monitor', None)
    if monitor is not None:
      faults = f"LKAS {int(monitor.camera_fault)} MDPS {int(monitor.mdps_fault)}"
      ret.carSCustom.alertTextMsg3 = f"{faults} CAN {monitor.total_errors} CNT {monitor.counter_errors}"


  # ----------------------------
  # Update (entry point from CarState)
  # ----------------------------
  def update(self, ret, CS, cp, cp_cruise, cp_cam):
    self.gas_set_cp, self.gas_set_cp_cruise = cp, cp_cruise
    self._update_vehicle_general_states(ret, cp, cp_cam)
    self._update_from_submaster()
    self._update_controls_allowed()
    self._update_longitudinal_mode_and_speed(ret, cp, cp_cruise)

    # 원본 프레임 보관
    self.lfahda = copy.copy(self._safe_vl_map(cp_cam, "LFAHDA_MFC"))
    self.mdps12 = copy.copy(self._safe_vl_map(cp, "MDPS12"))

    # 후보는 표시 전용이며 기존 크루즈 목표와 버튼 제어를 변경하지 않는다.
    self.speed_candidate_kph = self.speed_candidate.update(
      ret.gasPressed, ret.brakePressed, ret.regenBraking, cp, cp_cruise, time.monotonic_ns(),
      blocked=self._current_cruise_button() != Buttons.NONE or bool(self.clu_Main))



    # LFA/Engage 관리
    self.lfa_engage(ret)
    if not self.CP.openpilotLongitudinalControl:
      self.monitor.update_faults(cp_cam.vl_all["LKAS11"]["CF_Lkas_ToiFlt"], cp.vl_all["MDPS12"]["CF_Mdps_FailStat"])
      if self.monitor.steer_fault:
        # 즉시 해제한다. 카메라의 순정 복귀 확인과 MDPS 고장 유지는 monitor가 담당한다.
        ret.steerFaultPermanent = True
        self.oldCruiseStateEnabled = False
      if not self.monitor.buttons_ready:
        self.button_target_kph = None
    self._auto_lane_change(ret)

    # 디버그 전송
    self._send_debug(ret, cp)
