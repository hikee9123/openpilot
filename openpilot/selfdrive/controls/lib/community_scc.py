"""Advisory stock SCC set point, consumed only by the Hyundai Community controller."""
import math

from openpilot.common.constants import CV


class CurveLimit:
  def __init__(self, threshold):
    self.threshold = threshold if type(threshold) is int and threshold in range(30, 101, 5) else 70
    self.cap = 145.
    self.last_stamp = 0
    self.clear_since = None

  def update(self, curvature, ego, stamp):
    if not 0 <= stamp - self.last_stamp <= 200_000_000:
      self.clear_since = None
    self.last_stamp = stamp
    # Never restore solely because ego speed just fell below the entry threshold.
    safe = max(self.threshold, math.sqrt(1.8 / curvature) * CV.MS_TO_KPH) if curvature > 0 else math.inf
    if ego > self.threshold and safe < self.cap:
      self.cap = safe
      self.clear_since = None
    elif self.cap < 145:
      if safe < self.cap + 3:
        self.clear_since = None
      elif self.clear_since is None or stamp < self.clear_since:
        self.clear_since = stamp
      elif stamp - self.clear_since >= 1_000_000_000:
        self.cap = min(145., safe)
        self.clear_since = None
    return self.cap


def stock_resume(enabled, car, plan):
  return enabled and car.cruiseState.standstill and not plan.shouldStop


def panda_ready(cfg, pandas):
  return bool(pandas and pandas[0].safetyModel == cfg.safetyModel and pandas[0].safetyParam == cfg.safetyParam and
              pandas[0].controlsAllowed and not pandas[0].safetyRxChecksInvalid)


def community_target(sm, plan_length, curve=None):
  # The stock-SCC MPC trajectory models leads and does not include the driver's set speed.
  # The controller and Panda each bound restoration to the measured pre-reduction setting.
  if not sm.all_checks(["carState", "selfdriveState", "longitudinalPlan", "modelV2", "driverMonitoringState"]):
    return 0
  dm = sm["driverMonitoringState"]
  if dm.noResponseForceDecel or dm.lockout or dm.alertLevel != 0 or dm.visionPolicyState.isDistracted:
    return 0
  state, car, plan = sm["selfdriveState"], sm["carState"], sm["longitudinalPlan"]
  if (not state.active or state.alertSize != 0 or state.alertSound != 0 or plan.fcw or plan.shouldStop or
      len(plan.speeds) != plan_length or not math.isfinite(plan.aTarget) or not all(math.isfinite(v) and 0 <= v <= 80 for v in plan.speeds)):
    return 0
  curvature = abs(sm["modelV2"].action.desiredCurvature)
  speed = car.cruiseState.speed * CV.MS_TO_KPH
  ego = car.vEgo * CV.MS_TO_KPH
  if not (0 <= curvature <= 0.2 and 29.5 <= speed <= 145.5 and 30 <= ego <= 145):
    return 0

  # Retain the stock following controller. Adjust set speed only when there is a
  # sustained lead or curve constraint. Never use a zero/missing prediction as a speed.
  forecast = plan.speeds[-1] * CV.MS_TO_KPH
  if forecast < 30:
    return 0
  target = min(145., speed + 1., forecast if plan.hasLead else 145.)
  curve = curve or CurveLimit(70)
  target = min(target, curve.update(curvature, ego, plan.modelMonoTime))
  if plan.aTarget < -0.1 or ego < speed - 3:
    target = min(target, speed)
  return round(target)
