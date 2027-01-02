import unittest
from collections import defaultdict
from types import SimpleNamespace
from unittest.mock import patch

from opendbc.car import gen_empty_fingerprint, structs
from opendbc.car.hyundai.carcontroller import CarController
from opendbc.car.hyundai.custom.community_monitor import CommunityMonitor
from opendbc.car.hyundai.interface import CarInterface
from opendbc.car.hyundai.values import CAR, DBC, Buttons


class TestCommunityMonitor(unittest.TestCase):
  def setUp(self):
    self.monitor = CommunityMonitor()

  def test_echo_age_and_source(self):
    # 카메라 수신·송신 거절·잘못된 체크섬은 송신 완료와 구분한다.
    good = bytes.fromhex("00000004f0000c18")
    bad = bytes.fromhex("00000004f0000d18")
    self.monitor.observe([(100, [(832, good, 128), (832, bad, 128), (832, good, 2), (832, good, 192)])])
    self.assertEqual(self.monitor.returned_counter, 15)
    self.monitor.observe([(10_000_100, [(832, bytes.fromhex("0000000400001c18"), 128)])])
    self.assertEqual(self.monitor.returned_counter, 0)
    self.assertEqual(self.monitor.counter_errors, 0)
    self.monitor.observe([(20_000_100, [(832, good, 128)])])
    self.assertEqual(self.monitor.counter_errors, 1)
    self.monitor.observe([(60_000_100, [])])
    self.assertIsNone(self.monitor.returned_counter)
    self.monitor.observe([])
    self.assertIsNone(self.monitor.returned_counter)

  def test_panda_baseline_and_errors(self):
    bus = SimpleNamespace(totalErrorCnt=1, busOffCnt=0, canCoreResetCnt=0, totalTxLostCnt=0, totalRxLostCnt=1,
                          busOff=False, errorPassive=False, errorWarning=False)
    self.assertFalse(self.monitor.buttons_ready)
    self.monitor.update_bus(bus)
    self.assertTrue(self.monitor.buttons_ready)
    self.monitor.update_bus(None)
    self.assertFalse(self.monitor.buttons_ready)
    bus.totalErrorCnt += 1
    self.monitor.update_bus(bus)
    self.assertFalse(self.monitor.buttons_ready)
    self.assertTrue(self.monitor.can_fault)
    self.assertFalse(self.monitor.steer_fault)
    self.monitor.update_bus(bus)
    self.assertFalse(self.monitor.buttons_ready)

  def test_transient_faults_latch(self):
    for camera, mdps in (([1, 0], [0]), ([0], [1, 0])):
      monitor = CommunityMonitor()
      monitor.update_faults(camera, mdps)
      monitor.update_faults([0], [0])
      self.assertTrue(monitor.steer_fault)
      self.assertFalse(monitor.buttons_ready)

  @patch("opendbc.car.hyundai.custom.interface.Params")
  def test_fault_overrides_stale_command_but_permits_cancel(self, params):
    params.return_value.get_bool.return_value = False
    fingerprint = gen_empty_fingerprint()
    fingerprint[0].update({0x420: 8, 0x421: 8})
    fingerprint[2][0x485] = 4
    cp = CarInterface.get_params(CAR.HYUNDAI_AZERA_HEV_6TH_GEN, fingerprint, [], False, False, False)
    controller = CarController(DBC[CAR.HYUNDAI_AZERA_HEV_6TH_GEN], cp)
    self.monitor.update_faults([1], [])
    cs = SimpleNamespace(out=structs.CarState(), is_metric=True, lkas11=defaultdict(int), lkas11_counter=3,
                         clu11=defaultdict(int), customCS=SimpleNamespace(monitor=self.monitor))
    cs.out.canValid = cs.out.steerFaultPermanent = cs.out.cruiseState.available = True
    cc = structs.CarControl()
    cc.enabled = cc.latActive = True
    cc.actuators.torque = 0.5
    cc.cruiseControl.resume = True
    actuators, msgs = controller.update(cc.as_reader(), cs, 0)
    self.assertEqual(actuators.torqueOutputCan, 0)
    self.assertEqual([a for a, _, _ in msgs], [0x340])
    self.assertEqual(msgs[0][1][2:4], bytes([0, 4]))
    cc.cruiseControl.resume = False
    cc.cruiseControl.cancel = True
    for i in range(12):
      _, msgs = controller.update(cc.as_reader(), cs, (i + 1) * 10_000_000)
    self.assertEqual([d[0] & 7 for a, d, _ in msgs if a == 0x4F1], [Buttons.CANCEL])
