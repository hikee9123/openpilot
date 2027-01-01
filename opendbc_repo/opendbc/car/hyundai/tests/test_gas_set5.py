import unittest

from opendbc.car.hyundai.custom.gas_set5 import GasSet5


class TestGasSet5(unittest.TestCase):
  def setUp(self):
    self.c = GasSet5()
    self.now = 10_000_000_000
    self.scc = self.now

  def tick(self, gas, speed, vset=82, allowed=True, advance=10_000_000, scc=None):
    self.now += advance
    if scc is not None:
      self.scc = scc
    return self.c.update(gas=gas, allowed=allowed, speed=speed, vset=vset, scc_timestamp=self.scc, now_ns=self.now)

  def test_one_request_per_boundary_waits_for_scc(self):
    self.assertFalse(self.tick(False, 84))
    self.assertFalse(self.tick(True, 84))
    self.assertFalse(self.tick(True, 85))
    self.assertTrue(self.tick(True, 85.5))
    sent = self.now
    self.assertFalse(self.tick(True, 86))
    self.assertFalse(self.tick(True, 86, 85, scc=sent + 1))
    self.assertFalse(self.tick(True, 90, 85))
    self.assertTrue(self.tick(True, 90.5, 85))

  def test_timeout_wrong_response_and_inhibit_require_release(self):
    for outcome in ('timeout', 'wrong', 'inhibit'):
      with self.subTest(outcome=outcome):
        self.setUp()
        self.tick(False, 84)
        self.tick(True, 84)
        self.assertTrue(self.tick(True, 85.5))
        sent = self.now
        if outcome == 'timeout':
          self.assertFalse(self.tick(True, 86, advance=GasSet5.ACK_TIMEOUT_NS + 1))
        elif outcome == 'wrong':
          self.assertFalse(self.tick(True, 86, 100, scc=sent + 1))
        else:
          self.c.inhibit()
        self.assertFalse(self.tick(True, 91, 85))
        self.assertFalse(self.tick(False, 91, 85))
        self.assertFalse(self.tick(True, 91, 85))
        self.assertTrue(self.tick(True, 95.5, 85))

  def test_no_request_when_ineligible_or_already_above(self):
    self.assertFalse(self.tick(True, 84))  # 시작할 때 페달을 밟은 상태면 해제를 기다린다.
    self.assertFalse(self.tick(True, 85.5))
    self.tick(False, 84)
    self.tick(True, 84)
    self.assertFalse(self.tick(True, 85.5, allowed=False))
    self.assertFalse(self.tick(True, 91))
    self.tick(False, 84)
    self.tick(True, 84, vset=90)
    self.assertFalse(self.tick(True, 85.5, vset=90))


if __name__ == '__main__':
  unittest.main()
