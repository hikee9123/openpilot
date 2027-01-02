import time
from dataclasses import dataclass, replace
from enum import Enum
from typing import Callable, Optional, Dict
import numpy as np
from opendbc.car.common.conversions import Conversions as CV
from opendbc.car.hyundai.values import Buttons


AI_DECEL_DEADBAND = 0.05  # m/s²
AI_HORIZON_S = 1.0
ACK_TIMEOUT_NS = 500_000_000
FEEDBACK_MAX_AGE_NS = 100_000_000
# Reserve one km/h per unconfirmed RES during the delayed-response window.
RES_FEEDBACK_WINDOW_NS = 2_500_000_000


def can_raise_set_speed(CS, *, retry_target_kph: float | None = None) -> bool:
  """Check every automatic RES and pedal SET against the current driver limit."""
  custom = CS.customCS
  maximum = custom.driver_max_speed_kph
  if maximum is None or custom.scc_button_failed or not custom.controlsAllowed or not custom.plan_accel_allowed:
    return False
  pending = custom.pending_res
  if pending is not None:
    # Only moving speed control may retry, never pedal SET or standstill resume.
    if retry_target_kph is None or custom.pending_speed_press is not None:
      return False
    reserved = len(pending.recent(custom.scc_vset_ns))
    if reserved and custom.VSetDis != pending.vset:
      return False
    if custom.VSetDis + reserved + 1 > retry_target_kph:
      return False
    maximum -= reserved
  # Allow for float32 rounding when converting an exact MAX back from m/s.
  return bool(30 <= custom.VSetDis <= maximum - 1 and 0 <= custom.clu_Vanz < maximum and
              0 <= CS.out.vEgo * CV.MS_TO_KPH < maximum - 0.001 and
              0 <= CS.out.vEgoCluster * CV.MS_TO_KPH < maximum - 0.001)


def can_resume(CS) -> bool:
  # The lead-distance and cruiseControl.resume paths share one press per stop.
  return (CS.out.cruiseState.standstill and not CS.customCS.standstill_resume_sent and
          CS.customCS.pending_speed_press is None and can_raise_set_speed(CS))


def following_target_kph(custom, v_ego: float) -> float:
  """Use the curve-adjusted MPC speed as the base. AI can only lower it."""
  target = custom.speed_plan_kph
  if custom.ai_accel < -AI_DECEL_DEADBAND:
    # Limit the extra drop to one second of AI deceleration even if a slow
    # lead has already brought the vehicle far below the SCC set speed.
    reference = max(v_ego * CV.MS_TO_KPH, custom.VSetDis)
    ai_limit = reference + custom.ai_accel * AI_HORIZON_S * CV.MS_TO_KPH
    target = min(target, custom.VSetDis, ai_limit)
  return min(custom.driver_max_speed_kph, max(CruiseButtonCtrl.MIN_SET_SPEED_KPH, round(target, 1)))


@dataclass(frozen=True)
class PendingSpeedPress:
  vset: float
  sent_ns: int
  attempts: int = 1


