import unittest
from unittest.mock import patch

from openpilot.common.hardware.comma import hardware


class TestWifiReboot(unittest.TestCase):
  def setUp(self):
    self.device = hardware.HardwareComma()
    self.version = self.enterContext(patch.object(self.device, "get_os_version", return_value="21"))
    self.time = self.enterContext(patch.object(hardware, "time"))
    self.wlan = self.enterContext(patch.object(hardware, "Path")).return_value
    self.reboot = self.enterContext(patch.object(hardware.subprocess, "check_output"))

  def test_wait_stops_when_adapter_appears(self):
    self.time.monotonic.return_value = 8
    self.wlan.exists.side_effect = [False, True]
    self.device.reboot()
    self.time.sleep.assert_called_once_with(0.1)
    self.reboot.assert_called_once_with(["sudo", "reboot"])

  def test_missing_adapter_does_not_block_reboot(self):
    self.time.monotonic.side_effect = [14.9, 15.0]
    self.wlan.exists.return_value = False
    self.device.reboot()
    self.time.sleep.assert_called_once_with(0.1)
    self.reboot.assert_called_once_with(["sudo", "reboot"])

  def test_other_versions_and_late_reboot_do_not_wait(self):
    self.wlan.exists.return_value = False
    for version, uptime in [("20.8", 8), ("21.1", 8), ("21", 16)]:
      self.version.return_value = version
      self.time.monotonic.return_value = uptime
      self.device.reboot()
    self.time.sleep.assert_not_called()
    self.assertEqual(self.reboot.call_count, 3)
