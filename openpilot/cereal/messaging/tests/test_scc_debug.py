import time
import unittest
from collections import defaultdict, deque
from types import SimpleNamespace
from unittest.mock import patch

from opendbc.car import gen_empty_fingerprint, structs
from opendbc.car.hyundai.interface import CarInterface
from opendbc.car.hyundai.values import Buttons, CAR
from openpilot.cereal import messaging, log
from openpilot.selfdrive.ui.custom_params import debug_lines


class TestSccDebug(unittest.TestCase):
  def setUp(self):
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

  def tick(self, scc=100, step=10, button=0, gas=False, stopped=False, fresh=True, scc_stop=False):
    self.now += step * 1_000_000
    self.state.sm.recv_time = {"uICustom": self.now / 1e9}
    self.cs.cruise_buttons.append(button)
    signals = {"SCC11": {"VSetDis": scc, "MainMode_ACC": 1, "TauGapSet": 2}, "SCC12": {"ACCMode": 1},
               "CLU11": {"CF_Clu_CruiseSwState": button, "CF_Clu_Vanz": 60}}
    parser = SimpleNamespace(vl=signals, ts_nanos={k: dict.fromkeys(v, self.now) for k, v in signals.items()})
    if not fresh:
      parser.ts_nanos["SCC11"]["VSetDis"] -= 400_000_000
    out = structs.CarState.new_message(canValid=True, gearShifter="drive", gasPressed=gas, standstill=stopped)
    out.cruiseState.available = out.cruiseState.enabled = True
    out.cruiseState.standstill = scc_stop
    self.state.update(out, self.cs, parser, parser, parser)
    self.cs.out = out
    _, frames = self.ci.apply(self.cc.as_reader(), self.now)
    self.buttons = [data[0] & 7 for addr, data, _ in frames if addr == 0x4f1]
    return out

  def test_six_lines_with_real_controller_and_trace_off(self):
    self.tick()
    self.tick()
    self.assertEqual(self.buttons, [Buttons.SET_DECEL])
    lines = dict(debug_lines(self.tick()))
    self.assertEqual(len(lines), 6)
    for slot, text in enumerate(("MAX:100", "MPC:80", "AI:-1.25", "SET-", "TX:1", "OP:1"), 1):
      self.assertIn(text, lines[slot])
    self.assertIn("TGT:80", lines[2])
    self.assertIn("aT:-0.50", lines[3])
    self.ui.userInterface.showDebugMessage = 0
    out = self.tick(99)
    self.assertFalse(debug_lines(out))
    event = messaging.new_message("carState", valid=True)
    event.carState = out
    with log.Event.from_bytes(event.to_bytes()) as decoded:
      d = decoded.carState.carSCustom.sccDebug
      self.assertEqual((d.txCount, d.rxCount, d.requestKph, d.sccKph), (1, 1, 100, 99))
      self.assertEqual(d.responseMs, 20)
      self.assertEqual(d.responseMonoTime - d.requestMonoTime, 20_000_000)

  def test_timeout_does_not_count_a_manual_or_late_change(self):
    self.tick()
    self.tick()
    # Keep the controller live and lose just the SCC responses for half a second.
    for _ in range(50):
      d = self.tick().carSCustom.sccDebug
    self.assertEqual((d.txCount, d.timeouts, d.failureStreak, d.pending), (4, 1, 1, 3))
    self.assertEqual(d.reason, "NO_RESPONSE")
    d = self.tick(99, button=Buttons.SET_DECEL).carSCustom.sccDebug
    self.assertEqual(d.rxCount, 0)
    d = self.tick(99).carSCustom.sccDebug
    self.assertEqual((d.previousMaxKph, d.maxKph, d.maxCause), (100, 99, "SET-"))

  def test_stale_feedback_and_driver_input_never_ack_a_request(self):
    self.tick()
    self.tick()
    d = self.tick(99, fresh=False).carSCustom.sccDebug
    self.assertFalse(d.sccValid)
    self.assertEqual(d.rxCount, 0)
    d = self.tick(98, button=Buttons.SET_DECEL).carSCustom.sccDebug
    self.assertEqual((d.pending, d.rxCount), (0, 0))

  def test_gap_fallback_and_panda_counter_reset(self):
    self.ui.community.cruiseGap = 3
    self.panda.safetyTxBlocked = 2
    d = self.tick(90).carSCustom.sccDebug
    self.assertEqual((d.txBlockedDelta, d.reason), (2, "TX_BLOCK"))
    self.panda.safetyTxBlocked = 0
    self.assertEqual(self.tick(90, step=1100).carSCustom.sccDebug.reason, "NO_CONTROL")
    d = self.tick(90).carSCustom.sccDebug
    self.assertEqual((d.txBlockedDelta, d.reason), (0, "GAP_MISMATCH"))
    self.assertFalse(d.following)
    self.assertEqual(d.safetyModel, "hyundaiCommunity")

  def test_over_max_recovery_and_invalid_plan(self):
    self.plan.speeds = []
    d = self.tick(101).carSCustom.sccDebug
    self.assertEqual((d.overMaxKph, d.reason), (1, "NO_PLAN"))
    self.assertFalse(d.planValid)
    self.assertFalse(self.buttons)
    d = self.tick(100, step=60).carSCustom.sccDebug
    self.assertEqual(d.recoveredMonoTime - d.overMaxMonoTime, 60_000_000)
    self.assertEqual(d.overMaxKph, 0)

  def test_standstill_interrupts_speed_observation(self):
    self.plan.speeds = [110 / 3.6]
    self.tick(90)
    self.tick(90)
    self.assertEqual(self.buttons, [Buttons.RES_ACCEL])
    d = self.tick(91, stopped=True).carSCustom.sccDebug
    self.assertEqual(d.reason, "STOP")
    self.assertEqual((d.pending, d.rxCount), (0, 0))
    self.assertFalse(self.buttons)

  def test_standstill_resume_is_visible_but_not_a_speed_request(self):
    self.ci.CC.frame = 50
    self.cc.cruiseControl.resume = True
    self.tick(90, stopped=True, scc_stop=True)
    self.assertEqual(self.buttons, [Buttons.RES_ACCEL])
    d = self.tick(90, stopped=True, scc_stop=True).carSCustom.sccDebug
    self.assertEqual((d.reason, d.button), ("SCC_STOP", Buttons.RES_ACCEL))
    self.assertEqual((d.txCount, d.pending), (0, 0))

  def test_manual_overrides_and_missing_signals(self):
    self.assertEqual(self.tick(gas=True).carSCustom.sccDebug.reason, "GAS")
    out = self.tick(gas=True, button=Buttons.SET_DECEL)
    d = out.carSCustom.sccDebug
    self.assertEqual((d.maxKph, d.maxCause), (60, "GAS_SET"))
    self.state.sm.all_checks.side_effect = lambda names: names == ["pandaStates"]
    out = self.tick(60)
    self.assertIn("AI:-- aT:--", dict(debug_lines(out))[3])
    self.assertEqual(out.carSCustom.sccDebug.reason, "NO_PLAN")
    self.panda.controlsAllowed = False
    self.assertEqual(self.tick(60).carSCustom.sccDebug.reason, "PANDA_BLOCK")

  def test_pending_requests_match_only_one_change_per_scc_sample(self):
    for _ in range(16):
      self.tick()
    d = self.tick(99).carSCustom.sccDebug
    self.assertEqual((d.txCount, d.rxCount, d.pending), (2, 1, 1))
    self.assertEqual(self.tick(99).carSCustom.sccDebug.rxCount, 1)
    self.assertEqual(self.tick(100).carSCustom.sccDebug.rxCount, 1)
    d = self.tick(99).carSCustom.sccDebug
    self.assertEqual((d.txCount, d.rxCount, d.pending), (2, 2, 0))