@dataclass(frozen=True)
class PendingRes:
  vset: float
  sent_times: tuple[int, ...]
  window_ns: int

  @property
  def sent_ns(self) -> int:
    return self.sent_times[-1]

  def recent(self, feedback_ns: int) -> tuple[int, ...]:
    return tuple(t for t in self.sent_times if feedback_ns - t < self.window_ns)

  def acknowledge(self, vset: float):
    # Each observed step accounts for one press, oldest first.
    remaining = self.sent_times[int(vset - self.vset):]
    return replace(self, vset=vset, sent_times=remaining) if remaining else None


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
    self.waittime_none: int = self.WAIT_NONE_FRAMES
    self.idle_cooldown_timer: int = 0
    self.wait_accsafety: int = 0
    self.last_lead_distance: float = 0.0
    self._clear_max_recovery()

    self.initialized  = False


  # ----------------------------
  # State handlers
  # ----------------------------
  def _clear_max_recovery(self):
    self._recovery_max = None
    self._above_since_ns = None
    self._raise_after_ns = 0
    self._res_window_ns = RES_FEEDBACK_WINDOW_NS

  def _update_max_recovery(self, maximum):
    if self._recovery_max is not None and self._recovery_max != maximum:
      self._clear_max_recovery()
    if self.VSetDis > maximum:
      self._recovery_max = maximum
      if self._above_since_ns is None:
        self._above_since_ns = time.monotonic_ns()
    elif self._above_since_ns is not None:
      # Allow delayed SETs to settle. Use the observed correction time to cover
      # slow SCC responses on the return to MAX.
      now = time.monotonic_ns()
      self._res_window_ns = max(self._res_window_ns, now - self._above_since_ns + ACK_TIMEOUT_NS)
      self._raise_after_ns = now + self._res_window_ns
      self._above_since_ns = None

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

    # Allow the final 1 km/h step only after an overshoot and only if the plan permits MAX.
    raise_delta = 1.0 if self.target_speed == self._recovery_max else 1.0 + self.EPS_KPH + self.DELTA_HYST_KPH
    if (delta >= raise_delta and time.monotonic_ns() >= self._raise_after_ns and
        can_raise_set_speed(CS, retry_target_kph=self.target_speed)):
      return self._goto(State.ACCEL)
    if self.VSetDis > CS.customCS.driver_max_speed_kph or delta <= (-1.0 - self.EPS_KPH - self.DELTA_HYST_KPH):
      return self._goto(State.DECEL)
    return None

  def _case_acc(self, CS) -> Optional[Buttons]:
    """가속 버튼 누르기"""
    if self.VSetDis + 1 > self.target_speed:
      return self._goto(State.HOLD_NONE)
    return Buttons.RES_ACCEL

  def _case_dec(self, CS) -> Optional[Buttons]:
    """감속 버튼 누르기"""
    if self.VSetDis <= self.target_speed + self.EPS_KPH:
      return self._goto(State.HOLD_NONE)
    return Buttons.SET_DECEL

  def _case_none(self, CS) -> Optional[Buttons]:
    """버튼 해제 유지"""
    self.btn_cnt += 1
    if self.btn_cnt > self.waittime_none:
      return self._goto(State.IDLE)
    return None

  def _request_speed_step(self, CS, button: int) -> int | None:
    """Retry a still-needed speed step only on fresh SCC11 feedback after the deadline."""
    custom = CS.customCS
    pending = custom.pending_speed_press
    now = time.monotonic_ns()
    previous = pending or custom.pending_res
    if not 0 <= now - custom.scc_vset_ns <= FEEDBACK_MAX_AGE_NS:
      return None
    if previous is not None and custom.scc_vset_ns < previous.sent_ns + ACK_TIMEOUT_NS:
      return None
    if pending is not None and button == Buttons.RES_ACCEL:
      custom.scc_button_failed = True
      custom.pending_speed_press = None
      return None
    if button == Buttons.RES_ACCEL:
      if not can_raise_set_speed(CS, retry_target_kph=self.target_speed):
        return None
      recent = custom.pending_res.recent(custom.scc_vset_ns) if custom.pending_res is not None else ()
      custom.pending_res = PendingRes(self.VSetDis, (*recent, now), self._res_window_ns)
    else:
      custom.pending_speed_press = PendingSpeedPress(self.VSetDis, now, pending.attempts + 1 if pending else 1)
    return button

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
    """정차 중 재출발 요청은 한 번만 보낸다."""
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
    self._clear_max_recovery()
    self.display_target_kph = None
    self._target_from_following = False
    self._goto(State.IDLE)


  def update(self, c, CS, frame) -> Optional[Buttons]:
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
      self._clear_max_recovery()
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
      self._clear_max_recovery()
      self._goto(State.IDLE)
      self.wait_accsafety = self.ACC_SAFETY_INIT
      return None

    if self.wait_accsafety > 0:
      self.wait_accsafety -= 1
      return None

    custom = CS.customCS
    maximum = custom.driver_max_speed_kph
    following = custom.cruiseGap > 0 and custom.cruiseGap == custom.gapSet
    if ( CS.out.standstill and not CS.out.cruiseState.standstill):
      self.reset()
      return None

    plan_kph = custom.speed_plan_kph if following else maximum
    if (not np.isfinite(plan_kph) or not self.MIN_SET_SPEED_KPH <= custom.VSetDis <= self.VSET_MAX or
        not np.isfinite(CS.out.vEgo) or (following and not np.isfinite(custom.ai_accel))):
      self.reset()
      return None

    # Re-evaluate on every tick, including a press already in progress.
    self.VSetDis = custom.VSetDis
    self._update_max_recovery(maximum)
    above_max = self.VSetDis > maximum
    # SET can request a restart at a stop. Do not arm either button for an
    # overshoot until SCC and wheel speeds both report movement. Recheck MAX then.
    if  CS.out.cruiseState.standstill:
      self.reset()
      return None
    pending = custom.pending_speed_press
    if pending is not None and self.VSetDis != pending.vset:
      if self.VSetDis > pending.vset:
        # Preserve the SET deadline even if a late increase crosses MAX on a later tick.
        custom.pending_speed_press = replace(pending, vset=self.VSetDis)
        if not above_max:
          custom.scc_button_failed = True
      elif pending.vset - self.VSetDis >= pending.attempts or custom.scc_vset_ns >= pending.sent_ns + ACK_TIMEOUT_NS:
        # Wait for possible delayed SETs when only part of the decrease has arrived.
        custom.pending_speed_press = None
    # A direction fault still inhibits RES and normal tracking. Only correct an
    # observed overshoot while moving, using the same feedback and retry checks.
    if custom.scc_button_failed and not above_max:
      self.reset()
      return None
    self.target_speed = following_target_kph(custom, CS.out.vEgo) if following else maximum
    self._target_from_following = following
    if ((self._state in (State.STANDSTILL, State.RESUME) and not CS.out.cruiseState.standstill) or
        (self._state in (State.ACCEL, State.DECEL) and CS.out.cruiseState.standstill)):
      self.reset()
      return None
    btn_signal = self._case_map[self._state](CS)
    if btn_signal is not None and self._state in (State.ACCEL, State.DECEL):
      self._goto(State.HOLD_NONE)
      btn_signal = self._request_speed_step(CS, btn_signal)
      if custom.scc_button_failed and not above_max:
        self.reset()
        return None
    if self._state not in (State.STANDSTILL, State.RESUME):
      self.display_target_kph = self.target_speed
    return btn_signal
