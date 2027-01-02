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
  MAIN_PRESS = (0x4F1, bytes([8, 0, 0, 0]), 0)
  MAIN_RELEASE = (0x4F1, bytes(4), 0)
  SCC_ON = (0x420, bytes([1]) + bytes(7), 0)
  SCC_OFF = (0x420, bytes(8), 0)
  MDPS_IDLE = (0x251, bytes.fromhex("470402cc0037c880"), 0)
  CAMERA_IDLE = (0x340, bytes.fromhex("040000247400b418"), 2)

  def setUp(self):
    self.monitor = CommunityMonitor()

  def test_physical_main_stops_before_scc_off(self):
    m = self.monitor
    m.observe([(1, [self.SCC_OFF, self.MAIN_PRESS]), (2, [self.SCC_ON, self.MDPS_IDLE, self.CAMERA_IDLE])])
    self.assertFalse(m.inhibit_control)
    m.observe([(3, [self.MAIN_PRESS, self.MAIN_RELEASE, (0x4F1, self.MAIN_PRESS[1], 128)])])
    self.assertFalse(m.inhibit_control)
    m.observe([(4, [self.MAIN_PRESS, self.MAIN_RELEASE, self.SCC_ON])])
    self.assertTrue(m.inhibit_control)
    m.observe([(500_000_000, [self.SCC_ON, self.CAMERA_IDLE, self.MDPS_IDLE])])
    self.assertTrue(m.inhibit_control)
    m.observe([(510_000_000, [self.SCC_OFF, self.CAMERA_IDLE, (0x340, self.CAMERA_IDLE[1], 128)])])
    self.assertTrue(m.awaiting_sync)
    next_frame = bytes.fromhex("040000248400c418")
    m.observe([(520_000_000, [(0x340, next_frame, 128), (0x340, next_frame, 2)])])
    self.assertFalse(m.awaiting_sync)
    m.observe([(530_000_000, [self.SCC_ON, self.CAMERA_IDLE, self.MDPS_IDLE])])
    self.assertFalse(m.inhibit_control)

  def test_same_count_with_different_payload_does_not_prove_handover(self):
    m = self.monitor
    m.observe([(1, [self.SCC_ON, self.CAMERA_IDLE, self.MDPS_IDLE]), (2, [self.SCC_OFF])])
    for i in (7, 8):
      camera = bytes([4, 0, 0, 36, i << 4, 0, 64 + (i << 4), 24])
      host = bytes([4, 0, 0, 36, i << 4, 0, 57 + (i << 4), 17])
      m.observe([(i, [(0x340, camera, 2), (0x340, host, 128)])])
    self.assertTrue(m.awaiting_sync)
    m.observe([(10, [self.SCC_ON, self.CAMERA_IDLE, self.MDPS_IDLE])])
    self.assertTrue(m.inhibit_control)

  def test_no_automatic_reentry_after_unsafe_takeover(self):
    active_mdps = (0x251, bytes.fromhex("472402ec0037c880"), 0)
    for bad in ([], [self.CAMERA_IDLE, active_mdps], [self.MDPS_IDLE, (0x340, bytes(8), 2)],
                [self.CAMERA_IDLE, (0x251, bytes.fromhex("470402cd0037c880"), 0)]):
      m = CommunityMonitor()
      m.observe([(1, [self.SCC_OFF, self.MDPS_IDLE, self.CAMERA_IDLE]), (70_000_000, [self.SCC_ON, *bad])])
      self.assertTrue(m.inhibit_control)
      m.observe([(80_000_000, [self.SCC_ON, self.MDPS_IDLE, self.CAMERA_IDLE])])
      self.assertTrue(m.inhibit_control)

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

  @staticmethod
  def healthy_bus():
    return SimpleNamespace(totalErrorCnt=1, busOffCnt=0, canCoreResetCnt=0, totalTxLostCnt=0, totalRxLostCnt=1,
                           busOff=False, errorPassive=False, errorWarning=False)

  def test_panda_baseline_and_errors(self):
    bus = self.healthy_bus()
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

  def test_clean_samples_alone_do_not_clear_faults(self):
    for camera, mdps in (([1, 0], [0]), ([0], [1, 0])):
      monitor = CommunityMonitor()
      monitor.update_faults(camera, mdps)
      monitor.update_faults([0], [0])
      self.assertTrue(monitor.steer_fault)
      self.assertFalse(monitor.buttons_ready)

  def stock_pair(self, extra):
    return [(i * 10_000_000, [*extra, (0x340, data, 2), (0x340, data, 128)])
            for i, data in enumerate((self.CAMERA_IDLE[1], bytes.fromhex("040000248400c418")), start=3)]

  def test_camera_fault_requires_verified_idle_stock_return(self):
    m = self.monitor
    m.update_bus(self.healthy_bus())
    m.observe([(1, [self.SCC_ON, self.MDPS_IDLE, self.CAMERA_IDLE])])
    m.update_faults([1, 0], [0])
    m.update_faults([0], [0])
    self.assertTrue(m.steer_fault)
    # 182--14: ToiFlt dropped while the stock camera still reported state 15.
    for i, raw in enumerate(("3c0000243400ac18", "3c0000244400bc18",
                             "040000247400b418", "040000248400c418")):
      data = bytes.fromhex(raw)
      m.observe([((i + 1) * 10_000_000, [self.SCC_OFF, self.MDPS_IDLE, (0x340, data, 2), (0x340, data, 128)])])
      m.update_faults([0], [0])
      self.assertEqual(m.steer_fault, i < 3)
    self.assertFalse(m.awaiting_sync)
    m.observe([(50_000_000, [self.SCC_ON, self.MDPS_IDLE, self.CAMERA_IDLE])])
    self.assertTrue(m.inhibit_control)

  def test_camera_recovery_requires_fresh_inputs_and_healthy_bus(self):
    for missing in ('main', 'mdps', 'bus', 'bus_error'):
      with self.subTest(missing=missing):
        m = CommunityMonitor()
        bus = self.healthy_bus()
        bus.errorPassive = missing == 'bus_error'
        m.update_bus(None if missing == 'bus' else bus)
        m.update_faults([1], [0])
        m.observe([(1, [self.SCC_OFF, self.MDPS_IDLE])])
        extra = [msg for name, msg in (('main', self.SCC_OFF), ('mdps', self.MDPS_IDLE)) if name != missing]
        m.observe(self.stock_pair(extra))
        self.assertTrue(m.camera_fault)
        self.assertFalse(m.buttons_ready)

  def test_new_physical_main_after_verified_return(self):
    m = self.monitor
    m.update_bus(self.healthy_bus())
    m.update_faults([1], [0])
    m.observe(self.stock_pair([self.SCC_OFF, self.MDPS_IDLE]))
    self.assertFalse(m.steer_fault)
    m.observe([(50_000_000, [self.MAIN_PRESS, self.SCC_ON, self.MDPS_IDLE, self.CAMERA_IDLE])])
    self.assertFalse(m.inhibit_control)

  def test_stock_return_cannot_clear_mdps_fault(self):
    m = self.monitor
    m.update_bus(self.healthy_bus())
    m.observe([(1, [self.SCC_ON, self.MDPS_IDLE, self.CAMERA_IDLE])])
    m.update_faults([1], [1, 0])
    m.observe(self.stock_pair([self.SCC_OFF, self.MDPS_IDLE]))
    m.update_faults([0], [0])
    self.assertFalse(m.camera_fault)
    self.assertTrue(m.mdps_fault)
    self.assertTrue(m.steer_fault)

  @patch("opendbc.car.hyundai.custom.interface.Params")
  def make_controller(self, params):
    params.return_value.get_bool.return_value = False
    fingerprint = gen_empty_fingerprint()
    fingerprint[0].update({0x420: 8, 0x421: 8})
    fingerprint[2][0x485] = 4
    cp = CarInterface.get_params(CAR.HYUNDAI_AZERA_HEV_6TH_GEN, fingerprint, [], False, False, False)
    controller = CarController(DBC[CAR.HYUNDAI_AZERA_HEV_6TH_GEN], cp)
    cs = SimpleNamespace(out=structs.CarState(), is_metric=True, lkas11=defaultdict(int), lkas11_counter=3,
                         clu11=defaultdict(int), customCS=SimpleNamespace(monitor=self.monitor))
    cs.out.canValid = cs.out.cruiseState.available = True
    cc = structs.CarControl()
    cc.enabled = cc.latActive = True
    cc.actuators.torque = 0.5
    cc.cruiseControl.resume = True
    return controller, cs, cc

  def test_early_release_without_existing_fault(self):
    controller, cs, cc = self.make_controller()
    self.monitor.observe([(1, [self.MDPS_IDLE, self.CAMERA_IDLE, self.SCC_ON])])
    _, msgs = controller.update(cc.as_reader(), cs, 1)
    self.assertTrue(msgs[0][1][3] & 8)
    self.assertEqual(msgs[0][1][4] >> 4, cs.lkas11_counter + 1)
    for i, button in enumerate([self.MAIN_PRESS, self.MAIN_RELEASE, self.MAIN_RELEASE]):
      self.monitor.observe([(i + 2, [button])])
      act, msgs = controller.update(cc.as_reader(), cs, i + 2)
      self.assertFalse(self.monitor.steer_fault)
      self.assertEqual(act.torqueOutputCan, 0)
      self.assertEqual([a for a, _, _ in msgs], [0x340])
      self.assertEqual(msgs[0][1][2:4], bytes([0, 4]))
      self.assertEqual(msgs[0][1][4] >> 4, cs.lkas11_counter + 2 + i)
    self.monitor.observe([(5, [self.SCC_OFF])])
    cs.out.cruiseState.available = False
    _, msgs = controller.update(cc.as_reader(), cs, 5)
    self.assertEqual(msgs, [])

  def test_rejected_release_keeps_steering_off_and_counter_advancing(self):
    controller, cs, cc = self.make_controller()
    cs.lkas11_counter = 7
    m = self.monitor
    m.observe([(1, [self.MDPS_IDLE, self.CAMERA_IDLE, self.SCC_ON])])
    controller.update(cc.as_reader(), cs, 1)
    m.observe([(2, [self.MAIN_PRESS, (0x340, bytes.fromhex("040000248400c418"), 128)])])
    _, msgs = controller.update(cc.as_reader(), cs, 2)
    self.assertEqual(msgs[0][1][4] >> 4, 9)
    cs.lkas11_counter = 9
    m.observe([(3, [(0x340, msgs[0][1], 192), (0x340, bytes.fromhex("040000249400d418"), 2)])])
    _, msgs = controller.update(cc.as_reader(), cs, 3)
    self.assertEqual(m.returned_counter, 8)
    self.assertEqual(msgs[0][1][4] >> 4, 10)
    self.assertEqual(msgs[0][1][2:4], bytes([0, 4]))
    m.observe([(4, [self.SCC_ON])])
    _, msgs = controller.update(cc.as_reader(), cs, 4)
    self.assertEqual(msgs[0][1][4] >> 4, 11)
    self.assertEqual(msgs[0][1][2:4], bytes([0, 4]))

  def test_fault_overrides_stale_command_but_permits_cancel(self):
    controller, cs, cc = self.make_controller()
    self.monitor.update_faults([1], [])
    cs.out.steerFaultPermanent = True
    actuators, msgs = controller.update(cc.as_reader(), cs, 0)
    self.assertEqual(actuators.torqueOutputCan, 0)
    self.assertEqual([a for a, _, _ in msgs], [0x340])
    self.assertEqual(msgs[0][1][2:4], bytes([0, 4]))
    cc.cruiseControl.resume = False
    cc.cruiseControl.cancel = True
    for i in range(12):
      _, msgs = controller.update(cc.as_reader(), cs, (i + 1) * 10_000_000)
    self.assertEqual([d[0] & 7 for a, d, _ in msgs if a == 0x4F1], [Buttons.CANCEL])
