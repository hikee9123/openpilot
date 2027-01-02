"""Read-only observations of classic Hyundai stock SCC speed requests and feedback."""
import math
from collections import deque

from opendbc.car.common.conversions import Conversions as CV
from opendbc.car.hyundai.values import Buttons

MS = 1_000_000
RESPONSE_WINDOW = 500 * MS  # diagnostic threshold only
BUTTON_NAMES = {Buttons.NONE: "NONE", Buttons.SET_DECEL: "SET-", Buttons.RES_ACCEL: "RES+", Buttons.CANCEL: "CANCEL"}


class SccDebug:
  def __init__(self):
    self.decision_ns = 0
    self.enabled = self.cancel = self.can_valid = self.cooldown = False
    self.button = Buttons.NONE
    self.pending: deque[tuple[int, int]] = deque()
    self.tx = self.rx = self.timeouts = self.streak = 0
    self.request_ns = self.request_button = self.response_ns = self.response_ms = self.timeout_ns = 0
    self.request_kph = self.response_kph = 0.
    self.last_scc = None
    self.scc_change_ns = 0
    self.maximum = self.previous_max = self.max_ns = 0
    self.max_cause = ""
    self.over_ns = self.recovered_ns = 0
    self.over = False
    self.blocked = {}
    self.block_ns = 0

  def capture(self, cs, cc, controller, frames, now):
    """Snapshot the completed output. carState is published before apply, so this appears on the next tick."""
    button = next((data[0] & 7 for addr, data, _ in frames if addr == 0x4F1), Buttons.NONE)
    new_press = button != self.button or now - self.decision_ns > 50 * MS
    self.decision_ns = now
    self.button = button
    self.enabled = cc.enabled
    self.cancel = cc.cruiseControl.cancel
    self.can_valid = cs.out.canValid
    self.cooldown = bool(controller.wait_accsafety or controller.idle_cooldown_timer)
    # Exclude cruise activation, standstill resume and cancel from the speed counters.
    if new_press and button in (Buttons.RES_ACCEL, Buttons.SET_DECEL) and cs.customCS.button_target_kph is not None:
      self.tx += 1
      self.request_ns, self.request_button, self.request_kph = now, button, cs.customCS.VSetDis
      self.pending.append((now, button))

  def _feedback(self, d, now, interrupted):
    # Match at most one burst per fresh VSetDis transition. This is not proof of delivery.
    if interrupted:
      self.pending.clear()
      self.streak = 0
    changed = d.sccValid and self.last_scc is not None and d.sccKph != self.last_scc
    if changed:
      self.scc_change_ns = d.sccMonoTime
      direction = Buttons.RES_ACCEL if d.sccKph > self.last_scc else Buttons.SET_DECEL
      for sent, button in self.pending:
        elapsed = d.sccMonoTime - sent
        if direction == button and 0 < elapsed <= RESPONSE_WINDOW:
          self.pending.remove((sent, button))
          self.rx += 1
          self.streak = 0
          self.response_ns, self.response_ms, self.response_kph = d.sccMonoTime, elapsed // MS, d.sccKph
          break
    self.last_scc = d.sccKph if d.sccValid else None
    while self.pending and now - self.pending[0][0] >= RESPONSE_WINDOW:
      self.pending.popleft()
      self.timeouts += 1
      self.streak += 1
      self.timeout_ns = now
    d.txCount, d.rxCount, d.pending = self.tx, self.rx, len(self.pending)
    d.timeouts, d.failureStreak, d.timeoutMonoTime = self.timeouts, self.streak, self.timeout_ns
    d.waitMs = max(0, (now - self.pending[0][0]) // MS) if self.pending else 0
    d.requestMonoTime, d.requestButton, d.requestKph = self.request_ns, self.request_button, self.request_kph
    d.responseMonoTime, d.responseMs, d.responseKph = self.response_ns, self.response_ms, self.response_kph
    d.sccChangeMonoTime = self.scc_change_ns

  def _limit(self, d, state, out, now):
    limit = state._driver_max_kph or 0
    if limit != self.maximum:
      self.previous_max, self.maximum, self.max_ns = self.maximum, limit, now
      if not limit:
        self.max_cause = "RESET"
      elif not self.previous_max:
        self.max_cause = "SCC_INIT"
      elif out.gasPressed and state._current_cruise_button() == Buttons.SET_DECEL:
        self.max_cause = "GAS_SET"
      else:
        self.max_cause = "RES+" if limit > self.previous_max else "SET-"
      self.over = False
    d.maxValid = state.driver_max_speed_kph is not None
    d.maxKph, d.previousMaxKph, d.maxCause, d.maxMonoTime = limit, self.previous_max, self.max_cause, self.max_ns
    if d.maxValid and d.sccValid:
      d.overMaxKph = max(0., d.sccKph - limit)
      if d.overMaxKph and not self.over:
        self.over_ns = d.sccMonoTime
        self.recovered_ns = 0
      elif self.over and not d.overMaxKph:
        self.recovered_ns = d.sccMonoTime
      self.over = bool(d.overMaxKph)
    d.overMaxMonoTime, d.recoveredMonoTime = self.over_ns, self.recovered_ns

  def _panda(self, d, sm, now):
    pandas = sm["pandaStates"]
    d.pandaValid = bool(pandas) and sm.all_checks(["pandaStates"])
    if not d.pandaValid:
      self.blocked.clear()
      return
    primary = next((p for p in pandas if p.controlsAllowed), pandas[0])
    d.safetyModel = primary.safetyModel
    if sm.updated["pandaStates"]:
      # These counters cover all messages on a Panda, not just SCC.
      counts = {(i, str(p.safetyModel)): p.safetyTxBlocked for i, p in enumerate(pandas)}
      delta = sum(max(0, count - self.blocked.get(key, count)) for key, count in counts.items())
      d.txBlockedDelta = min(delta, 0xffffffff)
      self.blocked = counts
      if delta:
        self.block_ns = now

  def _reason(self, d, state, out, now):
    if not state.cruise_settings_valid:
      return "NO_SETTINGS"
    if not d.cruiseMode:
      return "MODE_OFF"
    if not state.CS.is_metric:
      return "NON_METRIC"
    if state._cancel_pending or (d.decisionValid and self.cancel):
      return "CANCEL"
    if out.brakePressed or out.regenBraking:
      return "BRAKE"
    if out.gasPressed:
      return "GAS"
    if state._current_cruise_button() or state.clu_Main:
      return "DRIVER_BTN"
    if out.accFaulted:
      return "SCC_FAULT"
    if not d.sccActive:
      return "SCC_OFF"
    if out.cruiseState.standstill:
      return "SCC_STOP"
    if out.standstill:
      return "STOP"
    if not d.decisionValid:
      return "NO_CONTROL"
    if not self.can_valid:
      return "CAN_INVALID"
    if not d.opEnabled:
      return "OP_OFF"
    if not d.pandaValid:
      return "NO_PANDA"
    if not d.controlsAllowed:
      return "PANDA_BLOCK"
    if not d.sccValid or not d.maxValid:
      return "NO_SPEED"
    if d.following and not d.planValid:
      return "NO_PLAN"
    if self.cooldown:
      return "COOLDOWN"
    if self.block_ns and now - self.block_ns < 1000 * MS:
      return "TX_BLOCK"
    if self.streak and now - self.timeout_ns < 1000 * MS:
      return "NO_RESPONSE"
    if d.overMaxKph:
      return "OVER_MAX"
    if not d.following:
      return "GAP_MISMATCH"
    if d.targetValid and d.targetKph >= d.sccKph and max(d.sccKph, d.carKph, out.vEgo * CV.MS_TO_KPH,
                                                        out.vEgoCluster * CV.MS_TO_KPH) >= d.maxKph - 0.001:
      return "MAX_LIMIT"
    return "OK"

  def publish(self, state, out, scc_ns, now):
    data = out.carSCustom
    d = data.init("sccDebug")
    d.decisionMonoTime = self.decision_ns
    d.decisionValid = self.decision_ns > 0 and 0 <= now - self.decision_ns <= 200 * MS
    d.opEnabled, d.sccActive, d.controlsAllowed = d.decisionValid and self.enabled, state.acc_active, bool(state.controlsAllowed)
    d.button = self.button if d.decisionValid else Buttons.NONE
    d.cruiseMode, d.gapSetting = state.cruise_set_mode, state.cruiseGap
    d.following = state.cruiseGap > 0 and state.cruiseGap == state.gapSet
    d.sccMonoTime = scc_ns
    d.sccValid = (state.CS.is_metric and d.sccActive and scc_ns > 0 and 0 <= now - scc_ns <= state.SIGNAL_TIMEOUT_NS
                  and state.TARGET_MIN_KPH <= state.VSetDis <= 210)
    d.sccKph = state.VSetDis if d.sccValid else 0.
    d.carKph = state.clu_Vanz * (1. if state.CS.is_metric else CV.MPH_TO_KPH)
    d.targetValid = data.buttonTargetValid and d.decisionValid
    d.targetKph = data.buttonTargetKph if d.targetValid else 0.
    plan = state.sm["longitudinalPlan"]
    d.planValid = state.speed_plan_valid
    if d.planValid:
      d.mpcKph = plan.speeds[-1] * CV.MS_TO_KPH
    if state.sm.all_checks(["longitudinalPlan"]) and math.isfinite(plan.aTarget):
      d.aTarget, d.aTargetValid = plan.aTarget, True
    if state.sm.all_checks(["modelV2"]):
      ai = state.sm["modelV2"].action.desiredAcceleration
      if math.isfinite(ai):
        d.aiAccel, d.aiValid = ai, True
    self._limit(d, state, out, now)
    self._panda(d, state.sm, now)
    interrupted = (not d.sccActive or not d.cruiseMode or not d.opEnabled or self.cancel or not self.can_valid or
                   out.brakePressed or out.regenBraking or out.gasPressed or out.standstill or out.cruiseState.standstill or
                   state._current_cruise_button() or state.clu_Main)
    self._feedback(d, now, interrupted)
    d.reason = self._reason(d, state, out, now)
    if state.menu_debug:
      return debug_rows(d, data.gapSet)
    return None


def debug_rows(d, gap):
  maximum = str(d.maxKph) if d.maxValid else "--"
  scc = f"{d.sccKph:.0f}" if d.sccValid else "--"
  plan = f"{d.mpcKph:.0f}" if d.planValid else "--"
  target = f"{d.targetKph:.0f}" if d.targetValid else "--"
  ai = f"{d.aiAccel:+.2f}" if d.aiValid else "--"
  accel = f"{d.aTarget:+.2f}" if d.aTargetValid else "--"
  error = f"{d.targetKph - d.sccKph:+.1f}" if d.targetValid and d.sccValid else "--"
  button = BUTTON_NAMES.get(d.button, "NONE")
  timing = f"WAIT:{d.waitMs}ms" if d.pending else (f"LAST:{d.responseMs}ms" if d.rxCount else "WAIT:0ms")
  return (f"MAX:{maximum} SCC:{scc} CAR:{d.carKph:.0f}",
          f"MPC:{plan} TGT:{target} GAP:{d.gapSetting}/{gap}",
          f"AI:{ai} aT:{accel}",
          f"BTN:{button} ERR:{error}",
          f"TX:{d.txCount} RX:{d.rxCount} {timing}",
          f"OP:{int(d.opEnabled)} SCC:{int(d.sccActive)} CA:{int(d.controlsAllowed)} {d.reason}")
