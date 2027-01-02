import json
import unittest
import time
from collections import deque
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

from opendbc.car import structs
from opendbc.car.hyundai.custom.carstate import CarStateCustom
from opendbc.car.hyundai.custom.carcontroller import CarControllerCustom
from opendbc.car.hyundai.custom.cruisebuttonctrl import CruiseButtonCtrl
from opendbc.car.hyundai.values import Buttons
from opendbc.custom.params_json import read_json_file
from openpilot.cereal import log
from openpilot.cereal.services import SERVICE_LIST
from openpilot.selfdrive.ui.custom_settings import parse_custom_settings, populate_custom_message


class TestHyundaiCustomCompatibility(unittest.TestCase):
  def test_custom_buttons_require_enabled_controls(self):
    controller = object.__new__(CarControllerCustom)
    controller.NC = SimpleNamespace(reset=Mock(), update=Mock())
    controller.gas_set = SimpleNamespace(inhibit=Mock())
    sends = []
    controller.create_button_messages(None, sends, SimpleNamespace(enabled=False), None, 0)
    controller.NC.reset.assert_called_once()
    controller.NC.update.assert_not_called()
    self.assertEqual(sends, [])

  def test_gas_set_crossing_sends_one_frame_and_waits_for_feedback(self):
    cp_config = SimpleNamespace(openpilotLongitudinalControl=False)
    controller = CarControllerCustom(cp_config)
    controller.NC = SimpleNamespace(reset=Mock(), update=Mock(return_value=None))
    now = 10_000_000_000
    clu = {'CF_Clu_Vanz': 84., 'CF_Clu_SPEED_UNIT': 0, 'CF_Clu_CruiseSwState': 0, 'CF_Clu_CruiseSwMain': 0}
    scc11, scc12 = {'VSetDis': 82., 'MainMode_ACC': 1}, {'ACCMode': 2}
    cp = SimpleNamespace(vl={'CLU11': clu, 'SCC11': scc11, 'SCC12': scc12}, ts_nanos={
      'CLU11': dict.fromkeys(clu, now), 'SCC11': dict.fromkeys(scc11, now), 'SCC12': dict.fromkeys(scc12, now),
      'E_EMS11': {'CR_Vcu_AccPedDep_Pos': now}, 'TCS13': {'DriverOverride': now}})
    custom = SimpleNamespace(gas_set_cp=cp, gas_set_cp_cruise=cp, gas_set_5=True, cruise_set_mode=1,
                             controlsAllowed=True, sm=SimpleNamespace(all_checks=lambda _: True))
    state = SimpleNamespace(customCS=custom, clu11={'CF_Clu_AliveCnt1': 7},
                            out=SimpleNamespace(gasPressed=False, brakePressed=False, regenBraking=False,
                                                cruiseState=SimpleNamespace(available=True)))
    cc = SimpleNamespace(enabled=True, cruiseControl=SimpleNamespace(cancel=False, resume=False))
    sends = []
    with patch('opendbc.car.hyundai.custom.carcontroller.time.monotonic_ns', return_value=now), \
         patch('opendbc.car.hyundai.custom.carcontroller.hyundaican.create_clu11', return_value=('SET',)) as pack:
      controller.create_button_messages(None, sends, cc, state, 0)
      state.out.gasPressed = True
      controller.create_button_messages(None, sends, cc, state, 1)
      clu['CF_Clu_Vanz'] = 85.5
      controller.create_button_messages(None, sends, cc, state, 2)
      controller.create_button_messages(None, sends, cc, state, 3)
      self.assertEqual(sends, [('SET',)])
      self.assertEqual(pack.call_args.args[1], 8)
      self.assertEqual(pack.call_args.args[3], Buttons.SET_DECEL)
      self.assertFalse(controller._gas_set_allowed(cc, state, now + 300_000_001)[0])
      clu['CF_Clu_SPEED_UNIT'] = 1
      self.assertFalse(controller._gas_set_allowed(cc, state, now)[0])
      clu['CF_Clu_SPEED_UNIT'] = 0
      state.out.brakePressed = True
      self.assertFalse(controller._gas_set_allowed(cc, state, now)[0])

  def test_unavailable_speed_plan_does_not_request_buttons(self):
    controller = CruiseButtonCtrl(SimpleNamespace(openpilotLongitudinalControl=False))
    controller.initialized = True
    custom = SimpleNamespace(cruise_set_mode=1, acc_active=True, cruiseGap=1, gapSet=1,
                             speed_plan_valid=False, speed_plan_kph=0.0)
    state = SimpleNamespace(customCS=custom, cruise_buttons=deque([Buttons.NONE]),
                            out=SimpleNamespace(brakePressed=False))
    self.assertIsNone(controller.update(None, state, 0))

  def test_button_target_reports_the_state_machine_target(self):
    controller = CruiseButtonCtrl(SimpleNamespace(openpilotLongitudinalControl=False))
    controller.initialized = True
    custom = SimpleNamespace(cruise_set_mode=1, acc_active=True, cruiseGap=2, gapSet=2,
                             speed_plan_valid=True, speed_plan_kph=75.4, VSetDis=90,
                             cruise_set_speed_kph=90)
    out = SimpleNamespace(brakePressed=False, gasPressed=False, cruiseState=SimpleNamespace(standstill=False))
    state = SimpleNamespace(customCS=custom, cruise_buttons=deque([Buttons.NONE]), out=out)
    controller.update(None, state, 0)
    self.assertEqual(controller.display_target_kph, 75.4)
    custom.speed_plan_kph = 70
    controller.update(None, state, 1)
    # The in-flight button state still compares against the previous target.
    self.assertEqual(controller.display_target_kph, 75.4)
    custom.gapSet = 3
    controller.update(None, state, 2)
    self.assertIsNone(controller.display_target_kph)
    custom.gapSet = 2
    custom.speed_plan_valid = False
    controller.update(None, state, 3)
    self.assertIsNone(controller.display_target_kph)

    controller.reset()
    custom.gapSet = 3
    controller.update(None, state, 4)
    self.assertEqual(controller.display_target_kph, 90)

  def test_auto_engage_does_not_repeat_each_frame(self):
    controller = CruiseButtonCtrl(SimpleNamespace(openpilotLongitudinalControl=False))
    controller.initialized = True
    custom = SimpleNamespace(cruise_set_mode=1, acc_active=False, autoEngage=40, _cencel_button=False,
                             cruiseGap=1, gapSet=1, clu_Vanz=60)
    state = SimpleNamespace(customCS=custom, out=SimpleNamespace(brakePressed=False, gasPressed=True))
    self.assertEqual(controller.update(None, state, 0), Buttons.SET_DECEL)
    self.assertIsNone(controller.update(None, state, 1))
    self.assertEqual(controller.wait_accsafety, controller.ACC_SAFETY_INIT_INACTIVE - 1)

  def test_speed_plan_requires_valid_live_message(self):
    state = object.__new__(CarStateCustom)
    model = SimpleNamespace(meta=SimpleNamespace(laneChangeState=0), laneLineProbs=[],
                            action=SimpleNamespace(desiredCurvature=0.0), position=None)
    sm = MagicMock()
    sm.updated = {"uICustom": False}
    sm.valid = {"uICustom": False}
    sm.__getitem__ = Mock(side_effect=lambda key: {"longitudinalPlan": SimpleNamespace(speeds=[20.0]), "modelV2": model}[key])
    state.sm = sm
    state.CP = SimpleNamespace(wheelbase=2.8)
    state.clu_Vanz, state.curveSpeedLimit = 0.0, 70.0
    sm.all_checks.return_value = False
    state._update_from_submaster()
    self.assertFalse(state.speed_plan_valid)
    self.assertEqual(state.speed_plan_kph, 0.0)
    sm.all_checks.return_value = True
    state._update_from_submaster()
    self.assertTrue(state.speed_plan_valid)
    self.assertAlmostEqual(state.speed_plan_kph, 72.0)

  def test_ui_message_updates_custom_vehicle_settings(self):
    event = log.Event.new_message()
    event.init("uICustom")
    settings = parse_custom_settings('{"ParamCruiseMode":2,"ParamCruiseGap":3,"ParamAutoEngage":50,"ParamAutoLaneChange":30,"ParamGasSet5":1}')
    populate_custom_message(event, settings)
    model = SimpleNamespace(meta=SimpleNamespace(laneChangeState=0), laneLineProbs=[],
                            action=SimpleNamespace(desiredCurvature=0.0), position=None)
    sm = MagicMock()
    sm.updated = {"uICustom": True}
    sm.valid = {"uICustom": True}
    sm.recv_time = {"uICustom": time.monotonic()}
    sm.all_checks.return_value = False
    sm.__getitem__.side_effect = lambda key: {"longitudinalPlan": SimpleNamespace(speeds=[]),
                                              "modelV2": model, "uICustom": event.uICustom}[key]
    state = object.__new__(CarStateCustom)
    state.sm = sm
    state.CP = SimpleNamespace(wheelbase=2.8)
    state.clu_Vanz, state.curveSpeedLimit = 0.0, 70.0
    state.cruise_set_mode, state.cruiseGap = 0, 0
    state.autoEngage, state.autoLaneChange = 30, 0
    state._update_from_submaster()
    self.assertEqual((state.cruise_set_mode, state.cruiseGap, state.autoEngage, state.autoLaneChange), (2, 3, 50, 50))
    self.assertTrue(state.gas_set_5)
    sm.updated["uICustom"] = False
    sm.recv_time["uICustom"] -= 4.0
    state._update_from_submaster()
    self.assertEqual((state.cruise_set_mode, state.autoEngage, state.autoLaneChange), (0, 30, 0))
    self.assertFalse(state.gas_set_5)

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
    settings = parse_custom_settings(json.dumps({"ParamCruiseMode": 2, "ParamCruiseGap": 3, "ParamAutoEngage": 50,
                                                 "ParamAutoLaneChange": 30, "ShowDebugMessage": 1, "ParamBrightness": -5}))
    populate_custom_message(event, settings)
    with log.Event.from_bytes(event.to_bytes()) as decoded:
      self.assertEqual(decoded.which(), "uICustom")
      self.assertEqual(decoded.uICustom.community.cruiseMode, 2)
      self.assertEqual(decoded.uICustom.community.cruiseGap, 3)
      self.assertEqual(decoded.uICustom.community.autoEngage, 50)
      self.assertEqual(decoded.uICustom.community.autoLaneChange, 50)
      self.assertEqual(decoded.uICustom.userInterface.showDebugMessage, 1)
      self.assertEqual(decoded.uICustom.userInterface.brightness, -5)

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
    state.speed_candidate_kph = 85
    now = time.monotonic_ns()
    signals = {"UNIT": 0, "PRESSURE_FL": 38, "PRESSURE_FR": 37, "PRESSURE_RL": 255, "PRESSURE_RR": 0}
    cp = SimpleNamespace(vl={"TPMS11": signals}, ts_nanos={"TPMS11": dict.fromkeys(signals, now)})

    self.assertEqual(state._current_cruise_button(), Buttons.SET_DECEL)
    state._update_vehicle_general_states(ret, cp, cp)
    state._send_debug(ret, cp)
    with structs.CarState.from_bytes(ret.to_bytes()) as decoded:
      self.assertEqual(decoded.carSCustom.leadDistance, 25.0)
      self.assertEqual(decoded.carSCustom.gapSet, 2)
      self.assertEqual(decoded.carSCustom.touched, 1)
      self.assertEqual(decoded.carSCustom.speedCandidateKph, 85)
      self.assertEqual((decoded.carSCustom.tpms.fl, decoded.carSCustom.tpms.fr,
                        decoded.carSCustom.tpms.rl, decoded.carSCustom.tpms.rr), (38., 37., 0., 0.))
      self.assertEqual(decoded.deprecated.engineRpm, 0.0)

  def test_debug_text_is_attached_to_vehicle_message(self):
    ret = structs.CarState.new_message()
    state = object.__new__(CarStateCustom)
    state.CS = SimpleNamespace(cruise_buttons=deque([Buttons.NONE]))
    state.cars = ["IG HEV"]
    state.brakePos = state.lead_distance = 0.0
    state.gapSet = 0
    state._cencel_button = False
    state.acc_active = False
    state.menu_debug = 1
    state.speed_candidate_kph = 0
    state.control_mode = state.controlsAllowed = 0
    state.steeringAngle = 0.0
    state.mainMode_ACC = False
    state._send_debug(ret, SimpleNamespace(vl={}))
    self.assertTrue(ret.carSCustom.alertTextMsg1)
    self.assertTrue(ret.carSCustom.alertTextMsg2)
    self.assertTrue(ret.carSCustom.alertTextMsg3)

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
