import json
import unittest
from types import SimpleNamespace

from openpilot.selfdrive.ui.custom_settings import (button_target_speed, custom_setting_editable, migrate_lane_change_delay, parse_custom_settings,
                                                   update_custom_setting, vehicle_info_lines)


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

  def test_settings_locked_while_onroad_and_gap_locked_when_off(self):
    settings = parse_custom_settings(None)
    self.assertFalse(custom_setting_editable("ParamCruiseGap", False, False, settings))
    self.assertTrue(custom_setting_editable("ParamCruiseMode", False, False, settings))
    settings["ParamCruiseMode"] = 1
    self.assertTrue(custom_setting_editable("ParamCruiseGap", False, False, settings))
    self.assertFalse(custom_setting_editable("ParamCruiseMode", True, True, settings))
    self.assertFalse(custom_setting_editable("ParamCruiseMode", False, True, settings))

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

  def test_speed_comparison_is_debug_only(self):
    sample = SimpleNamespace(valid=True, shadowKph=86.4, sccKph=90, aTarget=-1., mpcKph=110)
    data = SimpleNamespace(supportedCars=["IG"], speedComparison=sample, buttonTargetValid=True, buttonTargetKph=100,
                           alertTextMsg1="diagnostic", alertTextMsg2="", alertTextMsg3="")
    state = SimpleNamespace(carSCustom=data, aEgo=-0.4)
    settings = parse_custom_settings(None)
    self.assertEqual(vehicle_info_lines(state, settings), [])
    settings["ShowDebugMessage"] = 1
    lines = vehicle_info_lines(state, settings)
    self.assertEqual(lines[0], "diagnostic")  # keep existing rows still when comparison is unavailable
    self.assertIn("BTN 100.0", lines[1])
    self.assertIn("SIM 86.4", lines[1])
    sample.valid = False
    self.assertEqual(vehicle_info_lines(state, settings), ["diagnostic"])


if __name__ == "__main__":
  unittest.main()
