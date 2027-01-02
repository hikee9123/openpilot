import math


# CLU11과 SCC12가 빠르게 반복 수신되는 로그를 기준으로 한 표시용 제한이다.
SIGNAL_TIMEOUT_NS = 1_000_000_000
CANDIDATE_TIMEOUT_NS = 5_000_000_000


class SpeedCandidate:
  """페달 해제 시 표시할 후보만 계산한다. 제어 목표나 CAN 송신에는 사용하지 않는다."""

  def __init__(self):
    self.gas_prev = False
    self.value = 0
    self.expires_ns = 0

  def update(self, gas, brake, regen, cp, cp_cruise, now_ns, blocked=False):
    released = self.gas_prev and not gas
    self.gas_prev = gas
    if gas or brake or regen or blocked or now_ns >= self.expires_ns:
      self.value = 0

    try:
      clu = cp.vl["CLU11"]
      clu_ts = cp.ts_nanos["CLU11"]
      gas_ts = cp.ts_nanos["E_EMS11"]["CR_Vcu_AccPedDep_Pos"]
      brake_ts = cp.ts_nanos["TCS13"]["DriverOverride"]
      scc = cp_cruise.vl["SCC12"]
      scc_ts = cp_cruise.ts_nanos["SCC12"]
      speed = float(clu["CF_Clu_Vanz"])
      unit = clu["CF_Clu_SPEED_UNIT"]
      mode = scc["ACCMode"]
      times = (clu_ts["CF_Clu_Vanz"], clu_ts["CF_Clu_SPEED_UNIT"], scc_ts["ACCMode"], gas_ts, brake_ts)
      fresh = all(t > 0 and 0 <= now_ns - t <= SIGNAL_TIMEOUT_NS for t in times)
    except (KeyError, AttributeError, AssertionError, TypeError, ValueError):
      fresh, speed, unit, mode = False, 0, None, None

    # 계기판 단위가 km/h이고 순정 SCC가 정상 또는 운전자 가속 상태일 때만 표시한다.
    valid = fresh and unit == 0 and mode in (1, 2) and math.isfinite(speed) and 35 <= speed <= 180
    if not valid or brake or regen or blocked:
      self.value = 0
    elif released:
      self.value = (math.floor(speed / 5) - 1) * 5
      self.expires_ns = now_ns + CANDIDATE_TIMEOUT_NS
    return self.value
