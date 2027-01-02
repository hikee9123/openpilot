import unittest
from pathlib import Path
from types import SimpleNamespace

from opendbc.car.hyundai.values import CAR
from opendbc.car.structs import car
from openpilot.selfdrive.car.car_events import CarEvents
from openpilot.selfdrive.selfdrived.alertmanager import AlertManager
from openpilot.selfdrive.selfdrived.events import Events, ET, EventName
from openpilot.selfdrive.selfdrived.selfdrived import SelfdriveD
from openpilot.selfdrive.selfdrived.state import StateMachine


class TestParkEngagement(unittest.TestCase):
  def test_main_in_park(self):
    cp = car.CarParams.new_message(brand="hyundai", carFingerprint=CAR.HYUNDAI_AZERA_HEV_6TH_GEN, pcmCruise=True,
                                   safetyConfigs=[{"safetyModel": "hyundaiCommunity"}])
    cs = car.CarState.new_message(canValid=True, gearShifter="park")
    sd = SimpleNamespace(CP=cp, initialized=True, enabled=False, events=Events(), state_machine=StateMachine(),
                         CS_prev=car.CarState.new_message(canValid=True, gearShifter="park"),
                         AM=AlertManager(), sm=SimpleNamespace(frame=1), is_metric=True, personality=1)
    car_events = CarEvents(cp)
    for previous, available, refusal in [(False, True, True), (True, True, False), (True, False, False)]:
      sd.AM = AlertManager()
      sd.CS_prev.cruiseState.available = previous
      cs.cruiseState.available = available
      sd.events = car_events.update(cs, sd.CS_prev, car.CarControl.new_message())
      assert EventName.wrongGear in sd.events.names
      assert sd.state_machine.update(sd.events) == (False, False)
      SelfdriveD.update_alerts(sd, cs)
      assert ("P단" in str(sd.AM.current_alert)) == refusal
      if refusal:
        alert = sd.AM.current_alert
        # The Korean fallback atlas only includes ASCII and characters in the translation catalog.
        catalog = Path(__file__).resolve().parents[2] / "ui/translations/app_ko.po"
        chars = set(catalog.read_text(encoding="utf-8")) | set(map(chr, range(32, 127)))
        assert not set(alert.alert_text_1 + alert.alert_text_2) - chars
      assert not sd.events.contains(ET.ENABLE)

    sd.events.add(EventName.buttonEnable)
    assert sd.state_machine.update(sd.events) == (False, False)
    assert ET.NO_ENTRY in sd.state_machine.current_alert_types
