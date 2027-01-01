import unittest
from collections import deque
from types import SimpleNamespace
from unittest.mock import patch

from opendbc.car import structs
from opendbc.car.hyundai.custom.carstate import CarStateCustom
from opendbc.car.hyundai.values import Buttons
from opendbc.custom.params_json import read_json_file
from openpilot.cereal import log
from openpilot.cereal.services import SERVICE_LIST


class TestHyundaiCustomCompatibility(unittest.TestCase):
  def test_custom_params_json(self):
    with patch("opendbc.custom.params_json.Params") as params:
      for value, expected in ((None, {}), (b'{"ParamAutoEngage":40}', {"ParamAutoEngage": 40}),
                              (b'{invalid', {}), (b'[]', {})):
        params.return_value.get.return_value = value
        self.assertEqual(read_json_file("CustomParam"), expected)

  def test_ui_custom_message(self):
    self.assertIn("uICustom", SERVICE_LIST)
    event = log.Event.new_message()
    event.init("uICustom")
    event.uICustom.community.cruiseMode = 2
    event.uICustom.community.cruiseGap = 3
    with log.Event.from_bytes(event.to_bytes()) as decoded:
      self.assertEqual(decoded.which(), "uICustom")
      self.assertEqual(decoded.uICustom.community.cruiseMode, 2)
      self.assertEqual(decoded.uICustom.community.cruiseGap, 3)

  def test_custom_state_fields_and_button_deque(self):
    ret = structs.CarState.new_message()
    state = object.__new__(CarStateCustom)
    state.CS = SimpleNamespace(cruise_buttons=deque([Buttons.NONE, Buttons.SET_DECEL]),
                               out=SimpleNamespace(gasPressed=False))
    state.cars = ["IG HEV"]
    state.brakePos = 0.0
    state.lead_distance = 25.0
    state.gapSet = 2
    state._cencel_button = False
    state.acc_active = False
    state.menu_debug = 0
    cp = SimpleNamespace(vl={})

    self.assertEqual(state._current_cruise_button(), Buttons.SET_DECEL)
    state._update_vehicle_general_states(ret, cp, cp)
    state._send_debug(ret, cp)
    with structs.CarState.from_bytes(ret.to_bytes()) as decoded:
      self.assertEqual(decoded.carSCustom.leadDistance, 25.0)
      self.assertEqual(decoded.carSCustom.gapSet, 2)
      self.assertEqual(decoded.carSCustom.touched, 1)
      self.assertEqual(decoded.deprecated.engineRpm, 0.0)

  def test_current_gas_input_is_used(self):
    ret = structs.CarState.new_message()
    ret.gasPressed = True
    state = object.__new__(CarStateCustom)
    state.CS = SimpleNamespace(cruise_buttons=deque([Buttons.SET_DECEL]),
                               out=SimpleNamespace(gasPressed=False))
    state.prev_acc_active = True
    state.acc_active = True
    state.old_acc_active = True
    state._gas_pressed_prev = False
    state.cruise_set_speed_kph = 60.0
    state.VSetDis = 60.0
    state.clu_Vanz = 70.0
    state.cruise_buttons_time = 0
    state.prev_cruise_btn = Buttons.NONE
    state._cencel_button = True
    self.assertEqual(state._cruise_speed_button_logic(ret), 70.0)


if __name__ == "__main__":
  unittest.main()
