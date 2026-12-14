import math

import pytest

from openpilot.cereal import log
from openpilot.selfdrive.controls.lib.community_scc import community_target


class Messages(dict):
  valid = True

  def all_checks(self, services):
    return self.valid and all(s in self for s in services)


@pytest.fixture
def sm():
  data = Messages()
  for service in ("modelV2", "longitudinalPlan", "carState", "selfdriveState", "driverMonitoringState"):
    data[service] = log.Event.new_message().init(service)
  data["selfdriveState"].active = True
  data["carState"].vEgo = 25.
  data["carState"].cruiseState.speed = 25.
  data["longitudinalPlan"].speeds = [25.] * 16 + [20.]
  data["longitudinalPlan"].hasLead = True
  return data


def test_stock_scc_targets(sm):
  assert community_target(sm, 17) == 72
  sm["longitudinalPlan"].hasLead = False
  assert community_target(sm, 17) == 91  # controller still requires previous reduction
  sm["longitudinalPlan"].aTarget = -0.5
  assert community_target(sm, 17) == 90
  sm["modelV2"].action.desiredCurvature = 0.01
  assert community_target(sm, 17) == 70


@pytest.mark.parametrize("event", ["invalid", "inactive", "warning", "distracted", "lockout", "fcw", "stop", "empty", "short",
                                   "nan", "bad_accel", "bad_curvature", "zero", "slow"])
def test_blocked_inputs(sm, event):
  plan = sm["longitudinalPlan"]
  if event == "invalid":
    sm.valid = False
  elif event == "inactive":
    sm["selfdriveState"].active = False
  elif event == "warning":
    sm["driverMonitoringState"].alertLevel = 1
  elif event == "distracted":
    sm["driverMonitoringState"].visionPolicyState.isDistracted = True
  elif event == "lockout":
    sm["driverMonitoringState"].lockout = True
  elif event == "fcw":
    plan.fcw = True
  elif event == "stop":
    plan.shouldStop = True
  elif event == "empty":
    plan.speeds = []
  elif event == "short":
    plan.speeds = [20.]
  elif event == "nan":
    plan.speeds[3] = math.nan
  elif event == "bad_accel":
    plan.aTarget = math.nan
  elif event == "bad_curvature":
    sm["modelV2"].action.desiredCurvature = math.inf
  elif event == "zero":
    plan.speeds[16] = 0.
  else:
    sm["carState"].vEgo = 1.
  assert community_target(sm, 17) == 0


def test_curve_boundary_and_exit(sm):
  from openpilot.selfdrive.controls.lib.community_scc import CurveLimit
  curve = CurveLimit(70)
  sm["longitudinalPlan"].hasLead = False
  sm["modelV2"].action.desiredCurvature = .01
  for i, speed in enumerate([71, 70, 69.9, 70.1, 70]):
    sm["longitudinalPlan"].modelMonoTime = (i+1)*50_000_000
    sm["carState"].vEgo = speed / 3.6
    sm["carState"].cruiseState.speed = round(speed) / 3.6
    assert community_target(sm, 17, curve) == 70
  sm["modelV2"].action.desiredCurvature = 0
  for i in range(6, 26):
    sm["longitudinalPlan"].modelMonoTime = i*50_000_000
    assert community_target(sm, 17, curve) == 70
  sm["longitudinalPlan"].modelMonoTime = 1_300_000_000
  assert community_target(sm, 17, curve) == 71


@pytest.mark.parametrize(("setting", "target"), [(30, 48), (55, 55), (80, 80), (100, 91), (10, 70), (False, 70), (71, 70)])
def test_curve_setting(sm, setting, target):
  from openpilot.selfdrive.controls.lib.community_scc import CurveLimit
  sm["longitudinalPlan"].hasLead = False
  sm["modelV2"].action.desiredCurvature = .01
  assert community_target(sm, 17, CurveLimit(setting)) == target


@pytest.mark.parametrize(("enabled", "stopped", "should_stop", "resume"), [
  (True, True, False, True), (False, True, False, False), (True, False, False, False), (True, True, True, False)])
def test_resume_follows_stock_plan(sm, enabled, stopped, should_stop, resume):
  from openpilot.selfdrive.controls.lib.community_scc import stock_resume
  sm["carState"].cruiseState.standstill = stopped
  sm["longitudinalPlan"].shouldStop = should_stop
  assert stock_resume(enabled, sm["carState"], sm["longitudinalPlan"]) == resume


def test_panda_authority(sm):
  from openpilot.selfdrive.controls.lib.community_scc import panda_ready
  from opendbc.car.structs import CarParams
  cfg = CarParams.SafetyConfig(safetyModel="hyundaiCommunity", safetyParam=8192)
  panda = log.PandaState.new_message(safetyModel="hyundaiCommunity", safetyParam=8192, controlsAllowed=True)
  assert panda_ready(cfg, [panda])
  assert not panda_ready(cfg, [])
  for key, value in (("controlsAllowed", False), ("safetyParam", 4096), ("safetyModel", "hyundai"), ("safetyRxChecksInvalid", True)):
    old = getattr(panda, key)
    setattr(panda, key, value)
    assert not panda_ready(cfg, [panda])
    setattr(panda, key, old)


def test_curve_exit_requires_continuous_samples(sm):
  from openpilot.selfdrive.controls.lib.community_scc import CurveLimit
  curve = CurveLimit(70)
  assert curve.update(.01, 90, 1_000_000_000) == 70
  assert curve.update(0., 90, 1_050_000_000) == 70
  assert curve.update(0., 90, 5_000_000_000) == 70
