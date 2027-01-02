import json
import unittest
import time
from collections import deque
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

from opendbc.car import structs
from opendbc.custom import loger as trace1
from opendbc.car.hyundai.custom.carstate import CarStateCustom
from opendbc.car.hyundai.custom.carcontroller import CarControllerCustom
from opendbc.car.hyundai.custom.cruisebuttonctrl import CruiseButtonCtrl
from opendbc.car.hyundai.values import Buttons
from openpilot.cereal import log
from openpilot.cereal.services import SERVICE_LIST
from openpilot.selfdrive.ui.custom_params import VehicleInfo, debug_lines, parse_custom_settings, populate_custom_message, vehicle_info


class TestHyundaiCustomCompatibility(unittest.TestCase):
  def test_custom_buttons_require_enabled_controls(self):
    controller = object.__new__(CarControllerCustom)
    nc = MagicMock(spec=CruiseButtonCtrl)
    controller.NC = nc
    sends = []
    controller.create_button_messages(None, sends, SimpleNamespace(enabled=False), None, 0)
    nc.reset.assert_called_once()
    nc.update.assert_not_called()
    self.assertEqual(sends, [])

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

  def test_main_delay_follows_vehicle_timer(self):
    state = object.__new__(CarStateCustom)
    state.CP = SimpleNamespace(openpilotLongitudinalControl=False)
    state.sm = {"pandaStates": []}
    state.timer_init = 1
    state.oldCruiseStateEnabled = False
    ret = structs.CarState.new_message(gearShifter="drive")
    state.lfa_engage(ret)
    with structs.CarState.from_bytes(ret.to_bytes()) as decoded:
      self.assertTrue(decoded.carSCustom.mainEngageDelay)
      self.assertFalse(decoded.cruiseState.enabled)
    state.lfa_engage(ret)
    self.assertFalse(ret.carSCustom.mainEngageDelay)

  def test_missing_model_preserves_driver_inputs(self):
    state = object.__new__(CarStateCustom)
    state.sm = MagicMock()
    state.sm.all_checks.return_value = False
    state.autoLaneChange = 100
    state.leftLaneTime = state.rightLaneTime = 50
    state.lanechange_wait = 0
    ret = structs.CarState.new_message()
    ret.leftBlinker = True
    ret.steeringTorque = -3.0
    state._auto_lane_change(ret)
    self.assertEqual((ret.leftBlinker, ret.steeringTorque, ret.steeringPressed), (True, -3.0, False))
    self.assertEqual((state.lanechange_wait, state.leftLaneTime, state.rightLaneTime), (100, 0, 0))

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

    self.addCleanup(trace1.clear)
    trace1.printf1("override")
    trace1.printf4("four")
    trace1.printf6("six")
    state._send_debug(ret, SimpleNamespace(vl={}))
    self.assertEqual(ret.carSCustom.alertTextMsg1, "override")
    self.assertEqual(ret.carSCustom.alertTextMsg4, "four")
    self.assertEqual(ret.carSCustom.alertTextMsg6, "six")
    self.assertEqual(ret.carSCustom.alertTextMsg5, "")
    state.menu_debug = False
    disabled = structs.CarState.new_message()
    state._send_debug(disabled, SimpleNamespace(vl={}))
    self.assertEqual(debug_lines(disabled), [])

  def test_six_trace_slots_round_trip_separately_from_vehicle_info(self):
    self.addCleanup(trace1.clear)
    trace1.printf1("old")
    trace1.printf1("한글 1")
    trace1.printf2("two")
    trace1.printf3("3")
    trace1.printf4("four")
    trace1.printf5("5")
    trace1.printf6("six")
    ret = structs.CarState.new_message()
    trace1.write_to(ret.carSCustom)
    with structs.CarState.from_bytes(ret.to_bytes()) as decoded:
      self.assertEqual(debug_lines(decoded), [(1, "한글 1"), (2, "two"), (3, "3"), (4, "four"), (5, "5"), (6, "six")])
    ret.carSCustom.supportedCars = ["SONATA"]
    self.assertEqual(vehicle_info(ret, parse_custom_settings('{"ShowDebugMessage":1}')), VehicleInfo())
    trace1.clear()
    trace1.printf6("only six")
    trace1.write_to(ret.carSCustom)
    self.assertEqual(debug_lines(ret), [(6, "only six")])
    trace1.printf6("")
    trace1.write_to(ret.carSCustom)
    self.assertEqual(debug_lines(ret), [])

  def test_trace_line_is_bounded_and_can_restore_default(self):
    self.addCleanup(trace1.clear)
    ret = structs.CarState.new_message()
    trace1.printf1("")
    trace1.printf2("first\nsecond\x00")
    trace1.printf3("x" * 300)
    trace1.write_to(ret.carSCustom, ("default", "", ""))
    self.assertEqual(debug_lines(ret), [(2, "first second"), (3, "x" * 256)])
    trace1.printf1(None)
    trace1.write_to(ret.carSCustom, ("default", "", ""))
    self.assertEqual(ret.carSCustom.alertTextMsg1, "default")

  def test_canfd_trace_requires_live_enabled_settings(self):
    self.addCleanup(trace1.clear)
    state = object.__new__(CarStateCustom)
    sm = state.sm = MagicMock()
    sm.valid = {"uICustom": True}
    sm.recv_time = {"uICustom": time.monotonic()}
    sm.__getitem__.return_value.userInterface.showDebugMessage = 1
    trace1.printf6("CAN FD")
    ret = structs.CarState.new_message()
    state.send_canfd_trace(ret)
    self.assertEqual(debug_lines(ret), [(6, "CAN FD")])
    self.assertFalse(ret.carSCustom.supportedCars)
    sm.recv_time["uICustom"] -= 4
    ret = structs.CarState.new_message()
    state.send_canfd_trace(ret)
    self.assertEqual(debug_lines(ret), [])
    sm.recv_time["uICustom"] = time.monotonic()
    sm.__getitem__.return_value.userInterface.showDebugMessage = 0
    trace1.printf1("disabled")
    state.send_canfd_trace(ret)
    self.assertEqual(debug_lines(ret), [])
