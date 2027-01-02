import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace


class TestRecording(unittest.TestCase):
  def test_log_preferences_default_off_and_persist_independently(self):
    from openpilot.common.params import ParamKeyFlag, Params

    with tempfile.TemporaryDirectory() as tmp:
      params = Params(tmp)
      self.assertIs(params.get_default_value("UploadLogs"), False)
      for key, other in (("RecordDrivingLogs", "UploadLogs"), ("UploadLogs", "RecordDrivingLogs")):
        self.assertFalse(params.get_bool(key))
        for enabled in (True, False):
          params.put_bool(key, enabled, block=True)
          params.clear_all(ParamKeyFlag.CLEAR_ON_MANAGER_START | ParamKeyFlag.CLEAR_ON_ONROAD_TRANSITION)
          self.assertEqual(Params(tmp).get_bool(key), enabled)
          self.assertFalse(params.get_bool(other))

  def test_recording_requires_opt_in(self):
    from openpilot.system.manager.process_config import managed_processes

    values = {}
    params = SimpleNamespace(get_bool=lambda key: values.get(key, False))
    for name in ("loggerd", "encoderd"):
      for not_car in (False, True):
        with self.subTest(process=name, not_car=not_car):
          cp = SimpleNamespace(notCar=not_car)
          run = managed_processes[name].should_run
          values.clear()
          self.assertFalse(run(True, params, cp))
          values["RecordDrivingLogs"] = True
          self.assertFalse(run(False, params, cp))
          self.assertTrue(run(True, params, cp))
          values["DisableLogging"] = True
          self.assertFalse(run(True, params, cp))
    self.assertTrue(managed_processes["camerad"].should_run(True, params, cp))
    self.assertTrue(managed_processes["logmessaged"].should_run(False, params, cp))

  def test_streaming_requires_uploads_independently_of_navigation(self):
    from openpilot.system.manager.process_config import managed_processes

    values = {"NavigationEnabled": True, "IsLiveStreaming": True}
    params = SimpleNamespace(get_bool=lambda key: values.get(key, False))
    for enabled in (False, True):
      values["UploadLogs"] = enabled
      for not_car in (False, True):
        cp = SimpleNamespace(notCar=not_car)
        for name in ("webrtcd", "stream_encoderd"):
          run = managed_processes[name].should_run
          self.assertEqual(run(False, params, cp), enabled)
          self.assertEqual(run(True, params, cp), enabled)
        for name in ("navd", "mapsd", "camerad"):
          self.assertTrue(managed_processes[name].should_run(True, params, cp))
        for name in ("updated", "manage_athenad"):
          self.assertTrue(managed_processes[name].should_run(False, params, cp))


class TestDrivingLogs(unittest.TestCase):
  def setUp(self):
    from openpilot.system.loggerd import driving_logs
    self.logs = driving_logs
    tmp = tempfile.TemporaryDirectory()
    self.addCleanup(tmp.cleanup)
    self.root = Path(tmp.name)

  def create(self, segment, name="rlog.zst"):
    folder = self.root / segment
    folder.mkdir(exist_ok=True)
    (folder / name).write_bytes(b"data")
    return folder

  def test_count_and_delete_only_local_drives(self):
    first = self.create("000001a3--c20ba54385--0")
    for name in ("qlog.zst", "qcamera.ts", "fcamera.hevc", "ecamera.hevc", "dcamera.hevc"):
      self.create(first.name, name)
    old = self.create("2026-12-12--12-34-56--3", "rlog.bz2")
    protected = [self.create(name) for name in ("boot", "crash", "notes", "unknown--1")]
    self.assertEqual(self.logs.log_usage(self.root), (2, 28))
    self.assertEqual(self.logs.delete_driving_logs(self.root, lambda: True), 2)
    self.assertFalse(first.exists() or old.exists())
    self.assertTrue(all((p / "rlog.zst").exists() for p in protected))
    self.assertEqual(self.logs.log_usage(self.root), (0, 0))

  def test_skip_locks_links_and_unrelated_files(self):
    locked = self.create("00000001--0123456789--0")
    (locked / "rlog.lock").touch()
    target = self.create("notes") / "rlog.zst"
    (self.root / "00000001--0123456789--1").symlink_to(target.parent, target_is_directory=True)
    mixed = self.create("00000001--0123456789--2", "notes.txt")
    (mixed / "qlog.zst").symlink_to(target)
    self.assertEqual(self.logs.log_usage(self.root), (1, 4))
    self.assertEqual(self.logs.delete_driving_logs(self.root, lambda: True), 0)
    self.assertTrue((locked / "rlog.zst").exists())
    self.assertTrue((mixed / "notes.txt").exists())
    self.assertTrue(target.exists())

  def test_missing_root_and_empty_logs(self):
    self.assertEqual(self.logs.log_usage(self.root / "missing"), (0, 0))
    self.assertEqual(self.logs.delete_driving_logs(self.root, lambda: True), 0)

  def test_stop_when_ignition_changes(self):
    for i in range(3):
      self.create(f"000001a3--c20ba54385--{i}")
    self.assertEqual(self.logs.delete_driving_logs(self.root, lambda: False), 0)
    self.assertEqual(self.logs.log_usage(self.root), (3, 12))
    self.assertEqual(self.logs.delete_driving_logs(self.root, lambda: len(list(self.root.iterdir())) == 3), 1)
    self.assertEqual(self.logs.log_usage(self.root), (2, 8))
