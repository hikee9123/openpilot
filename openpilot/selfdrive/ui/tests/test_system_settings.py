import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from openpilot.selfdrive.ui import custom_settings as settings


class TestSystemSettings(unittest.TestCase):
  def setUp(self):
    self.values = {"IsOffroad": True, "UpdaterState": "idle"}
    params = Mock()
    params.get.side_effect = self.values.get
    params.get_bool.side_effect = lambda key: bool(self.values.get(key))
    params.put_bool.side_effect = lambda key, value, block: self.values.update({key: value})
    self.state = SimpleNamespace(started=False, ignition=False, engaged=False, params=params)
    self.enterContext(patch.object(settings, "ui_state", self.state))

  def test_preferences_require_offroad_and_ignition_off(self):
    for key in ("UsePrebuilt", "RebuildOnNextBoot", "RecordDrivingLogs"):
      self.assertTrue(settings.set_preference(key, True))
      for attr in ("started", "ignition"):
        setattr(self.state, attr, True)
        self.assertTrue(settings.set_preference(key, False))
        setattr(self.state, attr, False)
      self.values["IsOffroad"] = False
      self.assertTrue(settings.set_preference(key, False))
      self.values["IsOffroad"] = True
      self.assertFalse(settings.set_preference(key, False))

  def test_reboot_rechecks_conditions_after_confirmation(self):
    self.assertTrue(settings.can_reboot())
    for attr in ("started", "ignition", "engaged"):
      setattr(self.state, attr, True)
      settings.reboot()
      setattr(self.state, attr, False)
    self.values["UpdaterState"] = "downloading..."
    settings.reboot()
    self.state.params.put_bool.assert_not_called()
    self.values["UpdaterState"] = "idle"
    settings.reboot()
    self.state.params.put_bool.assert_called_once_with("DoReboot", True, block=True)

  def test_log_worker_rechecks_ignition_and_refreshes_size(self):
    root = Path(self.enterContext(tempfile.TemporaryDirectory()))
    self.enterContext(patch.object(settings.Paths, "log_root", return_value=str(root)))
    segment = root / "000001a3--c20ba54385--0"
    segment.mkdir()
    (segment / "rlog.zst").write_bytes(b"log")
    logs = settings.DrivingLogs()
    self.addCleanup(logs._worker.shutdown)
    logs.refresh()
    self.assertFalse(logs.can_delete())
    logs._job.result(timeout=5)
    logs.update()
    self.assertEqual(logs.usage, "3 B")
    self.assertTrue(logs.can_delete())
    self.state.ignition = True
    logs.delete()
    self.assertIsNone(logs._job)
    self.assertTrue(segment.exists())
    self.state.ignition = False
    logs.delete()
    logs._job.result(timeout=5)
    logs.update()
    self.assertFalse(segment.exists())
    self.assertFalse(logs.can_delete())
    self.assertTrue(logs.usage.endswith("0 B"))
