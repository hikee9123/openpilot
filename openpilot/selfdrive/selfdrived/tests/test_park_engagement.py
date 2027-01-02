import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock

from opendbc.car.hyundai.values import CAR
from opendbc.car.structs import car
from openpilot.selfdrive.car.car_events import CarEvents
from openpilot.selfdrive.selfdrived.alertmanager import AlertManager
from openpilot.selfdrive.selfdrived import no_entry_ko
from openpilot.selfdrive.selfdrived.events import AudibleAlert, EVENTS, Events, ET, EventName
from openpilot.selfdrive.selfdrived.selfdrived import SelfdriveD
from openpilot.selfdrive.selfdrived.state import StateMachine
from openpilot.selfdrive.selfdrived.main_engagement import MainRequest


class TestParkEngagement(unittest.TestCase):
  def test_main_in_park(self):
    cp = car.CarParams.new_message(brand="hyundai", carFingerprint=CAR.HYUNDAI_AZERA_HEV_6TH_GEN, pcmCruise=True,
                                   safetyConfigs=[{"safetyModel": "hyundaiCommunity"}])
    cs = car.CarState.new_message(canValid=True, gearShifter="park")
    sd = SimpleNamespace(CP=cp, initialized=True, enabled=False, events=Events(), state_machine=StateMachine(),
                         CS_prev=car.CarState.new_message(canValid=True, gearShifter="park"),
                         AM=AlertManager(), sm=SimpleNamespace(frame=1), is_metric=True, personality=1,
                         main_request=MainRequest())
    car_events = CarEvents(cp)
    for previous, available, refusal in [(False, True, True), (True, True, False), (True, False, False)]:
      sd.AM = AlertManager()
      sd.CS_prev.cruiseState.available = previous
      cs.cruiseState.available = available
      sd.events = car_events.update(cs, sd.CS_prev, car.CarControl.new_message())
      assert EventName.wrongGear in sd.events.names
      SelfdriveD.update_engagement(sd, cs)
      assert not sd.enabled and not sd.active
      SelfdriveD.update_alerts(sd, cs)
      assert ("P단" in str(sd.AM.current_alert)) == refusal
      if refusal:
        alert = sd.AM.current_alert
        chars = no_entry_ko.ALERT_CHARS | set(map(chr, range(32, 127)))
        assert not set(alert.alert_text_1 + alert.alert_text_2) - chars
      assert not sd.events.contains(ET.ENABLE)

    sd.events.add(EventName.buttonEnable)
    assert sd.state_machine.update(sd.events) == (False, False)
    assert ET.NO_ENTRY in sd.state_machine.current_alert_types

  def make_driver(self):
    sd = SelfdriveD.__new__(SelfdriveD)
    sd.CP = car.CarParams.new_message(brand="hyundai", carFingerprint=CAR.HYUNDAI_AZERA_HEV_6TH_GEN, pcmCruise=True,
                                      safetyConfigs=[{"safetyModel": "hyundaiCommunity"}])
    sd.CS_prev = car.CarState.new_message(canValid=True, gearShifter="drive")
    sd.main_request = MainRequest()
    sd.initialized = True
    sd.enabled = sd.active = False
    sd.events, sd.state_machine, sd.AM = Events(), StateMachine(), AlertManager()
    sd.sm, sd.is_metric, sd.personality = MagicMock(frame=1), True, 1
    sd.sm.__getitem__.return_value.lockout = False
    cs = car.CarState.new_message(canValid=True, gearShifter="drive")
    cs.cruiseState.available = True
    return sd, cs

  def test_all_no_entry_alerts(self):
    reasons = {e for e, types in EVENTS.items() if ET.NO_ENTRY in types}
    assert set(no_entry_ko.REASONS) == reasons
    for event in reasons:
      with self.subTest(event=event):
        sd, cs = self.make_driver()
        sd.events.add(event)
        sd.update_engagement(cs)
        assert not sd.enabled and not sd.active and sd.main_request.blocked
        assert sd.main_request.changed
        assert not sd.events.contains(ET.ENABLE)
        args = [sd.CP, cs, sd.sm, True, 0, 1]
        original, = sd.events.create_alerts([ET.NO_ENTRY], args)
        alert, = sd.events.create_alerts([ET.NO_ENTRY], args, korean_no_entry=True)
        assert no_entry_ko.TITLE in (alert.alert_text_1, alert.alert_text_2)
        assert (original.priority, original.visual_alert, original.audible_alert) == (alert.priority, alert.visual_alert, alert.audible_alert)
        assert all(c in no_entry_ko.ALERT_CHARS for c in str(alert) if '가' <= c <= '힣')

  def test_retry_after_seatbelt_refusal(self):
    sd, cs = self.make_driver()
    car_events = CarEvents(sd.CP)
    for main, belt_open, pcm, enabled in [(True, True, False, False), (True, False, True, False),
                                           (False, False, False, False), (True, False, True, True)]:
      cs.cruiseState.available = main
      cs.cruiseState.enabled = pcm
      cs.seatbeltUnlatched = belt_open
      sd.events = car_events.update(cs, sd.CS_prev, car.CarControl.new_message())
      sd.update_engagement(cs)
      sd.update_alerts(cs)
      assert sd.enabled == enabled and sd.active == enabled
      if belt_open:
        assert "안전벨트" in str(sd.AM.current_alert)
      if main and not belt_open and not enabled:
        assert EventName.resumeBlocked in sd.events.names
      sd.CS_prev = cs.as_reader().as_builder()
      sd.sm.frame += 1

  def test_simultaneous_enable_and_fault(self):
    sd, cs = self.make_driver()
    sd.events.add(EventName.doorOpen)
    sd.events.add(EventName.pcmEnable)
    sd.update_engagement(cs)
    sd.update_alerts(cs)
    assert not sd.enabled and sd.state_machine.current_alert_types.count(ET.NO_ENTRY) == 1
    assert "차량 문" in str(sd.AM.current_alert)

  def test_non_community_unchanged(self):
    sd, cs = self.make_driver()
    sd.main_request = None
    sd.events.add(EventName.seatbeltNotLatched)
    sd.update_engagement(cs)
    assert ET.NO_ENTRY not in sd.state_machine.current_alert_types
    sd.events.add(EventName.pcmEnable)
    sd.update_engagement(cs)
    sd.update_alerts(cs)
    assert "Seatbelt Unlatched" in str(sd.AM.current_alert)

  def test_initializing_and_main_held(self):
    sd, cs = self.make_driver()
    sd.initialized = False
    sd.events.add(EventName.selfdriveInitializing)
    sd.update_engagement(cs)
    sd.update_alerts(cs)
    assert not sd.enabled and "초기화" in str(sd.AM.current_alert)
    sd.initialized = True
    sd.CS_prev.cruiseState.available = True
    sd.events.clear()
    sd.events.add(EventName.pcmEnable)
    sd.update_engagement(cs)
    assert not sd.enabled

  def test_warning_only_does_not_block(self):
    sd, cs = self.make_driver()
    sd.events.add(EventName.belowSteerSpeed)
    sd.events.add(EventName.pcmEnable)
    sd.update_engagement(cs)
    assert sd.enabled and not sd.main_request.blocked

  def test_priority_and_critical_alerts(self):
    sd, cs = self.make_driver()
    cs.gearShifter = "park"
    sd.events.add(EventName.wrongGear)
    sd.events.add(EventName.seatbeltNotLatched)
    sd.update_engagement(cs)
    sd.update_alerts(cs)
    assert "P단" in str(sd.AM.current_alert)
    sd.events.add(EventName.stockAeb)
    sd.update_engagement(cs)
    sd.update_alerts(cs)
    assert sd.AM.current_alert.alert_type == "stockAeb/permanent"

  def test_retry_prompt_without_new_enable_and_no_repeat(self):
    sd, cs = self.make_driver()
    sd.events.add(EventName.seatbeltNotLatched)
    sd.update_engagement(cs)
    sd.update_alerts(cs)
    self.assertIn("안전벨트", str(sd.AM.current_alert))
    sd.CS_prev = cs.as_reader().as_builder()
    sd.events.clear()
    sd.sm.frame += 1
    sd.update_engagement(cs)
    sd.update_alerts(cs)
    self.assertIn("MAIN을 껐다가 다시 켜세요", str(sd.AM.current_alert))
    self.assertEqual(sd.AM.current_alert.audible_alert, AudibleAlert.none)
    sd.events.clear()
    sd.sm.frame += 310
    sd.update_engagement(cs)
    sd.update_alerts(cs)
    self.assertFalse(sd.AM.current_alert.alert_type)
    self.assertFalse(sd.enabled)

  def test_main_during_vehicle_delay(self):
    sd, cs = self.make_driver()
    cs.carSCustom.mainEngageDelay = True
    sd.update_engagement(cs)
    sd.update_alerts(cs)
    self.assertIn("준비 중", str(sd.AM.current_alert))
    sd.CS_prev = cs.as_reader().as_builder()
    cs.carSCustom.mainEngageDelay = False
    sd.events.clear()
    sd.events.add(EventName.pcmEnable)
    sd.sm.frame += 1
    sd.update_engagement(cs)
    sd.update_alerts(cs)
    self.assertFalse(sd.enabled)
    self.assertIn("MAIN", str(sd.AM.current_alert))

  def test_no_response_and_main_off(self):
    sd, cs = self.make_driver()
    sd.update_engagement(cs)
    sd.update_alerts(cs)
    self.assertFalse(sd.AM.current_alert.alert_type)
    sd.CS_prev = cs.as_reader().as_builder()
    sd.sm.frame += 51
    sd.update_engagement(cs)
    sd.update_alerts(cs)
    self.assertIn("MAIN", str(sd.AM.current_alert))
    self.assertIn("요청을 확인할 수 없습니다", str(sd.AM.current_alert))
    self.assertEqual(sd.AM.current_alert.audible_alert, AudibleAlert.refuse)
    cs.cruiseState.available = False
    sd.events.clear()
    sd.events.add(EventName.wrongCarMode)
    sd.sm.frame += 1
    sd.update_engagement(cs)
    sd.update_alerts(cs)
    self.assertFalse(sd.AM.current_alert.alert_type)

  def test_main_off_preserves_unrelated_refusal(self):
    sd, cs = self.make_driver()
    cs.cruiseState.available = False
    sd.events.add(EventName.buttonEnable)
    sd.events.add(EventName.wrongCarMode)
    sd.update_engagement(cs)
    sd.update_alerts(cs)
    self.assertIn("메인 버튼", str(sd.AM.current_alert))

  def test_delayed_enable_before_timeout(self):
    sd, cs = self.make_driver()
    sd.update_engagement(cs)
    sd.CS_prev = cs.as_reader().as_builder()
    sd.sm.frame += 2
    sd.events.add(EventName.pcmEnable)
    sd.update_engagement(cs)
    self.assertTrue(sd.enabled)

  def test_invalid_can_cannot_clear_refusal(self):
    sd, cs = self.make_driver()
    sd.events.add(EventName.doorOpen)
    sd.update_engagement(cs)
    cs.canValid = False
    sd.events.clear()
    sd.update_engagement(cs)
    sd.update_alerts(cs)
    self.assertNotIn("MAIN", str(sd.AM.current_alert))
    sd.CS_prev = cs.as_reader().as_builder()
    cs.canValid = True
    sd.events.clear()
    sd.events.add(EventName.pcmEnable)
    sd.update_engagement(cs)
    self.assertFalse(sd.enabled)

  def test_wait_for_vehicle_before_retrying(self):
    sd, cs = self.make_driver()
    sd.events.add(EventName.seatbeltNotLatched)
    cs.carSCustom.mainEngageDelay = True
    sd.update_engagement(cs)
    sd.update_alerts(cs)
    self.assertIn("안전벨트", str(sd.AM.current_alert))
    sd.CS_prev = cs.as_reader().as_builder()
    sd.events.clear()
    sd.sm.frame += 1
    sd.update_engagement(cs)
    sd.update_alerts(cs)
    self.assertIn("준비 중", str(sd.AM.current_alert))
    self.assertEqual(sd.AM.current_alert.audible_alert, AudibleAlert.none)

  def test_can_loss_clears_retry_hint_and_keeps_interlock(self):
    sd, cs = self.make_driver()
    sd.events.add(EventName.doorOpen)
    sd.update_engagement(cs)
    sd.update_alerts(cs)
    sd.CS_prev = cs.as_reader().as_builder()
    sd.events.clear()
    sd.sm.frame += 1
    sd.update_engagement(cs)
    sd.update_alerts(cs)
    self.assertIn("MAIN", str(sd.AM.current_alert))
    cs.canValid = False
    sd.events.clear()
    sd.events.add(EventName.canError)
    sd.sm.frame += 1
    sd.update_engagement(cs)
    sd.update_alerts(cs)
    self.assertNotIn("MAIN", str(sd.AM.current_alert))
    self.assertTrue(sd.main_request.blocked)
