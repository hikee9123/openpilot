import json
import unittest
import time
from collections import defaultdict, deque
from itertools import pairwise
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

from opendbc.can import CANPacker
from opendbc.car import Bus, structs
from opendbc.car.hyundai.custom.carstate import CarStateCustom
from opendbc.car.hyundai.custom.carcontroller import CarControllerCustom
from opendbc.car.hyundai.custom.cruisebuttonctrl import CruiseButtonCtrl
from opendbc.car.hyundai.values import Buttons, CAR, DBC
from opendbc.custom.params_json import read_json_file
from openpilot.cereal import log
from openpilot.cereal.services import SERVICE_LIST
from openpilot.selfdrive.ui.custom_settings import parse_custom_settings, populate_custom_message


class TestDriverMaximum(unittest.TestCase):
  def setUp(self):
    self.cp = SimpleNamespace(openpilotLongitudinalControl=False)
    self.out = structs.CarState.new_message()
    self.out.cruiseState.available = True
    self.cs = SimpleNamespace(cruise_buttons=deque([Buttons.NONE]), out=self.out, is_metric=True)
    with patch("opendbc.car.hyundai.custom.carstate.messaging.SubMaster"), patch("opendbc.car.hyundai.custom.carstate.Params"), \
         patch("opendbc.car.hyundai.custom.carstate.read_json_file", return_value={}):
      self.state = CarStateCustom(self.cp, self.cs)
    self.cs.customCS = self.state
    self.state.cruise_set_mode = 1
    self.state.cruiseGap = 2
    self.state.controlsAllowed = True
    self.out.vEgo = 25.
    self.signals = {"CLU11": {"CF_Clu_Vanz": 90, "CF_Clu_SPEED_UNIT": 0, "CF_Clu_CruiseSwState": 0, "CF_Clu_CruiseSwMain": 0},
                    "SCC11": {"MainMode_ACC": 1, "VSetDis": 100, "TauGapSet": 2}, "SCC12": {"ACCMode": 1}}
    self.tick()

  def tick(self, button=Buttons.NONE, gas=False, stale=False, old_vset=False):
    self.cs.cruise_buttons.append(button)
    self.signals["CLU11"]["CF_Clu_CruiseSwState"] = button
    self.out.gasPressed = gas
    now = time.monotonic_ns() if not stale else 0
    parser = SimpleNamespace(vl=self.signals, ts_nanos={k: dict.fromkeys(v, now) for k, v in self.signals.items()})
    if old_vset:
      parser.ts_nanos["SCC11"]["VSetDis"] -= 20_000_000
    self.state._update_vehicle_general_states(self.out, parser, parser)
    self.state._update_longitudinal_mode_and_speed(self.out, parser, parser)
    return round(self.out.cruiseState.speed * 3.6)

  def enter_standby(self, speed=20):
    self.out.gearShifter = structs.CarState.GearShifter.drive
    self.signals["SCC12"]["ACCMode"] = 0
    self.signals["SCC11"]["VSetDis"] = 0
    self.signals["CLU11"]["CF_Clu_Vanz"] = speed
    self.assertEqual(self.tick(), 0)

  def preset_40(self):
    self.enter_standby()
    for _ in range(55):
      self.tick(Buttons.RES_ACCEL)
    self.tick()
    self.assertEqual(self.state.preset_max_kph, 40)

  def test_standby_steps_and_display_are_separate_from_active_max(self):
    self.enter_standby(29.5)
    self.assertIsNone(self.state.preset_max_kph)
    self.tick(Buttons.RES_ACCEL)
    self.assertEqual(self.tick(), 0)
    self.assertEqual(self.state.preset_max_kph, 31)
    for _ in range(55):
      self.tick(Buttons.RES_ACCEL)
    self.state._send_debug(self.out, SimpleNamespace(vl={}))
    with structs.CarState.from_bytes(self.out.to_bytes()) as decoded:
      self.assertEqual(decoded.carSCustom.presetMaxSpeedKph, 40)
      self.assertTrue(decoded.carSCustom.presetEditing)
      self.assertEqual(decoded.carSCustom.driverMaxSpeedKph, 0)
      self.assertFalse(decoded.carSCustom.buttonTargetValid)
    self.tick()
    self.tick(Buttons.SET_DECEL)
    self.tick()
    self.assertEqual(self.state.preset_max_kph, 39)
    for _ in range(110):
      self.tick(Buttons.SET_DECEL)
    self.assertEqual(self.tick(), 0)
    self.assertEqual(self.state.preset_max_kph, 30)
    self.assertIsNone(self.state.driver_max_speed_kph)

  def test_standby_hold_repeats_by_ten_without_extra_release_step(self):
    self.preset_40()
    for button, expected in ((Buttons.RES_ACCEL, 60), (Buttons.SET_DECEL, 40)):
      for _ in range(110):
        self.tick(button)
      self.tick()
      self.assertEqual(self.state.preset_max_kph, expected)

  def test_manual_engagement_consumes_preset_once_after_fresh_scc(self):
    self.preset_40()
    self.signals["CLU11"]["CF_Clu_Vanz"] = 30
    self.tick()
    self.tick(Buttons.SET_DECEL)
    self.signals["SCC12"]["ACCMode"] = 1
    self.signals["SCC11"]["VSetDis"] = 30
    self.assertEqual(self.tick(Buttons.SET_DECEL, old_vset=True), 0)
    self.assertEqual(self.tick(Buttons.SET_DECEL), 40)
    self.assertEqual(self.tick(), 40)
    self.assertIsNone(self.state.preset_max_kph)
    self.tick(Buttons.RES_ACCEL)
    self.assertEqual(self.tick(), 41)
    self.signals["SCC12"]["ACCMode"] = 0
    self.tick()
    self.signals["SCC12"]["ACCMode"] = 1
    self.assertEqual(self.tick(Buttons.RES_ACCEL), 30)

  def test_active_press_cannot_be_released_into_standby(self):
    self.out.gearShifter = structs.CarState.GearShifter.drive
    self.signals["CLU11"]["CF_Clu_Vanz"] = 20
    self.tick(Buttons.RES_ACCEL)
    self.enter_standby()
    self.assertIsNone(self.state.preset_max_kph)

  def test_stationary_edit_and_new_res_at_threshold(self):
    self.enter_standby(0)
    self.out.standstill = self.out.brakePressed = True
    self.tick(Buttons.RES_ACCEL)
    self.state._send_debug(self.out, SimpleNamespace(vl={}))
    self.assertEqual(self.out.carSCustom.presetMaxSpeedKph, 30)
    self.assertIsNone(self.state.preset_max_kph)
    for _ in range(54):
      self.tick(Buttons.RES_ACCEL)
    self.tick()
    self.out.standstill = self.out.brakePressed = False
    self.signals["CLU11"]["CF_Clu_Vanz"] = 30
    self.tick(Buttons.RES_ACCEL)
    self.signals["SCC12"]["ACCMode"] = 1
    self.signals["SCC11"]["VSetDis"] = 30
    self.assertEqual(self.tick(), 40)

  def test_preset_cannot_be_authorized_while_braking_or_blocked(self):
    for reason in ("brake", "regen", "permission", "fault"):
      with self.subTest(reason=reason):
        self.preset_40()
        self.signals["CLU11"]["CF_Clu_Vanz"] = 35
        self.tick()
        self.tick(Buttons.SET_DECEL)
        self.out.brakePressed = reason == "brake"
        self.out.regenBraking = reason == "regen"
        self.state.controlsAllowed = reason != "permission"
        self.out.accFaulted = reason == "fault"
        self.signals["SCC12"]["ACCMode"] = 1
        self.signals["SCC11"]["VSetDis"] = 35
        self.assertEqual(self.tick(), 35)
        self.out.brakePressed = self.out.regenBraking = self.out.accFaulted = False
        self.state.controlsAllowed = True

  def test_preset_does_not_change_on_or_above_threshold(self):
    self.preset_40()
    for speed in (30, 65):
      self.signals["CLU11"]["CF_Clu_Vanz"] = speed
      self.tick()
      for _ in range(55):
        self.tick(Buttons.RES_ACCEL)
      self.tick()
      self.assertEqual(self.state.preset_max_kph, 40)
    self.signals["SCC12"]["ACCMode"] = 1
    self.signals["SCC11"]["VSetDis"] = 65
    self.assertEqual(self.tick(Buttons.SET_DECEL), 40)

  def test_standby_preset_is_capped_and_never_sends_buttons(self):
    self.enter_standby()
    self.state.autoEngage = 35
    self.cp.flags = 0
    self.cs.clu11 = defaultdict(int)
    controller = CarControllerCustom(self.cp)
    packer = CANPacker(DBC[CAR.HYUNDAI_AZERA_HEV_6TH_GEN][Bus.pt])
    cc = structs.CarControl.new_message(enabled=True)
    sends = []
    for frame in range(55 * 24):
      self.tick(Buttons.RES_ACCEL, gas=True)
      controller.create_button_messages(packer, sends, cc, self.cs, frame)
    self.assertEqual(self.tick(), 0)
    self.assertEqual(self.state.preset_max_kph, 145)
    self.assertEqual(sends, [])

  def test_no_edit_keeps_stock_initialization(self):
    self.enter_standby()
    self.signals["CLU11"]["CF_Clu_Vanz"] = 55
    self.tick(Buttons.SET_DECEL)
    self.signals["SCC12"]["ACCMode"] = 1
    self.signals["SCC11"]["VSetDis"] = 55
    self.assertEqual(self.tick(), 55)

  def test_edit_press_never_authorizes_engagement(self):
    for speed in (20, 30):
      self.preset_40()
      self.tick(Buttons.RES_ACCEL)
      self.signals["CLU11"]["CF_Clu_Vanz"] = speed
      self.tick(Buttons.RES_ACCEL)
      self.signals["SCC12"]["ACCMode"] = 1
      self.signals["SCC11"]["VSetDis"] = 30
      self.assertEqual(self.tick(Buttons.RES_ACCEL), 30)
      self.assertEqual(self.tick(), 30)
      self.assertIsNone(self.state.preset_max_kph)

  def test_cancel_main_off_fault_and_signal_loss_discard_preset(self):
    for reason in ("cancel", "main", "fault", "stale", "units", "mode", "park"):
      with self.subTest(reason=reason):
        self.preset_40()
        self.signals["SCC11"]["MainMode_ACC"] = int(reason != "main")
        self.signals["SCC12"]["ACCMode"] = 3 if reason == "fault" else 0
        self.cs.is_metric = reason != "units"
        self.state.cruise_set_mode = int(reason != "mode")
        if reason == "park":
          self.out.gearShifter = structs.CarState.GearShifter.park
        self.tick(Buttons.CANCEL if reason == "cancel" else Buttons.NONE, stale=reason == "stale")
        self.assertIsNone(self.state.preset_max_kph)
        self.signals["SCC11"]["MainMode_ACC"] = 1
        self.cs.is_metric = True
        self.state.cruise_set_mode = 1

  def test_uncommanded_or_late_engagement_uses_stock_speed(self):
    for late in (True, False):
      self.preset_40()
      self.signals["CLU11"]["CF_Clu_Vanz"] = 35
      self.tick()
      if late:
        self.tick(Buttons.RES_ACCEL)
      self.signals["SCC12"]["ACCMode"] = 1
      self.signals["SCC11"]["VSetDis"] = 35
      with patch("time.monotonic_ns", return_value=time.monotonic_ns() + 500_000_000):
        self.assertEqual(self.tick(), 35)

  def test_automatic_set_cannot_claim_preset_even_with_button_feedback(self):
    self.preset_40()
    self.signals["CLU11"]["CF_Clu_Vanz"] = 36
    self.tick()
    self.state.autoEngage = 35
    self.cp.flags = 0
    self.cs.clu11 = defaultdict(int)
    controller = CarControllerCustom(self.cp)
    controller.NC.initialized = True
    packer = CANPacker(DBC[CAR.HYUNDAI_AZERA_HEV_6TH_GEN][Bus.pt])
    self.tick(gas=True)
    sends = []
    controller.create_button_messages(packer, sends, structs.CarControl.new_message(enabled=True), self.cs, 0)
    self.assertEqual(len(sends), 1)
    self.tick(Buttons.SET_DECEL)
    self.signals["SCC12"]["ACCMode"] = 1
    self.signals["SCC11"]["VSetDis"] = 36
    self.assertEqual(self.tick(), 36)

  def test_pedal_release_and_scc_feedback_cannot_raise_limit(self):
    self.signals["CLU11"]["CF_Clu_Vanz"] = 116
    self.tick(gas=True)
    self.signals["SCC11"]["VSetDis"] = 115
    self.assertEqual(self.tick(), 100)
    self.tick(Buttons.SET_DECEL, gas=True)
    self.assertEqual(self.tick(), 116)

  def test_current_gas_input_is_used(self):
    self.cs.out = SimpleNamespace(gasPressed=False)
    self.signals["CLU11"]["CF_Clu_Vanz"] = 70
    self.assertEqual(self.tick(Buttons.SET_DECEL, gas=True), 70)

  def test_manual_steps_use_max_even_when_scc_is_following(self):
    self.signals["SCC11"]["VSetDis"] = 70
    self.tick(Buttons.RES_ACCEL)
    self.assertEqual(self.tick(), 101)
    for button, expected in ((Buttons.RES_ACCEL, 110), (Buttons.SET_DECEL, 100)):
      for _ in range(55):
        self.tick(button)
      self.assertEqual(self.tick(), expected)
    self.tick(Buttons.SET_DECEL)
    self.assertEqual(self.tick(), 99)
    self.tick(Buttons.GAP_DIST)
    self.assertEqual(self.tick(), 99)

  def test_active_hold_repeats_by_ten_without_extra_release_step(self):
    self.tick(Buttons.SET_DECEL)
    self.assertEqual(self.tick(), 99)
    for button, targets in ((Buttons.SET_DECEL, (90, 80)), (Buttons.RES_ACCEL, (90, 100))):
      for target in targets:
        for _ in range(54):
          self.tick(button)
        self.assertEqual(self.tick(button), target)
      self.assertEqual(self.tick(), targets[-1])

  def test_cancel_waits_for_new_session_and_valid_speed(self):
    self.assertEqual(self.tick(Buttons.CANCEL), 0)
    self.assertEqual(self.tick(), 0)
    self.signals["SCC12"]["ACCMode"] = 0
    self.tick()
    self.signals["SCC12"]["ACCMode"] = 1
    self.signals["SCC11"]["VSetDis"] = 255
    self.assertEqual(self.tick(), 0)
    self.signals["SCC11"]["VSetDis"] = 72
    self.assertEqual(self.tick(Buttons.SET_DECEL), 72)
    self.assertEqual(self.tick(), 72)

  def test_deactivation_and_invalid_signals(self):
    self.signals["SCC12"]["ACCMode"] = 0
    self.assertEqual(self.tick(), 0)
    self.signals["SCC11"]["VSetDis"] = 160
    self.signals["SCC12"]["ACCMode"] = 1
    self.assertEqual(self.tick(stale=True), 0)
    self.assertEqual(self.tick(), 145)
    self.tick(Buttons.RES_ACCEL)
    self.assertEqual(self.tick(), 145)
    self.cs.is_metric = False
    self.signals["CLU11"]["CF_Clu_SPEED_UNIT"] = 1
    self.tick()
    self.assertIsNone(self.state.driver_max_speed_kph)

  def test_previous_sessions_vset_is_not_latched_before_scc11_updates(self):
    self.signals["SCC12"]["ACCMode"] = 0
    self.tick()
    self.signals["SCC12"]["ACCMode"] = 1
    self.assertEqual(self.tick(old_vset=True), 0)
    self.signals["SCC11"]["VSetDis"] = 65
    self.assertEqual(self.tick(), 65)

  def test_stale_feedback_does_not_replace_max_or_complete_a_press(self):
    self.tick(Buttons.RES_ACCEL)
    self.signals["SCC11"]["VSetDis"] = 125
    self.assertEqual(self.tick(stale=True), 0)
    self.assertEqual(self.tick(), 100)
    self.out.cruiseState.standstill = True
    self.tick(Buttons.RES_ACCEL)
    self.out.cruiseState.standstill = False
    self.assertEqual(self.tick(), 100)

  def load_plan(self, mpc=110., ai=0.5, target=0.3, *, stop=False, model_stop=False, age=0, live=True, curve_y=0.):
    now = time.monotonic_ns()
    plan = log.LongitudinalPlan.new_message(speeds=[mpc / 3.6], aTarget=target, shouldStop=stop, modelMonoTime=now - age)
    model = log.ModelDataV2.new_message()
    model.action.desiredAcceleration = ai
    model.action.shouldStop = model_stop
    model.position.y = [curve_y]
    sm = self.state.sm
    sm.valid = {"uICustom": True}
    sm.updated = {"uICustom": False}
    sm.recv_time = {"uICustom": time.monotonic()}
    sm.logMonoTime = {"modelV2": now - age, "longitudinalPlan": now}
    sm.all_checks.side_effect = lambda services: live or "modelV2" not in services
    sm.__getitem__.side_effect = {"longitudinalPlan": plan, "modelV2": model}.__getitem__
    self.state.curveSpeedLimit = 70
    self.state._update_from_submaster()

  def test_ai_limit_reaches_clu11_and_debug_while_preserving_max(self):
    self.signals["SCC11"]["VSetDis"] = 90
    self.tick()
    self.load_plan(ai=-1., target=-0.5)
    self.cp.flags = 0
    self.cs.clu11 = defaultdict(int)
    packer = CANPacker(DBC[CAR.HYUNDAI_AZERA_HEV_6TH_GEN][Bus.pt])
    controller = CarControllerCustom(self.cp)
    cc = structs.CarControl.new_message(enabled=True)
    sends = []
    for frame in range(3):
      controller.create_button_messages(packer, sends, cc, self.cs, frame)
    self.assertEqual([(addr, data[0] & 7) for addr, data, _ in sends], [(0x4F1, Buttons.SET_DECEL)])
    self.state._send_debug(self.out, SimpleNamespace(vl={}))
    data = self.out.carSCustom
    self.assertEqual(data.driverMaxSpeedKph, 100)
    self.assertAlmostEqual(data.buttonTargetKph, 86.4, places=4)
    self.assertTrue(data.speedComparison.valid)
    self.assertAlmostEqual(data.speedComparison.shadowKph, 88.2, places=4)

  def test_ai_only_lowers_mpc_and_never_adds_to_it(self):
    self.state.VSetDis = 90
    for mpc, ai, curve, expected in ((80, -1., 0, 80), (95, 1., 0, 95), (110, 1., 0, 100),
                                      (90, -1., 60, 80), (31, -1., 60, 30), (110, -1., 0, 86.4)):
      with self.subTest(mpc=mpc, ai=ai, curve=curve):
        self.load_plan(mpc, ai, curve_y=curve)
        ctrl = CruiseButtonCtrl(self.cp)
        ctrl.update(None, self.cs, 0)
        ctrl.update(None, self.cs, 1)
        self.assertEqual(ctrl.display_target_kph, expected)
    self.out.vEgo = 75 / 3.6
    self.load_plan(ai=-0.1)
    for i in range(2, 20):
      self.assertIsNone(ctrl.update(None, self.cs, i))
    self.assertGreaterEqual(ctrl.display_target_kph, 89.6)

  def test_invalid_or_stopping_inputs_interrupt_pending_press(self):
    self.state.VSetDis = 90
    for args in ({"ai": float("nan")}, {"target": float("nan")}, {"live": False}, {"age": 300_000_000},
                 {"stop": True}, {"model_stop": True}, {"mpc": 0}):
      with self.subTest(args=args):
        self.load_plan()
        ctrl = CruiseButtonCtrl(self.cp)
        ctrl.update(None, self.cs, 0)
        ctrl.update(None, self.cs, 1)
        self.load_plan(**args)
        self.assertFalse(self.state.plan_accel_allowed)
        self.assertIsNone(ctrl.update(None, self.cs, 2))
        self.assertIsNone(ctrl.display_target_kph)

  def test_raise_requires_clear_plan_feedback_and_headroom(self):
    for reason in ("vset", "ego", "cluster", "clu", "panda", "main", "ai", "target"):
      with self.subTest(reason=reason):
        self.state.VSetDis = 90
        self.state.controlsAllowed, self.state.clu_Main = True, False
        self.out.vEgo, self.out.vEgoCluster, self.state.clu_Vanz = 25., 25., 90.
        self.load_plan()
        ctrl = CruiseButtonCtrl(self.cp)
        ctrl.update(None, self.cs, 0)
        ctrl.update(None, self.cs, 1)
        if reason == "vset":
          self.state.VSetDis = 100
        elif reason == "ego":
          self.out.vEgo = 100 / 3.6
        elif reason == "cluster":
          self.out.vEgoCluster = 100 / 3.6
        elif reason == "clu":
          self.state.clu_Vanz = 100
        elif reason == "panda":
          self.state.controlsAllowed = False
        elif reason == "main":
          self.state.clu_Main = True
        elif reason == "ai":
          self.load_plan(ai=-1.)
        else:
          self.load_plan(target=-0.1)
        for i in range(2, 20):
          self.assertNotEqual(ctrl.update(None, self.cs, i), Buttons.RES_ACCEL)

  def test_no_repeat_acceleration_without_new_scc_data(self):
    self.signals["SCC11"]["VSetDis"] = 95
    self.tick()
    self.load_plan()
    ctrl = CruiseButtonCtrl(self.cp)
    self.assertEqual([ctrl.update(None, self.cs, i) for i in range(60)].count(Buttons.RES_ACCEL), 1)
    # A change without a sample newer than the request is not an acknowledgement.
    self.state.VSetDis = 96
    for i in range(60, 80):
      self.assertIsNone(ctrl.update(None, self.cs, i))
    self.signals["SCC11"]["VSetDis"] = 96
    with patch("time.monotonic_ns", return_value=time.monotonic_ns() + 20_000_000) as clock:
      self.tick()
      self.assertEqual([ctrl.update(None, self.cs, i) for i in range(80, 100)].count(Buttons.RES_ACCEL), 1)
      self.signals["SCC11"]["VSetDis"] = 100
      clock.return_value += 20_000_000
      self.tick()
      for i in range(100, 120):
        self.assertIsNone(ctrl.update(None, self.cs, i))

  def run_speed_buttons(self, vset, frames, change=None, *, mpc=50., maximum=60, res_delay=None, scc_delay=None):
    self.state._driver_max_kph = maximum
    self.signals["SCC11"]["VSetDis"] = vset
    self.signals["CLU11"]["CF_Clu_Vanz"] = 50
    self.out.vEgo = self.out.vEgoCluster = 50 / 3.6
    self.state.speed_plan_valid = self.state.plan_accel_allowed = True
    self.state.speed_plan_kph = mpc
    self.cp.flags = 0
    self.cs.clu11 = defaultdict(int)
    controller = CarControllerCustom(self.cp)
    cc = structs.CarControl.new_message(enabled=True)
    packer = CANPacker(DBC[CAR.HYUNDAI_AZERA_HEV_6TH_GEN][Bus.pt])
    requests = []
    acknowledgements = deque()
    start = time.monotonic_ns()
    with patch("time.monotonic_ns") as clock:
      for frame in range(frames):
        clock.return_value = start + frame * 10_000_000
        if acknowledgements and acknowledgements[0][0] == frame:
          _, step = acknowledgements.popleft()
          self.signals["SCC11"]["VSetDis"] += step
          if res_delay:
            self.assertLessEqual(self.signals["SCC11"]["VSetDis"], maximum)
        self.tick()
        if change:
          change(frame)
        sends = []
        controller.create_button_messages(packer, sends, cc, self.cs, frame)
        for addr, data, _ in sends:
          if addr == 0x4F1:
            button = data[0] & 7
            requests.append((frame, button))
            if scc_delay:
              acknowledgements.append((frame + scc_delay, 1 if button == Buttons.RES_ACCEL else -1))
            elif res_delay and button == Buttons.RES_ACCEL:
              acknowledgements.append((frame + res_delay, 1))
    return requests

  def test_scc_set_retries_while_fresh_and_above_max_until_disengage(self):
    requests = self.run_speed_buttons(69, 5500)
    self.assertGreater(len(requests), 90)
    self.assertGreater(requests[-1][0], 5440)
    self.assertTrue(all(btn == Buttons.SET_DECEL for _, btn in requests))
    self.assertTrue(all(b[0] - a[0] >= 50 for a, b in pairwise(requests)))
    self.assertFalse(self.state.scc_button_failed)
    self.assertEqual(self.state.driver_max_speed_kph, 60)
    with patch("time.monotonic_ns", return_value=self.state.scc_vset_ns):
      self.state._send_debug(self.out, SimpleNamespace(vl={}))
    self.assertFalse(self.out.carSCustom.sccButtonFailed)
    self.assertTrue(self.out.carSCustom.sccAboveMax)
    self.assertTrue(self.out.carSCustom.buttonTargetValid)
    self.signals["SCC12"]["ACCMode"] = 0
    self.tick()
    self.assertIsNone(self.state.pending_speed_press)

  def test_set_retries_warn_below_max_and_stop_when_target_reached(self):
    def feedback(frame):
      if frame == 240:
        self.state._send_debug(self.out, SimpleNamespace(vl={}))
        self.assertTrue(self.out.carSCustom.sccButtonFailed)
        self.assertFalse(self.state.scc_button_failed)
        self.signals["SCC11"]["VSetDis"] = 50
    requests = self.run_speed_buttons(54, 500, feedback)
    self.assertGreater(len(requests), 3)
    self.assertTrue(all(frame < 240 and btn == Buttons.SET_DECEL for frame, btn in requests))
    with patch("time.monotonic_ns", return_value=self.state.scc_vset_ns):
      self.state._send_debug(self.out, SimpleNamespace(vl={}))
    self.assertFalse(self.out.carSCustom.sccButtonFailed)
    self.assertIsNone(self.state.pending_speed_press)

  def test_set_retries_stop_on_stale_feedback_or_driver_override(self):
    for reason in ("stale", "pedal", "button", "panda", "plan"):
      with self.subTest(reason=reason):
        case = TestDriverMaximum()
        case.setUp()
        def interrupt(frame, case=case, reason=reason):
          if frame < 240:
            return
          if reason == "stale":
            case.state.scc_vset_ns -= 150_000_000
          elif reason == "pedal":
            case.out.gasPressed = True
          elif reason == "button":
            case.cs.cruise_buttons.append(Buttons.GAP_DIST)
          elif reason == "panda":
            case.state.controlsAllowed = False
          else:
            case.state.speed_plan_valid = False
        requests = case.run_speed_buttons(69, 500, interrupt)
        self.assertGreater(len(requests), 3)
        self.assertTrue(all(frame < 240 and btn == Buttons.SET_DECEL for frame, btn in requests))

  def test_scc_retry_acknowledged_then_stops_at_max(self):
    def feedback(frame):
      if frame == 68:
        self.signals["SCC11"]["VSetDis"] = 60
    requests = self.run_speed_buttons(61, 300, feedback, mpc=110)
    self.assertEqual([btn for _, btn in requests], [Buttons.SET_DECEL] * 2)
    self.assertFalse(self.state.scc_button_failed)

  def test_scc_retries_require_new_feedback(self):
    def freeze(frame):
      if frame == 2:
        self.frozen = self.state.scc_vset_ns
      if frame > 2:
        self.state.scc_vset_ns = self.frozen
    self.assertEqual(self.run_speed_buttons(69, 240, freeze), [(2, Buttons.SET_DECEL)])

  def test_scc_res_retries_indefinitely_with_fresh_unchanged_feedback(self):
    requests = self.run_speed_buttons(54, 5500, mpc=90)
    self.assertGreater(len(requests), 90)
    self.assertGreater(requests[-1][0], 5440)
    self.assertTrue(all(btn == Buttons.RES_ACCEL for _, btn in requests))
    self.assertTrue(all(50 <= b[0] - a[0] <= 55 for a, b in pairwise(requests)))
    self.assertFalse(self.state.scc_button_failed)
    self.state._send_debug(self.out, SimpleNamespace(vl={}))
    self.assertTrue(self.out.carSCustom.sccButtonFailed)
    self.signals["SCC11"]["VSetDis"] = 60
    with patch("time.monotonic_ns", return_value=self.state.scc_vset_ns + 20_000_000):
      self.tick()
    self.state._send_debug(self.out, SimpleNamespace(vl={}))
    self.assertFalse(self.out.carSCustom.sccButtonFailed)

  def test_scc_res_never_repeats_when_blocked(self):
    for reason in ("ego", "cluster", "clu", "target", "panda", "pedal", "max", "scc", "plan", "stale", "lower_target"):
      with self.subTest(reason=reason):
        case = TestDriverMaximum()
        case.setUp()
        def interrupt(frame, case=case, reason=reason):
          if frame < 30:
            return
          if reason == "ego":
            case.out.vEgo = 60 / 3.6
          elif reason == "cluster":
            case.out.vEgoCluster = 60 / 3.6
          elif reason == "clu":
            case.state.clu_Vanz = 60
          elif reason == "target":
            case.state.plan_accel_allowed = False
          elif reason == "panda":
            case.state.controlsAllowed = False
          elif reason == "pedal":
            case.out.gasPressed = True
          elif reason == "max":
            case.state._driver_max_kph = 54
          elif reason == "scc":
            case.state.VSetDis = 60
          elif reason == "stale":
            case.state.scc_vset_ns -= 150_000_000
          elif reason == "lower_target":
            case.state.speed_plan_kph = 54
          else:
            case.state.speed_plan_valid = False
        self.assertEqual(case.run_speed_buttons(54, 500, interrupt, mpc=90), [(2, Buttons.RES_ACCEL)])

  def test_res_near_max_waits_for_unconfirmed_step_to_expire(self):
    def near_max(frame):
      if frame >= 20:
        self.out.vEgo = 59.5 / 3.6
    requests = self.run_speed_buttons(54, 450, near_max, mpc=90)
    self.assertEqual([btn for _, btn in requests], [Buttons.RES_ACCEL] * 2)
    self.assertGreaterEqual(requests[1][0] - requests[0][0], 250)

  def test_res_retry_stops_at_max_after_repeated_misses(self):
    def feedback(frame):
      if frame == 670:
        self.signals["SCC11"]["VSetDis"] = 60
    requests = self.run_speed_buttons(58, 1150, feedback, mpc=90)
    self.assertGreater(len(requests), 3)
    self.assertTrue(all(frame < 670 and btn == Buttons.RES_ACCEL for frame, btn in requests))
    self.assertIsNone(self.state.pending_res)

  def test_res_retry_leaves_room_for_two_delayed_responses(self):
    requests = self.run_speed_buttons(98, 700, mpc=110, maximum=100, res_delay=230)
    self.assertEqual([btn for _, btn in requests], [Buttons.RES_ACCEL] * 2)
    self.assertEqual(self.state.VSetDis, 100)

  def test_scc_stop_retry_when_deceleration_no_longer_needed(self):
    def change(frame):
      if frame >= 20:
        self.state.speed_plan_kph = 58
    self.assertEqual(self.run_speed_buttons(58, 300, change), [(2, Buttons.SET_DECEL)])
    self.assertFalse(self.state.scc_button_failed)

  def test_scc_reverse_feedback_stops_automatic_adjustment(self):
    def wrong_response(frame):
      if frame == 9:
        self.signals["SCC11"]["VSetDis"] = 55
    self.assertEqual(self.run_speed_buttons(54, 200, wrong_response), [(2, Buttons.SET_DECEL)])
    self.assertTrue(self.state.scc_button_failed)

  def test_stopped_scc_excess_tracks_current_max_without_pressing_buttons(self):
    self.state._driver_max_kph = 30
    self.out.standstill = True
    self.out.vEgo = self.out.vEgoCluster = 0.
    self.signals["CLU11"]["CF_Clu_Vanz"] = 0
    scc = self.signals["SCC11"]
    ctrl = CruiseButtonCtrl(self.cp)
    self.state.speed_plan_valid = False  # The planner may be holding a stop.
    now = time.monotonic_ns()
    with patch("time.monotonic_ns") as clock:
      for frame, (vset, maximum, display, expected) in enumerate((
        (50, 30, 0, 20), (49, 30, 0, 19), (49, 40, 0, 9), (40, 40, 0, 0), (39, 40, 0, 0),
        (50, 30, 4, 0), (50, 30, 3, 0), (50, 30, None, 0), (50, 30, 0, 20),
      )):
        clock.return_value = now + frame * 600_000_000
        self.state._driver_max_kph = maximum
        scc["VSetDis"] = vset
        if display is None:
          scc.pop("SCCInfoDisplay")
        else:
          scc["SCCInfoDisplay"] = display
        self.out.cruiseState.standstill = display == 4
        self.tick()
        self.assertIsNone(ctrl.update(None, self.cs, frame))
        self.state._send_debug(self.out, SimpleNamespace(vl={}))
        self.assertEqual(self.out.carSCustom.sccStoppedExcessKph, expected)
        self.assertFalse(self.out.carSCustom.buttonTargetValid)
        self.assertIsNone(self.state.pending_speed_press)
        self.assertIsNone(self.state.pending_res)
      with structs.CarState.from_bytes(self.out.to_bytes()) as decoded:
        self.assertEqual(decoded.carSCustom.sccStoppedExcessKph, 20)
      clock.return_value += 110_000_000
      self.state._send_debug(self.out, SimpleNamespace(vl={}))
      self.assertEqual(self.out.carSCustom.sccStoppedExcessKph, 0)

  def test_scc_50_max_30_waits_for_both_standstill_signals_to_clear(self):
    for failed in (False, True):
      with self.subTest(failed=failed):
        case = TestDriverMaximum()
        case.setUp()
        case.state.scc_button_failed = failed

        def stop_and_go(frame, case=case):
          case.state.speed_plan_valid = frame >= 100
          case.state.lead_distance = 8 if frame < 110 else 15
          case.out.cruiseState.standstill = frame < 160
          case.out.standstill = frame < 180
          case.out.vEgo = case.out.vEgoCluster = 0. if frame < 180 else 6 / 3.6
          if frame < 180:
            self.assertIsNone(case.state.pending_speed_press)
            self.assertIsNone(case.state.pending_res)

        requests = case.run_speed_buttons(50, 600, stop_and_go, maximum=30, scc_delay=8)
        self.assertEqual([btn for _, btn in requests], [Buttons.SET_DECEL] * 20)
        self.assertTrue(180 <= requests[0][0] <= 182)
        self.assertEqual(case.state.VSetDis, 30)
        self.assertEqual(case.state.driver_max_speed_kph, 30)
        self.assertIsNone(case.state.pending_speed_press)
        self.assertEqual(case.state.scc_button_failed, failed)

  def test_stopped_above_max_does_not_arm_resume_as_lead_moves(self):
    self.state._driver_max_kph = 30
    self.signals["SCC11"]["VSetDis"] = 50
    self.out.standstill = self.out.cruiseState.standstill = True
    self.state.speed_plan_valid = self.state.plan_accel_allowed = True
    self.state.speed_plan_kph = 60
    ctrl = CruiseButtonCtrl(self.cp)
    for frame in range(20):
      self.tick()
      self.state.lead_distance = 8 + frame
      self.assertIsNone(ctrl.update(None, self.cs, frame))
      self.assertNotEqual(ctrl.state_name(), "RESUME")
    self.signals["SCC11"]["VSetDis"] = 30
    self.out.standstill = self.out.cruiseState.standstill = False
    self.tick()
    for frame in range(20, 40):
      self.assertIsNone(ctrl.update(None, self.cs, frame))

  def test_failed_button_reports_retries_while_still_above_max(self):
    self.state.scc_button_failed = True
    requests = self.run_speed_buttons(50, 300, maximum=30)
    self.assertGreaterEqual(len(requests), 5)
    self.assertTrue(all(btn == Buttons.SET_DECEL for _, btn in requests))
    self.assertTrue(all(50 <= b[0] - a[0] <= 55 for a, b in pairwise(requests)))
    with patch("time.monotonic_ns", return_value=self.state.scc_vset_ns):
      self.state._send_debug(self.out, SimpleNamespace(vl={}))
    data = self.out.carSCustom
    self.assertTrue(data.sccAboveMax and data.sccButtonFailed and data.buttonTargetValid)
    self.assertEqual(data.buttonTargetKph, 30)

  def test_failed_button_retries_only_above_max_and_preserves_set_deadline(self):
    def feedback(frame):
      if frame == 9:
        self.signals["SCC11"]["VSetDis"] = 55  # Wrong direction while still below MAX.
      if frame == 15:
        self.state._driver_max_kph = 54
      if frame == 140:
        self.signals["SCC11"]["VSetDis"] = 54
      if frame == 170:
        self.signals["SCC11"]["VSetDis"] = 51
        self.state.speed_plan_kph = 60
    requests = self.run_speed_buttons(54, 500, feedback)
    self.assertEqual([btn for _, btn in requests], [Buttons.SET_DECEL] * 3)
    self.assertTrue(all(50 <= b[0] - a[0] <= 55 for a, b in pairwise(requests)))
    self.assertTrue(self.state.scc_button_failed)

  def test_lost_set_and_late_res_crossing_max(self):
    def feedback(frame):
      self.state.speed_plan_kph = 90 if 280 <= frame < 330 else 110
      # The SET at 3.08 s is lost. Four RES responses arrive four seconds late.
      if frame in (401, 455, 509, 653):
        self.signals["SCC11"]["VSetDis"] += 1
      if frame == 663:
        self.signals["SCC11"]["VSetDis"] = 100
    requests = self.run_speed_buttons(97, 1000, feedback, maximum=100)
    self.assertEqual([btn for _, btn in requests], [Buttons.RES_ACCEL] * 4 + [Buttons.SET_DECEL] * 2)
    self.assertTrue(654 <= requests[-1][0] < 664)
    self.assertEqual(self.state.VSetDis, 100)

  def test_late_increase_above_max_keeps_correcting(self):
    def feedback(frame):
      if frame == 9:
        self.signals["SCC11"]["VSetDis"] = 70
      if frame == 150:
        self.signals["SCC11"]["VSetDis"] = 60
    requests = self.run_speed_buttons(69, 550, feedback, mpc=90)
    self.assertEqual([btn for _, btn in requests], [Buttons.SET_DECEL] * 3)
    self.assertFalse(self.state.scc_button_failed)
    self.assertEqual(self.state.driver_max_speed_kph, 60)

  def test_overshoot_settles_at_max_after_delayed_requests(self):
    for delay in (90, 260, 300):
      with self.subTest(delay=delay):
        case = TestDriverMaximum()
        case.setUp()
        history = []
        def record_speed(_, case=case, history=history):
          history.append(case.state.VSetDis)
        requests = case.run_speed_buttons(101 if delay == 90 else 97, 3000, record_speed, mpc=110, maximum=100, scc_delay=delay)
        self.assertIn(Buttons.SET_DECEL, [btn for _, btn in requests])
        self.assertTrue(all(history[f] < 100 for f, btn in requests if btn == Buttons.RES_ACCEL))
        self.assertEqual(set(history[-500:]), {100})
        self.assertLess(requests[-1][0], 2500)
        self.assertFalse(case.state.scc_button_failed)

  def test_max_recovery_defers_to_lower_plan_or_accel_veto(self):
    for veto in (True, False):
      case = TestDriverMaximum()
      case.setUp()
      def feedback(frame, case=case, veto=veto):
        if frame == 15:
          case.signals["SCC11"]["VSetDis"] = 59
        if frame >= 15:
          case.state.plan_accel_allowed = not veto
          case.state.speed_plan_kph = 90 if veto else 59
      self.assertEqual(case.run_speed_buttons(61, 600, feedback, mpc=90), [(2, Buttons.SET_DECEL)])

  def test_unacknowledged_set_cannot_turn_into_res(self):
    def reverse(frame):
      if frame >= 20:
        self.state.speed_plan_kph = 60
    self.assertEqual(self.run_speed_buttons(54, 200, reverse), [(2, Buttons.SET_DECEL)])
    self.assertTrue(self.state.scc_button_failed)

  def test_scc_res_retries_account_for_delayed_steps(self):
    for delay in (90, 8, 50, 60, 150, 200):
      with self.subTest(delay=delay):
        case = TestDriverMaximum()
        case.setUp()
        requests = case.run_speed_buttons(97, 700, mpc=110, maximum=100, res_delay=delay)
        self.assertIn(len(requests), (2, 3))
        self.assertTrue(all(btn == Buttons.RES_ACCEL for _, btn in requests))
        self.assertTrue(all(b[0] - a[0] >= min(delay, 50) for a, b in pairwise(requests)))
        self.assertEqual(case.state.VSetDis, 97 + len(requests))
        self.assertFalse(case.state.scc_button_failed)

  def test_missing_res_does_not_block_set_retries(self):
    def slow_down(frame):
      if frame >= 65:
        self.state.speed_plan_kph = 45
    requests = self.run_speed_buttons(54, 350, slow_down, mpc=90)
    self.assertEqual([btn for frame, btn in requests if frame < 65], [Buttons.RES_ACCEL] * 2)
    self.assertGreater(len(requests), 5)
    self.assertTrue(all(btn == Buttons.SET_DECEL for frame, btn in requests if frame >= 65))
    self.assertFalse(self.state.scc_button_failed)

  def test_late_res_rechecks_lowered_max_before_next_step(self):
    def lower_max(frame):
      if frame >= 25:
        self.state._driver_max_kph = 54
    requests = self.run_speed_buttons(54, 145, lower_max, mpc=90, res_delay=90)
    self.assertEqual([btn for _, btn in requests], [Buttons.RES_ACCEL, Buttons.SET_DECEL])
    self.assertEqual(self.state.driver_max_speed_kph, 54)

  def test_set_ack_does_not_release_res_before_expiry(self):
    def slow_down(frame):
      if frame >= 30:
        self.state.speed_plan_kph = 45 if frame < 67 else 90
      if frame == 65:
        self.signals["SCC11"]["VSetDis"] = 53
    requests = self.run_speed_buttons(54, 300, slow_down, mpc=90)
    self.assertEqual([btn for _, btn in requests], [Buttons.RES_ACCEL, Buttons.SET_DECEL, Buttons.RES_ACCEL])
    self.assertGreaterEqual(requests[2][0] - requests[0][0], 250)

  def test_late_res_after_target_drops_does_not_cancel_set_retries(self):
    def slow_down(frame):
      if frame >= 30:
        self.state.speed_plan_kph = 45
    requests = self.run_speed_buttons(54, 300, slow_down, mpc=90, res_delay=90)
    self.assertEqual(requests[0], (2, Buttons.RES_ACCEL))
    self.assertGreater(len(requests), 4)
    self.assertTrue(all(btn == Buttons.SET_DECEL for _, btn in requests[1:]))
    self.assertTrue(all(b[0] - a[0] >= 50 for a, b in pairwise(requests)))

  def test_unanswered_res_clears_only_on_feedback_or_session_end(self):
    self.assertEqual(self.run_speed_buttons(54, 50, mpc=90), [(2, Buttons.RES_ACCEL)])
    with patch("time.monotonic_ns", return_value=self.state.scc_vset_ns + 20_000_000):
      self.tick(Buttons.GAP_DIST)
      self.assertIsNotNone(self.state.pending_res)
      self.tick(stale=True)
      self.assertIsNotNone(self.state.pending_res)
      self.signals["SCC12"]["ACCMode"] = 0
      self.tick()
      self.assertIsNone(self.state.pending_res)

  def test_interrupted_accel_does_not_wait_for_nonexistent_feedback(self):
    self.state.VSetDis = 90
    self.load_plan()
    ctrl = CruiseButtonCtrl(self.cp)
    ctrl.update(None, self.cs, 0)
    ctrl.update(None, self.cs, 1)
    self.load_plan(target=-0.5)
    self.assertIsNone(ctrl.update(None, self.cs, 2))
    self.load_plan()
    self.assertEqual([ctrl.update(None, self.cs, i) for i in range(3, 30)].count(Buttons.RES_ACCEL), 1)

  def test_automatic_set_and_res_are_rechecked_at_the_can_boundary(self):
    self.cp.flags = 0
    self.cs.clu11 = defaultdict(int, CF_Clu_AliveCnt1=8)
    packer = CANPacker(DBC[CAR.HYUNDAI_AZERA_HEV_6TH_GEN][Bus.pt])
    controller = CarControllerCustom(self.cp)
    cc = structs.CarControl.new_message(enabled=True)
    self.load_plan()
    now = time.monotonic_ns()
    for vset, ego, expected in ((95, 90, [Buttons.RES_ACCEL]), (96, 100, []), (100, 90, []), (101, 90, [Buttons.SET_DECEL])):
      now += 20_000_000
      with self.subTest(vset=vset, ego=ego), patch("time.monotonic_ns", return_value=now):
        self.signals["SCC11"]["VSetDis"] = vset
        self.tick()
        self.out.vEgo = ego / 3.6
        sends = []
        for frame in range(30):
          controller.create_button_messages(packer, sends, cc, self.cs, frame)
        self.assertEqual([data[0] & 7 for _, data, _ in sends], expected)
        for _, data, _ in sends:
          self.assertEqual(data[3] >> 4, 9)

  def test_unlinked_gap_and_one_kph_above_limit(self):
    self.signals["SCC11"].update(VSetDis=101, TauGapSet=3)
    self.tick()
    ctrl = CruiseButtonCtrl(self.cp)
    ctrl.update(None, self.cs, 0)
    ctrl.update(None, self.cs, 1)
    self.assertEqual(ctrl.display_target_kph, 100)
    self.assertEqual(ctrl.update(None, self.cs, 2), Buttons.SET_DECEL)
    self.signals["SCC11"]["VSetDis"] = 99
    self.tick()
    self.assertIsNone(ctrl.update(None, self.cs, 3))

  def test_button_target_capped_and_acceleration_interrupted(self):
    self.signals["SCC11"]["VSetDis"] = 80
    self.tick()
    ctrl = CruiseButtonCtrl(self.cp)
    self.state.speed_plan_valid, self.state.speed_plan_kph = True, 120
    self.state.plan_accel_allowed = True
    ctrl.update(None, self.cs, 0)
    ctrl.update(None, self.cs, 1)
    self.assertEqual(ctrl.display_target_kph, 100)
    self.assertEqual(ctrl.update(None, self.cs, 2), Buttons.RES_ACCEL)
    self.state.plan_accel_allowed = False
    self.assertIsNone(ctrl.update(None, self.cs, 3))

  def test_new_lower_target_interrupts_accel_and_gas_does_not_send_set(self):
    ctrl = CruiseButtonCtrl(self.cp)
    self.state.speed_plan_valid, self.state.speed_plan_kph = True, 100
    self.state.plan_accel_allowed = True
    self.signals["SCC11"]["VSetDis"] = 80
    self.tick()
    ctrl.update(None, self.cs, 0)
    ctrl.update(None, self.cs, 1)
    self.state.speed_plan_kph = 72
    self.assertIsNone(ctrl.update(None, self.cs, 2))
    self.tick(gas=True)
    for i in range(3, 10):
      self.assertIsNone(ctrl.update(None, self.cs, i))

  def test_one_resume_per_stop_even_if_lead_keeps_moving(self):
    self.out.cruiseState.standstill = True
    def moving_lead(frame):
      self.state.lead_distance = 7 + frame
    requests = self.run_speed_buttons(59, 200, moving_lead, mpc=80)
    self.assertEqual([btn for _, btn in requests], [Buttons.RES_ACCEL])
    self.assertTrue(self.state.standstill_resume_sent)
    self.out.cruiseState.standstill = False
    self.tick()
    self.assertFalse(self.state.standstill_resume_sent)

  def test_invalid_or_stop_plan_blocks_automatic_resume(self):
    self.out.cruiseState.standstill = True
    self.state.speed_plan_valid, self.state.speed_plan_kph = True, 40
    self.state.plan_accel_allowed = False
    ctrl = CruiseButtonCtrl(self.cp)
    for i in range(10):
      self.state.lead_distance = 7 + i
      self.assertIsNone(ctrl.update(None, self.cs, i))

  def test_entering_standstill_cancels_a_pending_acceleration(self):
    ctrl = CruiseButtonCtrl(self.cp)
    self.signals["SCC11"]["VSetDis"] = 80
    self.tick()
    self.state.speed_plan_valid, self.state.speed_plan_kph = True, 100
    self.state.plan_accel_allowed = True
    ctrl.update(None, self.cs, 0)
    ctrl.update(None, self.cs, 1)
    self.out.cruiseState.standstill = True
    self.assertIsNone(ctrl.update(None, self.cs, 2))

  def test_set_held_before_gas_does_not_adopt_passing_speed(self):
    self.signals["CLU11"]["CF_Clu_Vanz"] = 125
    self.tick(Buttons.SET_DECEL)
    self.tick(Buttons.SET_DECEL, gas=True)
    self.assertEqual(self.tick(), 99)

  def test_no_custom_target_in_stock_mode(self):
    self.state.cruise_set_mode = 0
    self.out.cruiseState.speed = 20
    self.assertEqual(self.tick(), 72)
    self.assertIsNone(self.state.driver_max_speed_kph)

  def test_hud_max_survives_automatic_scc_changes(self):
    self.signals["SCC11"]["VSetDis"] = 70
    self.tick()
    self.state._send_debug(self.out, SimpleNamespace(vl={}))
    with structs.CarState.from_bytes(self.out.to_bytes()) as decoded:
      self.assertEqual(decoded.carSCustom.driverMaxSpeedKph, 100)

  def comparison_sample(self, accel, scc=90, target=100, *, stop=False, following=True, expired=False, plan_kph=None):
    self.state.VSetDis = scc
    self.state.speed_plan_valid = True
    self.state.speed_plan_kph = target if plan_kph is None else plan_kph
    self.state.button_target_kph = target
    self.state.button_target_time_ns = time.monotonic_ns() - (300_000_000 if expired else 0)
    self.state.button_target_following = following
    self.state.gapSet = 2 if following else 3
    plan = log.LongitudinalPlan.new_message(aTarget=accel, speeds=[110 / 3.6], shouldStop=stop,
                                           longitudinalPlanSource="e2e", modelMonoTime=12345)
    self.state.sm.__getitem__.return_value = plan
    self.out.vEgo = 25.
    self.state._send_debug(self.out, SimpleNamespace(vl={}))
    return self.out.carSCustom

  def test_shadow_projection_is_logged_with_the_unmodified_live_target(self):
    self.comparison_sample(-1.)
    with structs.CarState.from_bytes(self.out.to_bytes()) as decoded:
      data = decoded.carSCustom
      self.assertTrue(data.buttonTargetValid)
      self.assertEqual(data.buttonTargetKph, 100)
      sample = data.speedComparison
      self.assertTrue(sample.valid)
      self.assertAlmostEqual(sample.shadowKph, 86.4, places=4)
      self.assertEqual(sample.sccKph, 90)
      self.assertAlmostEqual(sample.mpcKph, 110, places=4)
      self.assertEqual(sample.aTarget, -1)
      self.assertEqual(sample.modelMonoTime, 12345)

  def test_shadow_preserves_direction_and_existing_speed_caps(self):
    for accel, scc, target, expected in ((0.5, 90, 100, 91.8), (0.5, 100, 100, 100), (-1., 82, 100, 82),
                                         (0., 95, 100, 95), (0.01, 80, 100, 80), (-1., 90, 78, 78),
                                         (1., 90, 88, 88), (2., 90, 95, 95)):
      with self.subTest(accel=accel, scc=scc, target=target):
        data = self.comparison_sample(accel, scc, target)
        self.assertAlmostEqual(data.speedComparison.shadowKph, expected, places=4)
        self.assertEqual(data.buttonTargetKph, target)
        self.assertEqual(self.state.driver_max_speed_kph, 100)

  def test_shadow_invalidates_instead_of_retaining_the_previous_value(self):
    for args in ({"stop": True}, {"following": False}, {"expired": True}, {"accel": float("nan")}, {"plan_kph": 78}):
      self.assertTrue(self.comparison_sample(-1.).speedComparison.valid)
      sample = self.comparison_sample(**{"accel": -1., **args}).speedComparison
      self.assertFalse(sample.valid)
      self.assertEqual(sample.shadowKph, 0)
    self.out.gasPressed = True
    self.assertFalse(self.comparison_sample(-1.).speedComparison.valid)
    self.out.gasPressed = False
    self.out.cruiseState.standstill = True
    self.assertFalse(self.comparison_sample(-1.).speedComparison.valid)

  def test_shadow_limits_and_plan_change_leave_live_target_intact(self):
    self.assertAlmostEqual(self.comparison_sample(1., scc=100, plan_kph=110).speedComparison.shadowKph, 100)
    self.assertEqual(self.comparison_sample(-1., plan_kph=20, target=30).speedComparison.shadowKph, 30)
    data = self.comparison_sample(1., target=78, plan_kph=110)
    self.assertFalse(data.speedComparison.valid)
    self.assertTrue(data.buttonTargetValid)
    self.assertEqual(data.buttonTargetKph, 78)

  def test_shadow_deceleration_does_not_generate_a_set_request(self):
    ctrl = CruiseButtonCtrl(self.cp)
    self.state.plan_accel_allowed = False
    self.state.speed_plan_valid, self.state.speed_plan_kph = True, 110
    self.state.VSetDis = 90
    for frame in range(20):
      self.assertIsNone(ctrl.update(None, self.cs, frame))
      if ctrl.display_target_kph is not None:
        self.state.button_target_kph = ctrl.display_target_kph
        self.state.button_target_following = True
        self.state.button_target_time_ns = time.monotonic_ns()
        self.state.sm.__getitem__.return_value = log.LongitudinalPlan.new_message(aTarget=-1., speeds=[110 / 3.6])
        self.out.vEgo = 25.
        self.state._send_debug(self.out, SimpleNamespace(vl={}))
    self.assertEqual(self.out.carSCustom.buttonTargetKph, 100)
    self.assertAlmostEqual(self.out.carSCustom.speedComparison.shadowKph, 86.4, places=4)
    self.assertEqual(self.state.speed_plan_kph, 110)
    self.assertEqual(self.state.VSetDis, 90)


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
    custom = SimpleNamespace(gas_set_cp=cp, gas_set_cp_cruise=cp, gas_set_5=True, cruise_set_mode=1, VSetDis=82, clu_Vanz=85.5,
                             driver_max_speed_kph=90, plan_accel_allowed=True, controlsAllowed=True, scc_button_failed=False, pending_res=None,
                             sm=SimpleNamespace(all_checks=lambda _: True))
    state = SimpleNamespace(customCS=custom, clu11={'CF_Clu_AliveCnt1': 7},
                            out=SimpleNamespace(gasPressed=False, brakePressed=False, regenBraking=False, vEgo=23., vEgoCluster=23.,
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
      custom.pending_res = object()
      self.assertFalse(controller._gas_set_allowed(cc, state, now)[0])
      custom.pending_res = None
      self.assertFalse(controller._gas_set_allowed(cc, state, now + 300_000_001)[0])
      custom.driver_max_speed_kph = 85
      self.assertFalse(controller._gas_set_allowed(cc, state, now)[0])
      custom.driver_max_speed_kph = 90
      state.out.vEgo = 25.
      self.assertFalse(controller._gas_set_allowed(cc, state, now)[0])
      state.out.vEgo = 23.
      clu['CF_Clu_Vanz'] = 90.
      self.assertFalse(controller._gas_set_allowed(cc, state, now)[0])
      clu['CF_Clu_Vanz'] = 85.5
      custom.plan_accel_allowed = False
      self.assertFalse(controller._gas_set_allowed(cc, state, now)[0])
      custom.plan_accel_allowed = True
      clu['CF_Clu_SPEED_UNIT'] = 1
      self.assertFalse(controller._gas_set_allowed(cc, state, now)[0])
      clu['CF_Clu_SPEED_UNIT'] = 0
      state.out.brakePressed = True
      self.assertFalse(controller._gas_set_allowed(cc, state, now)[0])

  def test_unavailable_speed_plan_does_not_request_buttons(self):
    controller = CruiseButtonCtrl(SimpleNamespace(openpilotLongitudinalControl=False))
    controller.initialized = True
    custom = SimpleNamespace(cruise_set_mode=1, acc_active=True, cruiseGap=1, gapSet=1,
                             speed_plan_valid=False, speed_plan_kph=0.0, driver_max_speed_kph=90, plan_accel_allowed=False)
    state = SimpleNamespace(customCS=custom, cruise_buttons=deque([Buttons.NONE]),
                            out=SimpleNamespace(brakePressed=False, gasPressed=False))
    self.assertIsNone(controller.update(None, state, 0))

  def test_button_target_reports_the_state_machine_target(self):
    controller = CruiseButtonCtrl(SimpleNamespace(openpilotLongitudinalControl=False))
    controller.initialized = True
    custom = SimpleNamespace(cruise_set_mode=1, acc_active=True, cruiseGap=2, gapSet=2, controlsAllowed=True, clu_Main=False, ai_accel=0.,
                             speed_plan_valid=True, speed_plan_kph=75.4, VSetDis=90, scc_button_failed=False, pending_speed_press=None,
                             driver_max_speed_kph=90, plan_accel_allowed=True, pending_res=None, scc_vset_ns=time.monotonic_ns())
    out = SimpleNamespace(brakePressed=False, gasPressed=False, vEgo=25., standstill=False, cruiseState=SimpleNamespace(standstill=False))
    state = SimpleNamespace(customCS=custom, cruise_buttons=deque([Buttons.NONE]), out=out)
    controller.update(None, state, 0)
    self.assertEqual(controller.display_target_kph, 75.4)
    custom.speed_plan_kph = 70
    controller.update(None, state, 1)
    self.assertEqual(controller.display_target_kph, 70)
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
                            action=SimpleNamespace(desiredCurvature=0.0, desiredAcceleration=0.5, shouldStop=False), position=None)
    sm = MagicMock()
    sm.updated = {"uICustom": False}
    sm.valid = {"uICustom": False}
    now = time.monotonic_ns()
    sm.logMonoTime = {"modelV2": now, "longitudinalPlan": now}
    plan = SimpleNamespace(speeds=[20.0], aTarget=0.5, shouldStop=False, modelMonoTime=now)
    sm.__getitem__ = Mock(side_effect=lambda key: {"longitudinalPlan": plan, "modelV2": model}[key])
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
    self.assertTrue(state.plan_accel_allowed)
    for plan.aTarget, plan.shouldStop in ((-1., False), (0.2, True), (float("nan"), False)):
      state._update_from_submaster()
      self.assertFalse(state.plan_accel_allowed)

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
    state.clear_max_preset()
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
    state.clear_max_preset()
    state.menu_debug = 1
    state.speed_candidate_kph = 0
    state.control_mode = state.controlsAllowed = 0
    state.steeringAngle = 0.0
    state.mainMode_ACC = False
    state._send_debug(ret, SimpleNamespace(vl={}))
    self.assertTrue(ret.carSCustom.alertTextMsg1)
    self.assertTrue(ret.carSCustom.alertTextMsg2)
    self.assertTrue(ret.carSCustom.alertTextMsg3)

if __name__ == "__main__":
  unittest.main()
