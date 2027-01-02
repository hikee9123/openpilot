import json
import unittest
from types import SimpleNamespace

from openpilot.selfdrive.ui.custom_settings import (button_target_speed, custom_setting_editable, debug_info_rows, migrate_lane_change_delay,
                                                   parse_custom_settings, update_custom_setting, vehicle_info_lines)


class FakeParams:
  def __init__(self, value=None):
    self.value = value

  def get(self, key):
    assert key == "CustomParam"
    return self.value

  def put(self, key, value, block=False):
    assert key == "CustomParam" and block
    self.value = value


class TestCustomSettings(unittest.TestCase):
  def test_scc_warning_reports_set_speed_and_latched_failure_independently(self):
    from openpilot.selfdrive.ui.custom_settings import scc_warning
    data = SimpleNamespace(sccButtonFailed=False, sccAboveMax=False, buttonTargetValid=False)
    self.assertEqual(scc_warning(data), "")
    data.sccAboveMax = True
    self.assertEqual(scc_warning(data), "SCC set speed above MAX")
    self.assertEqual(scc_warning(data, standstill=True), "SCC above MAX - adjustment paused while stopped")
    data.sccButtonFailed = True
    self.assertEqual(scc_warning(data), "SCC above MAX - auto adjustment stopped")
    data.buttonTargetValid = True
    self.assertEqual(scc_warning(data), "SCC set speed above MAX")
    data.sccAboveMax = False
    self.assertEqual(scc_warning(data), "SCC not responding - check set speed")

  def test_pending_max_is_display_only_and_requires_live_main(self):
    from openpilot.selfdrive.ui.custom_settings import driver_max_speed, preset_max_speed
    data = SimpleNamespace(supportedCars=["IG"], driverMaxSpeedKph=0, presetMaxSpeedKph=80)
    state = SimpleNamespace(carSCustom=data, cruiseState=SimpleNamespace(available=True))
    self.assertIsNone(driver_max_speed(state, True, True))
    self.assertEqual(preset_max_speed(state, True), 80)
    self.assertIsNone(preset_max_speed(state, False))
    state.cruiseState.available = False
    self.assertIsNone(preset_max_speed(state, True))
    state.cruiseState.available = True
    data.driverMaxSpeedKph = 45
    self.assertIsNone(preset_max_speed(state, True))
    data.driverMaxSpeedKph = 0
    for value in (0, 29, 146):
      data.presetMaxSpeedKph = value
      self.assertIsNone(preset_max_speed(state, True))

  def test_driver_maximum_is_independent_of_button_target(self):
    from openpilot.selfdrive.ui import custom_settings
    data = SimpleNamespace(supportedCars=['IG'], driverMaxSpeedKph=100, buttonTargetValid=False, buttonTargetKph=0)
    state = SimpleNamespace(carSCustom=data)
    self.assertIsNone(button_target_speed(state, True, True))
    self.assertEqual(custom_settings.driver_max_speed(state, True, True), 100)
    self.assertIsNone(custom_settings.driver_max_speed(state, False, True))
    self.assertIsNone(custom_settings.driver_max_speed(state, True, False))
    for value in (0, 29, 146):
      data.driverMaxSpeedKph = value
      self.assertIsNone(custom_settings.driver_max_speed(state, True, True))

  def test_button_target_requires_live_enabled_valid_data(self):
    data = SimpleNamespace(supportedCars=['IG'], buttonTargetValid=True, buttonTargetKph=75.4)
    state = SimpleNamespace(carSCustom=data)
    self.assertEqual(button_target_speed(state, True, True), 75.4)
    self.assertIsNone(button_target_speed(state, False, True))
    self.assertIsNone(button_target_speed(state, True, False))
    for value in (0, 29, 211, float('nan'), float('inf')):
      data.buttonTargetKph = value
      self.assertIsNone(button_target_speed(state, True, True))
    data.buttonTargetKph = 75
    data.buttonTargetValid = False
    self.assertIsNone(button_target_speed(state, True, True))
    data.buttonTargetValid = True
    data.supportedCars = []
    self.assertIsNone(button_target_speed(state, True, True))

  def test_display_and_vehicle_settings_always_editable(self):
    state = SimpleNamespace(started=True, ignition=True, engaged=True, custom_settings=parse_custom_settings(None))
    for key in ("ParamBrightness", "ParamAutoScreenOff", "ShowCarTracking", "ShowDebugMessage", "ShowSystemInfo",
                "tpms", "ShowLeadDistance", "ShowCruiseGap", "ShowVehicleDiagnostics"):
      with self.subTest(key=key):
        self.assertTrue(custom_setting_editable(key, state))

  def test_cruise_settings_require_standstill_and_disengagement(self):
    received = {"carState", "selfdriveState"}
    valid = received.copy()

    class FakeSM(dict):
      def all_checks(self, services):
        return valid.issuperset(services)

    car = SimpleNamespace(standstill=True, cruiseState=SimpleNamespace(enabled=False))
    state = SimpleNamespace(started=False, ignition=False, engaged=False, sm=FakeSM(carState=car),
                            received_since_started=received.__contains__, custom_settings=parse_custom_settings(None))

    def check(expected):
      for key in ("ParamCruiseMode", "ParamCruiseGap", "ParamCurveSpeedLimit", "ParamAutoEngage", "ParamGasSet5", "ParamAutoLaneChange"):
        with self.subTest(key=key):
          self.assertEqual(custom_setting_editable(key, state), expected)

    for key in ("ParamCruiseGap", "ParamAutoEngage"):
      self.assertFalse(custom_setting_editable(key, state))
    state.custom_settings["ParamCruiseMode"] = 1
    check(True)
    state.ignition = True
    check(False)
    state.started = True
    check(True)
    car.standstill = False
    check(False)
    car.standstill = True
    state.engaged = True
    check(False)
    state.engaged = False
    car.cruiseState.enabled = True
    check(False)
    car.cruiseState.enabled = False
    for signals in (received, valid):
      for service in ("carState", "selfdriveState"):
        signals.remove(service)
        check(False)
        signals.add(service)
    check(True)
    state.custom_settings["ParamCruiseMode"] = 0
    for key in ("ParamCruiseGap", "ParamAutoEngage"):
      self.assertFalse(custom_setting_editable(key, state))

  def test_safe_defaults_and_bad_input(self):
    for raw in (None, b'{bad', b'[]', '{"ParamCruiseMode": null}'):
      result = parse_custom_settings(raw)
      self.assertEqual(result["ParamCruiseMode"], 0)
      self.assertEqual(result["ParamAutoEngage"], 30)
      self.assertEqual(result["ParamAutoLaneChange"], 0)
      self.assertEqual(result["ParamGasSet5"], 0)

  def test_write_preserves_other_keys_and_clamps(self):
    params = FakeParams('{"other": 7, "ParamCruiseMode": 1}')
    result = update_custom_setting(params, "ParamCruiseGap", 999)
    self.assertEqual(result["ParamCruiseGap"], 4)
    self.assertEqual(result["ParamCruiseMode"], 1)
    self.assertEqual(json.loads(params.value)["other"], 7)
    with self.assertRaises(KeyError):
      update_custom_setting(params, "unexpected", 1)

  def test_lane_change_delay_normalization_and_migration(self):
    for original, expected in ((-10, 0), (0, 0), (1, 50), (24, 50), (30, 50), (74, 50), (75, 100),
                               (100, 100), (475, 500), (500, 500), (600, 500)):
      with self.subTest(original=original):
        params = FakeParams(json.dumps({"ParamAutoLaneChange": original, "other": 7}))
        self.assertEqual(parse_custom_settings(params.value)["ParamAutoLaneChange"], expected)
        migrate_lane_change_delay(params)
        self.assertEqual(json.loads(params.value), {"ParamAutoLaneChange": expected, "other": 7})
        self.assertEqual(update_custom_setting(params, "ParamAutoLaneChange", original)["ParamAutoLaneChange"], expected)
        self.assertEqual(json.loads(params.value)["ParamAutoLaneChange"], expected)

    for raw in (None, '{bad', '[]', '{"ParamAutoLaneChange": null}', '{}'):
      params = FakeParams(raw)
      migrate_lane_change_delay(params)
      self.assertEqual(params.value, raw)

  def test_vehicle_information_and_missing_values(self):
    tires = SimpleNamespace(fl=35., fr=34., rl=0., rr=float("nan"))
    data = SimpleNamespace(supportedCars=["IG"], tpms=tires, leadDistance=22., gapSet=3, breakPos=0.)
    state = SimpleNamespace(carSCustom=data)
    settings = parse_custom_settings('{"tpms":1,"ShowLeadDistance":1,"ShowCruiseGap":1,"ShowVehicleDiagnostics":1}')
    self.assertEqual(vehicle_info_lines(state, settings), ["TPMS raw FL 35  FR 34", "RL --  RR --", "Lead distance 22 m",
                                                           "Cruise gap 3", "Brake input 0"])
    data.supportedCars = []
    self.assertEqual(vehicle_info_lines(state, settings), [])

  def test_legacy_speed_candidate_setting_does_not_show_preview(self):
    state = SimpleNamespace(carSCustom=SimpleNamespace(supportedCars=["IG"], speedCandidateKph=85))
    settings = parse_custom_settings('{"ShowSpeedCandidate":1}')
    self.assertEqual(vehicle_info_lines(state, settings), [])

  def test_debug_rows_are_separate_from_vehicle_info(self):
    sample = SimpleNamespace(valid=True, shadowKph=86.4, sccKph=90, aTarget=-1., mpcKph=110)
    data = SimpleNamespace(supportedCars=["IG"], speedComparison=sample, buttonTargetValid=True, buttonTargetKph=100, gapSet=3,
                           alertTextMsg1="MD=1", alertTextMsg2="", alertTextMsg3="IG=1")
    state = SimpleNamespace(carSCustom=data, aEgo=-0.4)
    settings = parse_custom_settings('{"ShowCruiseGap":1}')
    self.assertEqual(debug_info_rows(state, settings), ((), ()))
    settings["ShowDebugMessage"] = 1
    self.assertEqual(vehicle_info_lines(state, settings), ["Cruise gap 3"])
    metrics, messages = debug_info_rows(state, settings)
    self.assertEqual(metrics, ("BTN 100.0   SIM 86.4 km/h", "SCC 90   MPC 110.0 km/h", "aT -1.00   aE -0.40 m/s²"))
    self.assertEqual(messages, ("MD=1", "", "IG=1"))
    sample.valid = False
    self.assertEqual(debug_info_rows(state, settings), ((), messages))
    sample.valid = True
    data.buttonTargetValid = False
    self.assertEqual(debug_info_rows(state, settings), ((), messages))
    data.buttonTargetValid = True
    data.alertTextMsg1 = data.alertTextMsg3 = ""
    self.assertEqual(debug_info_rows(state, settings), (metrics, ()))
    data.supportedCars = []
    self.assertEqual(debug_info_rows(state, settings), ((), ()))


if __name__ == "__main__":
  unittest.main()
