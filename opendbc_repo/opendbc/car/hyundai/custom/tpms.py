import math


# 주행 로그에서 약 5 Hz로 수신됐다. 몇 개 프레임이 빠져도 표시가 흔들리지 않도록 한다.
TPMS_TIMEOUT_NS = 2_000_000_000
TPMS_SIGNALS = ("PRESSURE_FL", "PRESSURE_FR", "PRESSURE_RL", "PRESSURE_RR")


def tpms_values(cp, now_ns):
  """확인되지 않은 단위의 변환을 피하고 신선한 바퀴별 원시값만 전달한다."""
  # vl 접근은 동적 CAN 파서에서 메시지를 등록한다.
  try:
    values = cp.vl["TPMS11"]
    timestamps = cp.ts_nanos["TPMS11"]
    unit = values["UNIT"]
    unit_time = timestamps["UNIT"]
  except (KeyError, AttributeError, AssertionError):
    return (0.0,) * 4

  def fresh(timestamp):
    return timestamp > 0 and 0 <= now_ns - timestamp <= TPMS_TIMEOUT_NS

  # 로그에서 관찰된 UNIT 0만 원시값으로 표시한다. 단위는 아직 확정되지 않았다.
  if unit != 0 or not fresh(unit_time):
    return (0.0,) * 4

  result = []
  for signal in TPMS_SIGNALS:
    value = values.get(signal, 0.0)
    timestamp = timestamps.get(signal, 0)
    # 255는 초기 프레임에서 관찰된 무효 후보이므로 확정 전까지 표시하지 않는다.
    result.append(float(value) if fresh(timestamp) and math.isfinite(value) and 0 < value < 255 else 0.0)
  return tuple(result)
