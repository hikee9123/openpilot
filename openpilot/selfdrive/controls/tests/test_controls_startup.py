from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from opendbc.car.structs import car
from openpilot.cereal import log, messaging
from openpilot.selfdrive.car.card import Car
from openpilot.selfdrive.controls.controlsd import Controls


@pytest.mark.parametrize(("enabled", "should_stop", "resume"), [
  (False, False, False), (True, True, False), (True, False, True),
])
def test_first_publish(enabled, should_stop, resume):
  controls = Controls.__new__(Controls)
  controls.CP = car.CarParams(pcmCruise=True)
  controls.CP.lateralTuning.init("torque")
  controls.sm = messaging.SubMaster(["carState", "longitudinalPlan", "selfdriveState", "driverMonitoringState", "driverAssistance", "modelV2"])
  state = messaging.new_message("carState", valid=True)
  state.carState.canValid = True
  state.carState.cruiseState.standstill = True
  plan = messaging.new_message("longitudinalPlan", valid=True)
  plan.longitudinalPlan.shouldStop = should_stop
  controls.sm.update_msgs(1., [state.as_reader(), plan.as_reader()])
  controls.curvature = controls.desired_curvature = 0.
  controls.calibrated_pose = controls.community_cfg = None
  controls.LoC = SimpleNamespace(long_control_state=0, pid=SimpleNamespace(p=0., i=0., f=0.))
  sent = {}
  controls.pm = SimpleNamespace(send=sent.__setitem__)

  controls.publish(car.CarControl(enabled=enabled), log.ControlsState.LateralTorqueState())

  assert sent["controlsState"].valid and sent["carControl"].valid
  assert sent["carControl"].carControl.cruiseControl.resume == resume


@pytest.mark.parametrize("prior_command", [False, True])
def test_controls_ready_waits_for_first_fresh_valid_command(prior_command):
  vehicle = Car.__new__(Car)
  vehicle.CP = car.CarParams()
  vehicle.initialized_prev = False
  vehicle.sm = messaging.SubMaster(["carControl", "onroadEvents"])
  vehicle.can_callbacks = ()
  vehicle.can_log_mono_time = 0
  vehicle.CI = Mock()
  vehicle.CI.apply.return_value = (car.CarControl.Actuators(), [])
  vehicle.pm = Mock()
  params = {}
  vehicle.params = SimpleNamespace(put_bool=params.__setitem__)
  vehicle.state_update = lambda: (car.CarState(canValid=True), None)
  vehicle.state_publish = lambda cs, rd: None

  # selfdrived can finish initializing by timeout even if controlsd crashed.
  events = messaging.new_message("onroadEvents", 0, valid=True)
  command = messaging.new_message("carControl", valid=True)
  if prior_command:
    vehicle.sm.update_msgs(0.99, [command.as_reader()])
    vehicle.step()
    assert not params.get("ControlsReady")
  for t, messages in [(1., [events]), (1.01, [messaging.new_message("carControl")])]:
    vehicle.sm.update_msgs(t, [msg.as_reader() for msg in messages])
    vehicle.step()
    assert not params.get("ControlsReady")
    vehicle.CI.init.assert_not_called()
    vehicle.CI.apply.assert_not_called()

  vehicle.sm.update_msgs(1.02, [command.as_reader()])
  vehicle.step()
  assert params["ControlsReady"]
  vehicle.sm.update_msgs(1.03, [])
  vehicle.step()
  vehicle.sm.update_msgs(1.04, [command.as_reader()])
  vehicle.step()
  vehicle.CI.init.assert_called_once()
  assert vehicle.CI.apply.call_count == 3
