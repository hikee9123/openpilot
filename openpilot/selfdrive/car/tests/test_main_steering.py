import pytest

from opendbc.car import structs
from opendbc.car.hyundai.community import configure_community
from opendbc.car.hyundai.interface import CarInterface
from opendbc.car.hyundai.values import CAR
from openpilot.selfdrive.car.car_events import CarEvents
from openpilot.selfdrive.selfdrived.state import StateMachine


@pytest.mark.parametrize("event", ["off", "cancel", "brake", "doorOpen", "seatbeltUnlatched", "parkingBrake", "gear", "pcm",
                                   "startup", "timeout", "no_button", "disabled", "early", "invalid", "blocked", "unrequested_pcm"])
def test_main_steering_events(event):
  cp = CarInterface.get_non_essential_params(CAR.HYUNDAI_SONATA)
  assert configure_community(cp, 4)
  if event != "disabled":
    cp.safetyConfigs[0].safetyParam |= 0x4000
  events = CarEvents(cp)
  machine = StateMachine()
  prev = structs.CarState()
  cc = structs.CarControl()

  def update(main, button=None, pcm=False, **kwargs):
    nonlocal prev
    cs = structs.CarState(canValid=True, vEgo=20., gearShifter="drive", blockPcmEnable=False,
                          cruiseState={"available": main, "enabled": pcm})
    if button:
      cs.buttonEvents = [{"type": button, "pressed": True}]
    for name, value in kwargs.items():
      setattr(cs, name, value)
    cc.enabled, cc.latActive = machine.update(events.update(cs, prev, cc))
    assert cs.cruiseState.enabled == pcm
    prev = cs
    return cc.latActive

  for _ in range(20 if event == "early" else 510):
    assert not update(event == "startup")
  assert not update(event == "startup", None if event == "no_button" else "mainCruise")
  if event == "timeout":
    for _ in range(20):
      assert not update(False)
  if event in ("disabled", "early", "timeout", "no_button", "startup", "invalid", "blocked"):
    assert not update(True, canValid=event != "invalid", blockPcmEnable=event == "blocked")
    assert not update(True)
    return
  assert update(True)
  assert update(True)
  if event == "pcm":
    assert update(True, "decelCruise", pcm=True)
    assert not update(True)
  elif event == "unrequested_pcm":
    assert not update(True, pcm=True, blockPcmEnable=True)
  elif event == "cancel":
    assert not update(True, "cancel")
  elif event == "off":
    assert not update(False)
  else:
    change = {"gearShifter": "park"} if event == "gear" else {"brakePressed" if event == "brake" else event: True}
    assert not update(True, **change)
  assert not update(True)


@pytest.mark.parametrize("gap", [0, 1, 4])
def test_main_config_is_independent_of_speed_buttons(gap):
  cp = CarInterface.get_non_essential_params(CAR.HYUNDAI_SONATA)
  assert configure_community(cp, gap, main_steering=True)
  assert cp.safetyConfigs[0].safetyParam == 0x4000 | (gap << 11)
  for car in (CAR.HYUNDAI_IONIQ_5, CAR.HYUNDAI_SONATA):
    cp = CarInterface.get_non_essential_params(car)
    if car == CAR.HYUNDAI_SONATA:
      cp.openpilotLongitudinalControl = True
    assert not configure_community(cp, gap, main_steering=True)
