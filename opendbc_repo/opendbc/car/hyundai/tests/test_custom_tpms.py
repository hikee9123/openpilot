import unittest
from types import SimpleNamespace

from opendbc.car.hyundai.custom.tpms import TPMS_SIGNALS, TPMS_TIMEOUT_NS, tpms_values


class TestCustomTpms(unittest.TestCase):
  def setUp(self):
    self.t = 10_000_000_000
    self.values: dict[str, float] = dict(zip(TPMS_SIGNALS, (38, 37, 255, 0), strict=True), UNIT=0)
    self.times = dict.fromkeys((*TPMS_SIGNALS, "UNIT"), self.t)
    self.parser = SimpleNamespace(vl={"TPMS11": self.values}, ts_nanos={"TPMS11": self.times})

  def test_individual_values_and_timeout(self):
    self.assertEqual(tpms_values(self.parser, self.t), (38., 37., 0., 0.))
    self.assertEqual(tpms_values(self.parser, self.t + TPMS_TIMEOUT_NS + 1), (0.,) * 4)
    self.times["PRESSURE_FR"] = self.t - TPMS_TIMEOUT_NS - 1
    self.assertEqual(tpms_values(self.parser, self.t), (38., 0., 0., 0.))
    self.times["PRESSURE_FR"] = self.t
    self.assertEqual(tpms_values(self.parser, self.t), (38., 37., 0., 0.))

  def test_missing_future_and_unknown_unit(self):
    self.assertEqual(tpms_values(SimpleNamespace(vl={}, ts_nanos={}), self.t), (0.,) * 4)
    self.assertEqual(tpms_values(self.parser, self.t - 1), (0.,) * 4)
    for unit in (1, 2, 3):
      self.values["UNIT"] = unit
      self.assertEqual(tpms_values(self.parser, self.t), (0.,) * 4)
    self.values["UNIT"] = 0
    self.values["PRESSURE_FL"] = float("nan")
    self.assertEqual(tpms_values(self.parser, self.t), (0., 37., 0., 0.))


if __name__ == "__main__":
  unittest.main()
