import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace


class TestRecording(unittest.TestCase):
  def test_recording_preference_persists(self):
    from openpilot.common.params import ParamKeyFlag, Params

    with tempfile.TemporaryDirectory() as tmp:
      params = Params(tmp)
      self.assertFalse(params.get_bool("RecordDrivingLogs"))
      for enabled in (True, False):
        params.put_bool("RecordDrivingLogs", enabled, block=True)
        params.clear_all(ParamKeyFlag.CLEAR_ON_MANAGER_START | ParamKeyFlag.CLEAR_ON_ONROAD_TRANSITION)
        self.assertEqual(Params(tmp).get_bool("RecordDrivingLogs"), enabled)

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

  def test_lock_created_after_scan(self):
    segment = self.create("00000001--0123456789--0")

    def offroad():
      (segment / "rlog.lock").touch()
      return True

    self.assertEqual(self.logs.delete_driving_logs(self.root, offroad), 0)
    self.assertTrue((segment / "rlog.zst").exists())

  def test_stop_between_files_and_keep_diagnostics(self):
    segment = self.create("00000001--0123456789--0")
    self.create(segment.name, "fcamera.hevc")
    self.create(segment.name, "notes.txt")
    self.logs.delete_driving_logs(self.root, lambda: len(list(segment.iterdir())) == 3)
    self.assertEqual(self.logs.log_usage(self.root), (1, 4))
    self.assertEqual(self.logs.delete_driving_logs(self.root, lambda: True), 1)
    self.assertEqual([f.name for f in segment.iterdir()], ["notes.txt"])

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
