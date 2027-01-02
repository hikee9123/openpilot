import subprocess
import tempfile
import unittest
from pathlib import Path

from openpilot.system.manager import fast_boot


class TestFastBoot(unittest.TestCase):
  def setUp(self):
    tmp = tempfile.TemporaryDirectory()
    self.addCleanup(tmp.cleanup)
    self.base = Path(tmp.name)
    self.root = self.base / "checkout"
    self.root.mkdir()
    self.settings = self.base / "params"
    self.settings.mkdir()
    self.version = self.base / "VERSION"
    self.version.write_text("21")
    self.source = self.root / "source.cc"
    self.source.write_text("source")
    (self.root / ".gitignore").write_text("/.fast_boot_ready\n/out/\n")
    self.git("init", "-q", "-b", "test")
    self.git("add", ".")
    self.git("commit", "-qm", "initial")
    self.builds = 0
    self.binary = self.root / "out/app"
    self.outputs = ("out/app", "out/lib*.so")

  def git(self, *args):
    subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.org", "-c", "commit.gpgsign=false",
                    *args], cwd=self.root, check=True)

  def build(self):
    self.builds += 1
    self.binary.parent.mkdir(exist_ok=True)
    self.binary.write_bytes(b"app")
    (self.binary.parent / "libtest.so").write_bytes(b"lib")

  def boot(self, healthy=True):
    digest, reused = fast_boot.prepare_boot(self.root, self.settings, self.version, self.build, self.outputs)
    if healthy and digest:
      fast_boot.mark_ready(self.root, digest)
    return reused

  def enable(self):
    (self.settings / "UsePrebuilt").write_text("1")

  def test_default_off_and_stable_reuse(self):
    self.assertFalse(self.boot())
    self.assertFalse(self.boot())
    self.enable()
    self.assertTrue(self.boot())
    self.assertTrue(self.boot())
    self.assertEqual(self.builds, 2)
    (self.settings / "UsePrebuilt").write_text("0")
    self.assertFalse(self.boot())
    self.assertFalse((self.root / "prebuilt").exists())

  def test_unconfirmed_boot_and_forced_build(self):
    self.enable()
    self.assertFalse(self.boot())
    self.assertTrue(self.boot(healthy=False))
    self.assertFalse(self.boot())
    self.assertTrue(self.boot())
    (self.settings / "RebuildOnNextBoot").write_text("1")
    self.assertFalse(self.boot())

  def test_update_branch_and_os(self):
    self.enable()
    self.assertFalse(self.boot())
    self.git("commit", "--allow-empty", "-qm", "update")
    self.assertFalse(self.boot())
    self.assertTrue(self.boot())
    self.git("switch", "-qc", "other")
    self.assertFalse(self.boot())
    self.version.write_text("22")
    self.assertFalse(self.boot())
    self.assertTrue(self.boot())

  def test_local_changes_never_seed_a_fast_boot(self):
    self.enable()
    self.boot()
    self.source.write_text("local")
    self.assertFalse(self.boot())
    self.assertFalse(self.boot())
    self.git("restore", "source.cc")
    self.assertFalse(self.boot())
    (self.root / "new.h").touch()
    self.assertFalse(self.boot())

  def test_lost_or_changed_artifacts(self):
    self.enable()
    self.boot()
    self.binary.unlink()
    self.assertFalse(self.boot())
    (self.binary.parent / "libtest.so").unlink()
    self.assertFalse(self.boot())
    self.binary.write_bytes(b"wrong")
    self.assertFalse(self.boot())
    self.assertTrue(self.boot())

  def test_invalid_state_and_missing_os_version(self):
    self.enable()
    self.boot()
    (self.root / fast_boot.READY).write_bytes(b"partial")
    self.assertFalse(self.boot())
    (self.settings / "UsePrebuilt").write_bytes(b"invalid")
    self.assertFalse(self.boot())
    self.enable()
    self.version.unlink()
    self.assertFalse(self.boot())
    self.assertFalse((self.root / fast_boot.READY).exists())

  def test_detached_checkout_never_reuses_build(self):
    self.enable()
    self.boot()
    self.git("switch", "-q", "--detach")
    self.assertFalse(self.boot())
    self.assertFalse((self.root / fast_boot.READY).exists())

  def test_failed_build_invalidates_previous_success(self):
    self.boot()

    def fail():
      raise RuntimeError("build failed")

    with self.assertRaises(RuntimeError):
      fast_boot.prepare_boot(self.root, self.settings, self.version, fail, self.outputs)
    self.enable()
    self.assertFalse(self.boot())
