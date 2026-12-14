import subprocess
from unittest.mock import Mock

import pytest

from openpilot.selfdrive.ui.git_ops import GitError, Repository, remote_name


class Params(dict):
  def get_bool(self, key):
    return bool(self.get(key))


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
