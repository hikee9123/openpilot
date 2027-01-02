"""Korean refusal reasons for Hyundai Community cruise MAIN requests."""
from opendbc.car.structs import car
from openpilot.cereal import log
from openpilot.common.korean_alerts import ALERT_CHARS as ALERT_CHARS, AlertText, REASONS as REASON_TEXT

E = log.OnroadEvent.EventName
REASONS = {E.schema.enumerants[name]: text for name, text in REASON_TEXT.items()}
TITLE = AlertText.TITLE.value
PARK = AlertText.PARK.value


def refusal_reason(event, cs, sm, speed, hint):
  reason = REASONS.get(event, AlertText.UNKNOWN.value)
  if event == E.wrongGear and cs.gearShifter == car.CarState.GearShifter.park:
    return PARK
  if event == E.resumeBlocked and hint is not None:
    return AlertText.RETRY.value if hint == AlertText.NO_RESPONSE else hint.value
  if event == E.belowEngageSpeed:
    return reason.format(speed=speed)
  if event == E.tooDistracted:
    dm = sm['driverMonitoringState']
    if dm.lockout:
      return AlertText.RESTART.value if dm.lockoutUntilRestart else AlertText.LOCKOUT.format(minutes=dm.lockoutMinutesRemaining)
  if event == E.posenetInvalid:
    velocity = sm['modelV2'].velocity.x
    return AlertText.SPEED_ERROR.format(error=cs.vEgo - velocity[0]) if len(velocity) else reason
  if event == E.paramsdTemporaryError:
    params = sm['vehicleParameters']
    if not params.angleOffsetValid:
      return AlertText.OFFSET.format(value=params.angleOffsetDeg)
    if not params.steerRatioValid:
      return AlertText.RATIO.format(value=params.steerRatio)
    if not params.stiffnessFactorValid:
      return AlertText.STIFFNESS.format(value=params.stiffnessFactor)
  return reason
