import unittest

from tools.scripts.car.hyundai_mdps_review import review


class TestMdpsReview(unittest.TestCase):
  def test_camera_fault_uses_only_confirmed_camera_bound_status(self):
    main = bytes.fromhex("811e20c8b84b6a80")
    active = bytes.fromhex("00244cf800000880")
    idle = bytes.fromhex("00000024d4001018")
    fault = bytes.fromhex("00000034d4002018")
    frames = [(0, 0x420, 0, main), (1, 0x340, 2, idle), (2, 0x251, 0, active),
              (3, 0x251, 130, active), (4, 0x340, 128, fault), (5, 0x340, 192, fault),
              (6, 0x340, 2, fault), (7, 0x340, 2, fault)]
    result = review(frames)
    self.assertEqual(result["camera_fault_edges"], 1)
    self.assertEqual(result["confirmed_mdps"], 1)
    self.assertEqual(result["active_status_differences"], 1)
    self.assertEqual(result["availability_differences"], 1)
    self.assertEqual(result["faults_after_active_echo"], 1)

  def test_excludes_stale_main_off_and_corrupt_samples(self):
    main = bytes.fromhex("811e20c8b84b6a80")
    active = bytes.fromhex("00244cf800000880")
    frames = [(0, 0x251, 130, active), (1, 0x420, 0, main), (2, 0x251, 130, active[:-1]),
              (3, 0x251, 130, active[:-1] + b'\x81'), (4, 0x340, 2, bytes.fromhex("00000034d4002118")),
              (1_000_000_001, 0x251, 130, active), (1_000_000_002, 0x420, 0, bytes(8)),
              (1_000_000_003, 0x251, 130, active)]
    result = review(frames)
    self.assertEqual(result["invalid_frames"], 3)
    self.assertEqual(result["confirmed_mdps"], 0)
    self.assertEqual(result["camera_fault_edges"], 0)

  def test_main_off_clears_previous_active_observation(self):
    main = bytes.fromhex("811e20c8b84b6a80")
    frames = [(0, 0x420, 0, main), (1, 0x251, 130, bytes.fromhex("00244cf800000880")),
              (2, 0x420, 0, bytes(8)), (3, 0x420, 0, main),
              (4, 0x340, 2, bytes.fromhex("00000024d4001018")), (5, 0x340, 2, bytes.fromhex("00000034d4002018"))]
    result = review(frames)
    self.assertEqual(result["camera_fault_edges"], 1)
    self.assertEqual(result["faults_after_active_echo"], 0)

  def test_out_of_order_segments(self):
    with self.assertRaises(ValueError):
      review([(10, 0x420, 0, bytes(8)), (1, 0x420, 0, bytes(8))])
