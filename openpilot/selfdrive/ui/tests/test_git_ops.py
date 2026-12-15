import subprocess
from unittest.mock import Mock

import pytest

from openpilot.selfdrive.ui.git_ops import GitError, Repository, UpdateMonitor, remote_name


class Params(dict):
  def get_bool(self, key):
    return bool(self.get(key))

  def put(self, key, value, block=False):
    self[key] = value


def test_request_ignores_old_failures_and_recovers_after_slow_download():
  params = Params(UpdaterState="idle", UpdateFailedCount=2, LastUpdateException="old")
  monitor = UpdateMonitor(params)
  monitor.before_request(0.)
  monitor.result("requested")
  monitor.refresh(10., True)
  assert monitor.status == "requested"
  params["UpdaterState"] = "downloading..."
  monitor.refresh(11., True)
  monitor.refresh(911., True)
  assert monitor.status == "stalled"
  params["UpdaterState"] = "finalizing update..."
  monitor.refresh(915., True)
  assert monitor.status == "requested"
  params["UpdateAvailable"] = True
  monitor.refresh(926., True)
  assert monitor.status == "pending"
  params["UpdateAvailable"] = False
  monitor.refresh(927., True)
  assert params["CustomGitUpdateStatus"] == "idle"


@pytest.mark.parametrize(("change", "elapsed", "expected"), [
  ({"UpdateFailedCount": 4}, 2., "failed"), ({"LastUpdateException": "new"}, 3., "failed"), ({}, 120., "timeout"),
])
def test_new_failures_and_timeout(change, elapsed, expected):
  params = Params(UpdaterState="idle", UpdateFailedCount=3)
  monitor = UpdateMonitor(params)
  monitor.before_request(10.)
  monitor.result("requested")
  params.update(change)
  monitor.refresh(10. + elapsed, True)
  assert monitor.status == "failed" and params["CustomGitUpdateError"] == expected


def test_interruption_and_restart():
  params = Params(UpdaterState="idle")
  monitor = UpdateMonitor(params)
  monitor.before_request(1.)
  monitor.result("requested")
  assert UpdateMonitor(params).status == "interrupted"
  monitor.refresh(2., False)
  assert monitor.status == "interrupted"
  params["UpdateAvailable"] = True
  monitor.refresh(4., True)
  assert monitor.status == "pending"


def git(repo, *args):
  return subprocess.check_output(["git", "-c", "user.name=Test", "-c", "user.email=test@example.org", "-c", "commit.gpgSign=false",
                                  *args], cwd=repo, text=True).strip()


@pytest.fixture
def checkout(tmp_path):
  # Two disposable repositories. Exercise fetch and prune locally with no published changes.
  source, device = tmp_path / "source", tmp_path / "device"
  git(tmp_path, "init", "-b", "master_2612", str(source))
  git(source, "commit", "--allow-empty", "-m", "base")
  git(source, "branch", "obsolete")
  git(tmp_path, "clone", "--no-local", str(source), str(device))
  git(source, "branch", "-d", "obsolete")
  params = Params(IsOffroad=True, UpdaterState="idle", UpdaterTargetBranch="master_2612")
  return source, Repository(device), params, Mock()


def test_sync_and_download_do_not_change_checkout(checkout):
  source, repo, params, request = checkout
  expected = repo.checkout()
  assert expected.branch == "master_2612"
  assert repo.run(expected, False, params, lambda: True, request) == "current"
  assert "obsolete" not in git(repo.root, "branch", "-r")
  git(source, "commit", "--allow-empty", "-m", "remote")
  assert repo.run(expected, False, params, lambda: True, request) == "synced"
  request.assert_not_called()
  assert repo.run(expected, True, params, lambda: True, request) == "requested"
  request.assert_called_once_with()
  assert repo.checkout() == expected and not git(repo.root, "status", "--porcelain")


def test_update_guards(checkout):
  source, repo, params, request = checkout
  expected = repo.checkout()
  for key, value, reason in (("IsOffroad", False, "offroad"), ("IsEngaged", True, "offroad"), ("UpdaterState", "checking...", "busy"),
                             ("UpdateAvailable", True, "busy"), ("UpdaterTargetBranch", "master", "target"), ("DisableUpdates", True, "disabled")):
    with pytest.raises(GitError, match=reason):
      repo.run(expected, True, Params(params, **{key: value}), lambda: True, request)
  git(source, "commit", "--allow-empty", "-m", "remote")
  with pytest.raises(GitError, match="offroad"):
    repo.run(expected, True, params, Mock(side_effect=[True, False]), request)
  (repo.root / "local.py").write_text("local edits")
  with pytest.raises(GitError, match="dirty"):
    repo.run(expected, True, params, lambda: True, request)
  assert (repo.root / "local.py").read_text() == "local edits"
  git(repo.root, "add", "local.py")
  git(repo.root, "commit", "-m", "local")
  with pytest.raises(GitError, match="changed"):
    repo.run(expected, True, params, lambda: True, request)
  with pytest.raises(GitError, match="diverged"):
    repo.run(repo.checkout(), True, params, lambda: True, request)
  request.assert_not_called()


def test_remote_selection_and_detached_head(checkout):
  _, repo, params, request = checkout
  git(repo.root, "remote", "rename", "origin", "fork")
  assert repo.checkout().remote == "fork"
  with pytest.raises(GitError, match="target"):
    repo.run(repo.checkout(), True, params, lambda: True, request)
  git(repo.root, "checkout", "--detach")
  with pytest.raises(GitError, match="tracking"):
    repo.checkout()
  request.assert_not_called()


def test_remote_label_hides_credentials():
  assert remote_name("https://user:password@github.com/owner/repo.git?token=secret") == "github.com/owner/repo"
  assert remote_name("git@github.com:owner/repo.git") == "github.com/owner/repo"


def test_runtime_lfs_status_is_read_only(tmp_path):
  git(tmp_path, "init")
  repo = Repository(tmp_path)
  assert repo.unresolved_lfs() is None
  runtime = tmp_path / "openpilot"
  runtime.mkdir()
  paths = [runtime / "model file", runtime / "updater", runtime / "asset", tmp_path / "docs"]
  for path in paths:
    path.write_bytes(b"data")
  git(tmp_path, "add", ".")
  (tmp_path / ".gitattributes").write_text("* filter=lfs -text\n")
  assert repo.unresolved_lfs() == 0
  pointer = b"version https://git-lfs.github.com/spec/v1\n"
  paths[0].unlink()
  paths[1].write_bytes(pointer)
  paths[2].write_bytes(b"")
  paths[3].write_bytes(pointer)
  assert repo.unresolved_lfs() == 3
  assert not paths[0].exists() and paths[1].read_bytes() == pointer
