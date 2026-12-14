import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class TestBootLFS(unittest.TestCase):
  def setUp(self):
    temp = tempfile.TemporaryDirectory()
    self.addCleanup(temp.cleanup)
    self.root = Path(temp.name)
    self.env = dict(os.environ, HOME=temp.name, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    self.client = Path(__file__).resolve().parents[3] / "lfs.py"
    self.run_cmd("git", "init", "-q")
    self.run_cmd("git", "config", "lfs.fetchexclude", "*")
    (self.root / ".gitattributes").write_text("updater filter=lfs -text\n")
    self.updater = self.root / "openpilot/updater"
    self.updater.parent.mkdir()
    self.data = b"\x7fELF" + bytes(1024)
    oid = hashlib.sha256(self.data).hexdigest()
    self.cache = self.root / ".git/lfs/objects" / oid[:2] / oid[2:4] / oid
    self.cache.parent.mkdir(parents=True)
    self.cache.write_bytes(self.data)
    self.pointer = f"version https://git-lfs.github.com/spec/v1\noid sha256:{oid}\nsize {len(self.data)}\n".encode()
    self.updater.write_bytes(self.pointer)
    self.updater.chmod(0o755)
    self.run_cmd("git", "add", ".gitattributes", "openpilot/updater")

  def run_cmd(self, *args, check=True):
    return subprocess.run(args, cwd=self.root, env=self.env, capture_output=True, check=check)

  def test_recover_and_boot_offline(self):
    self.run_cmd(sys.executable, self.client, "ensure-runtime")
    self.assertEqual(self.updater.read_bytes(), self.data)
    self.assertTrue(os.access(self.updater, os.X_OK))
    self.cache.unlink()
    self.run_cmd(sys.executable, self.client, "ensure-runtime")
    self.assertFalse(self.cache.exists())

  def test_corrupt_cache(self):
    self.cache.write_bytes(bytes(len(self.data)))
    result = self.run_cmd(sys.executable, self.client, "ensure-runtime", check=False)
    self.assertNotEqual(result.returncode, 0)
    self.assertIn(b"sha256 mismatch", result.stderr)
    self.assertEqual(self.updater.read_bytes(), self.pointer)

  def test_modified_pointer(self):
    changed = self.pointer.replace(b"size 1028", b"size 1029")
    self.updater.write_bytes(changed)
    result = self.run_cmd(sys.executable, self.client, "ensure-runtime", check=False)
    self.assertNotEqual(result.returncode, 0)
    self.assertIn(b"unresolved LFS pointer", result.stderr)
    self.assertEqual(self.updater.read_bytes(), changed)
