from enum import Enum
from typing import Callable, Optional, Dict
import numpy as np
from opendbc.car.common.conversions import Conversions as CV
from opendbc.car.hyundai.values import Buttons


def can_resume(CS) -> bool:
  custom = CS.customCS
  maximum = custom.driver_max_speed_kph
  return (custom.cruise_settings_valid and CS.out.cruiseState.standstill and custom.acc_active and not custom.standstill_resume_sent and
          not CS.out.gasPressed and not custom.clu_Main and CS.cruise_buttons[-1] == Buttons.NONE and
          (not custom.cruise_set_mode or (maximum is not None and custom.VSetDis < maximum)))


class State(Enum):
  IDLE = "IDLE"               # 대기: 목표-설정속도 차이를 보고 가/감속으로 분기
  ACCEL = "ACCEL"             # 가속 버튼 누르는 상태
  DECEL = "DECEL"             # 감속 버튼 누르는 상태
  HOLD_NONE = "HOLD_NONE"     # 버튼 해제 유지
  STANDSTILL = "STANDSTILL"   # 정지 감지: 리드 이격 증가 모니터링
  RESUME = "RESUME"           # 정지 후 재출발: RES_ACCEL 누르기


class CruiseButtonCtrl:
  # ----------------------------
  # Tunables / Guard constants
  # ----------------------------
  MIN_SET_SPEED_KPH = 30.0

  WAIT_PRESS_FRAMES = 5
  WAIT_NONE_FRAMES = 6
  IDLE_COOLDOWN_FRAMES = 100

  ACC_SAFETY_INIT = 200
  ACC_SAFETY_INIT_INACTIVE = 300

  EPS_KPH = 0.5
  LEAD_NOISE_EPS = 0.1
  VSET_MAX = 210.0

  # 4) 전이 히스테리시스 상수 추가 및 적용
  DELTA_HYST_KPH = 0.2  # 클래스 상단 상수들 옆에 추가


  # ----------------------------
  # Lifecycle
  # ----------------------------
  def __init__(self, CP):
    self.CP = CP

    # 속도/목표
    self.target_speed: float = 0.0
    self.VSetDis: float = 30.0
    self.display_target_kph: Optional[float] = None
    self._target_from_following = False

    # 버튼/상태/카운터
    self.btn_cnt: int = 0
    self._state: State = State.IDLE
    self._case_map: Dict[State, Callable[..., Optional[Buttons]]] = {
      State.IDLE:       self._case_idle,
      State.ACCEL:      self._case_acc,
      State.DECEL:      self._case_dec,
      State.HOLD_NONE:  self._case_none,
      State.STANDSTILL: self._case_standstill,
      State.RESUME:     self._case_resume,
    }


    # 타이머/보조
    self.waittime_press: int = self.WAIT_PRESS_FRAMES
    self.waittime_none: int = self.WAIT_NONE_FRAMES
    self.idle_cooldown_timer: int = 0
    self.wait_accsafety: int = 0
    self.last_lead_distance: float = 0.0

    self.initialized  = False


  # ----------------------------
  # State handlers
  # ----------------------------
  def _case_idle(self, CS) -> Optional[Buttons]:
    """대기: 목표-설정속도 차이를 보고 가/감속/유지/정지 전이 결정"""
    self.btn_cnt = 0

    delta = self.target_speed - self.VSetDis
    standstill = bool(CS.out.cruiseState.standstill)

    if not self._is_acc_on(CS):
      return self._goto(State.HOLD_NONE)

    if standstill:
      self.last_lead_distance = 0.0
      return self._goto(State.STANDSTILL)

    if delta >= (1.0 + self.EPS_KPH + self.DELTA_HYST_KPH):
      return self._goto(State.ACCEL)
    if self.VSetDis > CS.customCS.driver_max_speed_kph or delta <= (-1.0 - self.EPS_KPH - self.DELTA_HYST_KPH):
      return self._goto(State.DECEL)
    return None

  def _case_acc(self, CS) -> Optional[Buttons]:
    """가속 버튼 누르기"""
    self.btn_cnt += 1
    maximum = CS.customCS.driver_max_speed_kph
    below_max = (CS.customCS.clu_Vanz < maximum and CS.out.vEgo * CV.MS_TO_KPH < maximum - 0.001 and
                 CS.out.vEgoCluster * CV.MS_TO_KPH < maximum - 0.001)
    if not below_max or self.VSetDis + 1 > self.target_speed or self.btn_cnt > self.waittime_press:
      self.btn_cnt = 0
      return self._goto(State.HOLD_NONE)
    return Buttons.RES_ACCEL

  def _case_dec(self, CS) -> Optional[Buttons]:
    """감속 버튼 누르기"""
    self.btn_cnt += 1
    if self.VSetDis <= self.target_speed + self.EPS_KPH or self.btn_cnt > self.waittime_press:
      self.btn_cnt = 0
      return self._goto(State.HOLD_NONE)
    return Buttons.SET_DECEL

  def _case_none(self, CS) -> Optional[Buttons]:
    """버튼 해제 유지"""
    self.btn_cnt += 1
    if self.btn_cnt > self.waittime_none:
      return self._goto(State.IDLE)
    return None

  def _case_standstill(self, CS) -> Optional[Buttons]:
    """정지 상태: 선행 이격 증가 감지 시 RESUME 준비"""
    if not bool(CS.out.cruiseState.standstill):
      return self._goto(State.IDLE)

    lead = getattr(CS.customCS, "lead_distance", None)
    if lead is None or lead <= 5.0:
      self.last_lead_distance = 0.0
      return None

    if self.last_lead_distance == 0.0:
      self.last_lead_distance = float(lead)
      return None

    if lead > self.last_lead_distance + self.LEAD_NOISE_EPS:
      self.btn_cnt = 0
      return self._goto(State.RESUME)
    return None

  def _case_resume(self, CS) -> Optional[Buttons]:
    self._goto(State.STANDSTILL)
    if not can_resume(CS):
      return None
    CS.customCS.standstill_resume_sent = True
    return Buttons.RES_ACCEL

  def _try_enable_acc(self, CS) -> Optional[Buttons]:
    """
    ACC가 꺼진 상태에서 가속 페달 입력으로 ACC를 켜는 동작을 처리.
    차량마다 ACC on 버튼은 다르지만, 일반적으로 RES_ACCEL을 사용.
    """
    if CS.out.brakePressed or CS.customCS.cruise_set_mode == 0:
      return None
    if CS.customCS.autoEngage <= 30:
      return None
    elif CS.customCS._cencel_button:
      return None
    elif CS.customCS.cruiseGap != CS.customCS.gapSet:
      return None
    elif CS.customCS.clu_Vanz <= CS.customCS.autoEngage: # self.MIN_SET_SPEED_KPH:
      return None

    acc_on = self._is_acc_on(CS)
    gas = bool(CS.out.gasPressed)

    # ACC가 꺼져 있고, 가속페달이 눌린 경우 → ACC 켜기
    if (not acc_on) and gas:
      # 상태 머신 초기화
      self.reset()
      self._goto(State.IDLE)

      # ACC on 버튼 신호 반환 (보통 SET_DECEL) 현재의 속도로 설정됨
      return Buttons.SET_DECEL

    return None

  # ----------------------------
  # Internal helpers
  # ----------------------------
  def _goto(self, state: State) -> None:
    """상태 전이"""
    self._state = state
    return None

  def state_name(self) -> str:
    """디버깅용 현재 상태명"""
    return self._state.value

  def _last_button(self, CS) -> Buttons:
    """가장 최근 크루즈 버튼 반환(없으면 NONE)"""
    try:
      return CS.cruise_buttons[-1]
    except (AttributeError, IndexError, TypeError):
      return Buttons.NONE

  def _cooldown_tick(self) -> bool:
    """쿨다운 중이면 1틱 감소하고 False, 아니면 True"""
    if self.idle_cooldown_timer > 0:
      self.idle_cooldown_timer -= 1
      return False
    return True

  def _button_idle_ok(self, CS) -> bool:
    """버튼 입력 가능한 안전 상태인지 확인. cruise_set_mode==0이면 FSM 비활성."""
    if CS.customCS.cruise_set_mode == 0:
      return False
    if (not self._is_acc_on(CS)) or (self._last_button(CS) != Buttons.NONE) or CS.out.brakePressed:
      self.idle_cooldown_timer = self.IDLE_COOLDOWN_FRAMES
      return False
    return self._cooldown_tick()

  @staticmethod
  def _is_acc_on(CS) -> bool:
    return bool(getattr(CS.customCS, "acc_active", False))



  # ----------------------------
  # Public API
  # ----------------------------
  def reset(self) -> None:
    """상태/타이머 리셋 (차선 변경 등 이벤트에서 호출)"""
    self.btn_cnt = 0
    self.idle_cooldown_timer = 0
    self.wait_accsafety = 0
    self.last_lead_distance = 0.0
    self.display_target_kph = None
    self._target_from_following = False
    self._goto(State.IDLE)


  def update(self, c, CS, frame) -> Optional[Buttons]:
    """Select the current SCC button using the latest plan and driver limit."""
    self.display_target_kph = None
    # openpilot long 활성 시 버튼 불필요
    if self.CP.openpilotLongitudinalControl:
      return None

    if not self.initialized:
      self.reset()
      self.initialized = True
      return None


    # ACC 꺼짐
    if not self._is_acc_on(CS):
      self._goto(State.IDLE)
      if self.wait_accsafety > 0:
        self.wait_accsafety -= 1
        return None
      # 가속페달로 ACC 활성화 시도
      btn = self._try_enable_acc(CS)
      if btn is not None:
        self.wait_accsafety = self.ACC_SAFETY_INIT_INACTIVE
        return btn
      return None

    # 버튼 입력 가능 상태가 아니면 리턴
    if not self._button_idle_ok(CS):
      self._goto(State.IDLE)
      self.wait_accsafety = self.ACC_SAFETY_INIT
      return None

    if self.wait_accsafety > 0:
      self.wait_accsafety -= 1
      return None


    custom = CS.customCS
    following = custom.cruiseGap > 0 and custom.cruiseGap == custom.gapSet
    if following and not custom.speed_plan_valid:
      self.reset()
      return None

    maximum = custom.driver_max_speed_kph
    if (maximum is None or CS.out.gasPressed or custom.clu_Main or not custom.controlsAllowed or
        (CS.out.standstill and not CS.out.cruiseState.standstill) or
        (self._state != State.IDLE and following != self._target_from_following)):
      self.reset()
      return None

    plan_kph = custom.speed_plan_kph if following else maximum
    if not np.isfinite(plan_kph) or not self.MIN_SET_SPEED_KPH <= custom.VSetDis <= self.VSET_MAX:
      self.reset()
      return None

    # Re-evaluate even during a press. Feedback and MPC cannot change the driver's MAX.
    self.VSetDis = custom.VSetDis
    self.target_speed = min(maximum, max(self.MIN_SET_SPEED_KPH, round(plan_kph, 1)))
    self._target_from_following = following
    if CS.out.cruiseState.standstill and self._state in (State.ACCEL, State.DECEL):
      self.reset()
      return None
    btn_signal = self._case_map[self._state](CS)
    if self._state not in (State.STANDSTILL, State.RESUME):
      self.display_target_kph = self.target_speed
    return btn_signal
