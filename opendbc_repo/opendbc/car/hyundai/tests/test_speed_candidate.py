import unittest
from types import SimpleNamespace

from opendbc.car.hyundai.custom.speed_candidate import CANDIDATE_TIMEOUT_NS, SIGNAL_TIMEOUT_NS, SpeedCandidate


class TestSpeedCandidate(unittest.TestCase):
  def setUp(self):
    self.now = 10_000_000_000
    self.clu = {"CF_Clu_Vanz": 90., "CF_Clu_SPEED_UNIT": 0}
    self.scc = {"ACCMode": 1}
    self.cp = SimpleNamespace(vl={"CLU11": self.clu, "SCC12": self.scc}, ts_nanos={
      "CLU11": dict.fromkeys(self.clu, self.now), "SCC12": dict.fromkeys(self.scc, self.now),
      "E_EMS11": {"CR_Vcu_AccPedDep_Pos": self.now}, "TCS13": {"DriverOverride": self.now}})
    self.tracker = SpeedCandidate()

  def update(self, gas=False, brake=False, regen=False, now=None, blocked=False):
    return self.tracker.update(gas, brake, regen, self.cp, self.cp, self.now if now is None else now, blocked)

  def test_release_boundaries_and_hold(self):
    for speed, expected in ((34.9, 0), (35, 30), (89.9, 80), (90, 85), (94.9, 85), (95, 90), (100, 95), (181, 0)):
      self.clu["CF_Clu_Vanz"] = speed
      self.assertEqual(self.update(gas=True), 0)
      self.assertEqual(self.update(), expected)
    self.clu["CF_Clu_Vanz"] = 90
    self.update(gas=True)
    self.assertEqual(self.update(), 85)
    self.clu["CF_Clu_Vanz"] = 89.9
    self.assertEqual(self.update(), 85)  # 다음 페달 해제까지 후보를 다시 계산하지 않는다.
    for timestamps in self.cp.ts_nanos.values():
      for signal in timestamps:
        timestamps[signal] = self.now + CANDIDATE_TIMEOUT_NS
    self.assertEqual(self.update(now=self.now + CANDIDATE_TIMEOUT_NS), 0)

  def test_invalid_signals_and_clear(self):
    self.update(gas=True)
    self.assertEqual(self.update(brake=True), 0)
    self.update(gas=True)
    self.assertEqual(self.update(regen=True), 0)
    self.update(gas=True)
    self.assertEqual(self.update(blocked=True), 0)
    for unit, mode in ((1, 1), (0, 0), (0, 3)):
      self.clu["CF_Clu_SPEED_UNIT"], self.scc["ACCMode"] = unit, mode
      self.update(gas=True)
      self.assertEqual(self.update(), 0)
    self.clu["CF_Clu_SPEED_UNIT"], self.scc["ACCMode"] = 0, 2
    self.update(gas=True)
    self.assertEqual(self.update(), 85)
    self.assertEqual(self.update(now=self.now + SIGNAL_TIMEOUT_NS + 1), 0)


if __name__ == "__main__":
  unittest.main()
