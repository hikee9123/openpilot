import json
import unittest
from types import SimpleNamespace

from openpilot.selfdrive.ui.custom_params import (VehicleInfo, button_target_speed, custom_setting_editable, migrate_lane_change_delay, parse_custom_settings,
                                                   update_custom_setting, vehicle_info)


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
    self.assertEqual(json.loads(params.value or "")["other"], 7)
    with self.assertRaises(KeyError):
      update_custom_setting(params, "unexpected", 1)

  def test_lane_change_delay_normalization_and_migration(self):
    for original, expected in ((-10, 0), (0, 0), (1, 50), (24, 50), (30, 50), (74, 50), (75, 100),
                               (100, 100), (475, 500), (500, 500), (600, 500)):
      with self.subTest(original=original):
        params = FakeParams(json.dumps({"ParamAutoLaneChange": original, "other": 7}))
        self.assertEqual(parse_custom_settings(params.value)["ParamAutoLaneChange"], expected)
        migrate_lane_change_delay(params)
        self.assertEqual(json.loads(params.value or ""), {"ParamAutoLaneChange": expected, "other": 7})
        self.assertEqual(update_custom_setting(params, "ParamAutoLaneChange", original)["ParamAutoLaneChange"], expected)
        self.assertEqual(json.loads(params.value or "")["ParamAutoLaneChange"], expected)

    for raw in (None, '{bad', '[]', '{"ParamAutoLaneChange": null}', '{}'):
      params = FakeParams(raw)
      migrate_lane_change_delay(params)
      self.assertEqual(params.value, raw)

  def test_vehicle_information_and_missing_values(self):
    tires = SimpleNamespace(fl=35., fr=34., rl=0., rr=float("nan"))
    data = SimpleNamespace(supportedCars=["IG"], tpms=tires, leadDistance=22., gapSet=3, breakPos=0.)
    state = SimpleNamespace(carSCustom=data)
    settings = parse_custom_settings('{"tpms":1,"ShowLeadDistance":1,"ShowCruiseGap":1,"ShowVehicleDiagnostics":1}')
    display = vehicle_info(state, settings)
    self.assertEqual((display.lead, display.gap, display.brake), ("22", "3", "0"))
    self.assertEqual(display.tires, ("35", "34", "--", "--"))
    data.supportedCars = []
    self.assertEqual(vehicle_info(state, settings), VehicleInfo())

  def test_tire_order_and_unavailable_readings(self):
    tires = SimpleNamespace(fl=36., fr=37., rl=33., rr=34.)
    data = SimpleNamespace(supportedCars=["IG"], tpms=tires, leadDistance=float("inf"), gapSet=5, breakPos=float("nan"))
    settings = parse_custom_settings('{"tpms":1,"ShowLeadDistance":1,"ShowCruiseGap":1,"ShowVehicleDiagnostics":1}')
    display = vehicle_info(SimpleNamespace(carSCustom=data), settings)
    self.assertEqual(display.tires, ("36", "37", "33", "34"))
    self.assertEqual((display.lead, display.gap, display.brake), ("--", "--", "--"))

  def test_preview_only_has_placeholders_for_selected_fields(self):
    display = vehicle_info(None, parse_custom_settings('{"tpms":1,"ShowCruiseGap":1}'))
    self.assertEqual(display.tires, ("--", "--", "--", "--"))
    self.assertEqual(display.gap, "--")
    self.assertIsNone(display.lead)
    self.assertIsNone(display.brake)

  def test_legacy_speed_candidate_setting_does_not_show_preview(self):
    state = SimpleNamespace(carSCustom=SimpleNamespace(supportedCars=["IG"], speedCandidateKph=85))
    settings = parse_custom_settings('{"ShowSpeedCandidate":1}')
    self.assertEqual(vehicle_info(state, settings), VehicleInfo())


if __name__ == "__main__":
  unittest.main()
