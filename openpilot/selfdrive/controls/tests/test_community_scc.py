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
