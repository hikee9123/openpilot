import time
import unittest
from collections import defaultdict, deque
from types import SimpleNamespace
from unittest.mock import patch

from opendbc.car import gen_empty_fingerprint, structs
from opendbc.car.hyundai.interface import CarInterface
from opendbc.car.hyundai.values import Buttons, CAR
from opendbc.custom import loger as trace1
from openpilot.cereal import messaging, log
from openpilot.selfdrive.ui.custom_params import debug_lines


class TestSccPrintf(unittest.TestCase):
  def setUp(self):
    trace1.clear()
    self.addCleanup(trace1.clear)
    fp = gen_empty_fingerprint()
    fp[0].update({0x420: 8, 0x421: 8})
    fp[2][0x485] = 4
    with patch("openpilot.common.params.Params") as params:
      params.return_value.get_bool.return_value = False
      cp = CarInterface.get_params(CAR.HYUNDAI_AZERA_HEV_6TH_GEN, fp, [], False, False, False)
    with patch("openpilot.cereal.messaging.SubMaster"):
      self.ci = CarInterface(cp)
    self.cs = self.ci.CS
    self.cs.clu11 = self.cs.lkas11 = defaultdict(int)
    self.cs.is_metric = True
    self.cs.cruise_buttons = deque([Buttons.NONE])
    self.state = self.cs.customCS
    self.cc = structs.CarControl.new_message(enabled=True)
    self.now = time.monotonic_ns()
    self.enterContext(patch("time.monotonic_ns", side_effect=lambda: self.now))
    self.enterContext(patch("time.monotonic", side_effect=lambda: self.now / 1e9))
    self.state.timer_init = 0
    self.panda = log.PandaState.new_message(controlsAllowed=True, safetyModel="hyundaiCommunity")
    self.ui = messaging.new_message("uICustom", valid=True).uICustom
    self.ui.community.cruiseMode = 1
    self.ui.community.cruiseGap = 2
    self.ui.userInterface.showDebugMessage = 1
    self.plan = log.LongitudinalPlan.new_message(speeds=[80 / 3.6], aTarget=-0.5)
    model = log.ModelDataV2.new_message()
    model.action.desiredAcceleration = -1.25
    sm = self.state.sm
    sm.__getitem__.side_effect = {"longitudinalPlan": self.plan, "modelV2": model, "pandaStates": [self.panda], "uICustom": self.ui}.__getitem__
    sm.all_checks.return_value = True
    sm.valid = {"uICustom": True}
    sm.updated = {"uICustom": True, "pandaStates": True}
    self.tick()

  def tick(self, scc=100, step=10, button=0, gas=False, brake=False, stopped=False, fresh=True, apply=True):
    self.now += step * 1_000_000
    self.state.sm.recv_time = {"uICustom": self.now / 1e9}
    self.cs.cruise_buttons.append(button)
    signals = {"SCC11": {"VSetDis": scc, "MainMode_ACC": 1, "TauGapSet": 2}, "SCC12": {"ACCMode": 1},
               "CLU11": {"CF_Clu_CruiseSwState": button, "CF_Clu_Vanz": 60}}
    parser = SimpleNamespace(vl=signals, ts_nanos={k: dict.fromkeys(v, self.now) for k, v in signals.items()})
    if not fresh:
      parser.ts_nanos["SCC11"]["VSetDis"] -= 400_000_000
    out = structs.CarState.new_message(canValid=True, gearShifter="drive", gasPressed=gas, brakePressed=brake, standstill=stopped)
    out.cruiseState.available = out.cruiseState.enabled = True
    self.state.update(out, self.cs, parser, parser, parser)
    self.cs.out = out
    frames = self.ci.apply(self.cc.as_reader(), self.now)[1] if apply else []
    self.buttons = [data[0] & 7 for addr, data, _ in frames if addr == 0x4f1]
    return out

  def test_trace_lines_follow_generated_set_and_res(self):
    self.tick()
    self.tick()
    self.assertEqual(self.buttons, [Buttons.SET_DECEL])
    out = self.tick(99)
    with structs.CarState.from_bytes(out.to_bytes()) as decoded:
      lines = dict(debug_lines(decoded))
    self.assertEqual(len(lines), 6)
    for i, text in enumerate(("MAX:100 SCC:99 CAR:60", "MPC:80.0 GAP:2/2", "AI:-1.25 aT:-0.50",
                              "TGT:80.0 ERR:-19.0", "BTN:SET- STATE:DECEL", "OP:1 SCC:1 CA:1"), 1):
      self.assertIn(text, lines[i])
    self.plan.speeds = [110 / 3.6]
    for _ in range(25):
      self.tick(90)
      if self.buttons == [Buttons.RES_ACCEL]:
        break
    self.assertEqual(self.buttons, [Buttons.RES_ACCEL])
    lines = dict(debug_lines(self.tick(90)))
    self.assertIn("BTN:RES+", lines[5])
    self.assertIn("TGT:100.0", lines[4])

  def test_override_and_plan_loss_clear_old_request(self):
    self.tick()
    self.tick()
    for kwargs, reason in (({"gas": True}, "GAS"), ({"brake": True}, "BRAKE"), ({"stopped": True}, "STOP"),
                           ({"button": Buttons.RES_ACCEL}, "DRIVER_BTN")):
      lines = dict(debug_lines(self.tick(**kwargs)))
      self.assertIn("TGT:--", lines[4])
      self.assertIn("BTN:NONE", lines[5])
      self.assertIn(reason, lines[6])
    self.state.sm.all_checks.return_value = False
    lines = dict(debug_lines(self.tick()))
    self.assertIn("MPC:--", lines[2])
    self.assertIn("AI:-- aT:--", lines[3])
    self.assertIn("NO_PLAN", lines[6])

  def test_no_controller_update_cannot_replay_a_button(self):
    self.tick()
    self.tick()
    self.tick(apply=False)
    lines = dict(debug_lines(self.tick(apply=False)))
    self.assertIn("BTN:NONE", lines[5])
    self.assertIn("TGT:--", lines[4])
    self.assertIn("NO_CONTROL", lines[6])

  def test_gap_fallback_and_debug_toggle(self):
    self.ui.community.cruiseGap = 3
    self.tick(90)
    lines = dict(debug_lines(self.tick(90)))
    self.assertIn("GAP:3/2", lines[2])
    self.assertIn("GAP_MISMATCH", lines[6])
    self.ui.userInterface.showDebugMessage = 0
    with patch.object(trace1, "printf1") as output:
      self.assertFalse(debug_lines(self.tick(90)))
      output.assert_not_called()
    self.ui.userInterface.showDebugMessage = 1
    self.assertIn("BTN:NONE", dict(debug_lines(self.tick(90)))[5])

  def test_manual_printf_overrides_only_its_slot_until_released(self):
    trace1.printf4("manual")
    trace1.printf6("")
    for _ in range(2):
      lines = dict(debug_lines(self.tick()))
      self.assertEqual(lines[4], "manual")
      self.assertNotIn(6, lines)
      self.assertIn("MAX:100", lines[1])
    trace1.printf4(None)
    self.assertIn("TGT:80.0", dict(debug_lines(self.tick()))[4])
    trace1.clear()
    self.assertEqual(len(debug_lines(self.tick())), 6)

  def test_no_stale_accel_state_or_target_after_braking(self):
    self.plan.speeds = [110 / 3.6]
    self.tick(90)
    self.tick(90)
    self.assertEqual(self.buttons, [Buttons.RES_ACCEL])
    lines = dict(debug_lines(self.tick(90, brake=True)))
    self.assertNotIn("ACCEL", lines[5])
    self.assertIn("BRAKE", lines[6])
