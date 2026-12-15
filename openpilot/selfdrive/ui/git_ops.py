"""Offroad Git checks. Only the system updater prepares an installable checkout."""
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit


class GitError(Exception):
  pass


class UpdateMonitor:
  """Observe the system updater without downloading or installing anything here."""
  def __init__(self, params):
    self.params = params
    self.status = params.get("CustomGitUpdateStatus") or "idle"
    self.error = params.get("CustomGitUpdateError") or ""
    self.phase = ""
    self.phase_since = 0.
    self.initial_failures = 0
    self.initial_error = None
    if self.status in ("running", "requested"):
      self.status, self.error = "interrupted", ""

  def result(self, status, error=""):
    self.params.put("CustomGitUpdateStatus", status, block=True)
    self.params.put("CustomGitUpdateError", error, block=True)
    self.error, self.status = error, status

  def before_request(self, now):
    self.initial_failures = self.params.get("UpdateFailedCount") or 0
    self.initial_error = self.params.get("LastUpdateException")
    self.phase, self.phase_since = "idle", now

  def refresh(self, now, offroad):
    if self.status not in ("requested", "pending", "stalled", "interrupted"):
      return
    if self.params.get_bool("UpdateAvailable"):
      if self.status != "pending":
        self.result("pending")
      return
    if self.status == "pending":
      self.result("idle")
      return
    if self.status == "interrupted":
      return
    if not offroad:
      self.result("interrupted")
      return

    phase = self.params.get("UpdaterState") or "idle"
    if phase != self.phase:
      self.phase, self.phase_since = phase, now
      if self.status == "stalled":
        self.result("requested")
    elapsed = now - self.phase_since
    if phase == "idle":
      failures = self.params.get("UpdateFailedCount") or 0
      error = self.params.get("LastUpdateException")
      if failures > self.initial_failures or (error and error != self.initial_error):
        self.result("failed", "failed")
      elif elapsed >= 120:
        self.result("failed", "timeout")
    elif elapsed >= 900 and self.status != "stalled":
      # A slow transfer can still succeed. Never cancel the updater on a UI timeout.
      self.result("stalled")


def remote_name(url: str) -> str:
  # Never pass credentials, query strings or fragments to the UI or logs.
  if re.fullmatch(r"[^/@:]+@[^/:]+:.+", url):
    url = "ssh://" + url.replace(":", "/", 1)
  try:
    parsed = urlsplit(url)
  except ValueError:
    return "?"
  return ((parsed.hostname or "") + parsed.path).removesuffix(".git")


@dataclass(frozen=True)
class Checkout:
  branch: str
  remote: str
  url: str = field(repr=False)
  commit: str

  @property
  def label(self):
    return f"{self.remote} · {remote_name(self.url)}\n{self.branch} · {self.commit[:10]}"


class Repository:
  def __init__(self, root: str | Path):
    self.root = root

  def git(self, *args: str, network=False) -> str:
    try:
      result = subprocess.run(["git", "--no-optional-locks", *args], cwd=self.root, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, encoding="utf-8", errors="replace",
                              timeout=90 if network else 12, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    except subprocess.TimeoutExpired as e:
      raise GitError("timeout") from e
    except OSError as e:
      raise GitError("git") from e
    if result.returncode:
      raise GitError("fetch" if network else "git")
    return result.stdout.strip()

  def unresolved_lfs(self) -> int | None:
    """Check the same runtime paths as the launcher, without fetching or hashing models."""
    entries = self.git("ls-files", "-z", ":(attr:filter=lfs)openpilot/")
    if not entries:
      return None
    missing = 0
    for name in entries.rstrip("\0").split("\0"):
      path = Path(self.root) / name
      try:
        size = path.stat().st_size
        if not size or (size <= 1024 and path.read_bytes().startswith(b"version https://git-lfs.github.com/spec/v1")):
          missing += 1
      except FileNotFoundError:
        missing += 1
    return missing

  def checkout(self) -> Checkout:
    try:
      branch = self.git("symbolic-ref", "--short", "HEAD")
      remote = self.git("config", "--get", f"branch.{branch}.remote")
      if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*", remote):
        raise GitError("tracking")
      if self.git("config", "--get", f"branch.{branch}.merge") != f"refs/heads/{branch}":
        raise GitError("tracking")
      url = self.git("remote", "get-url", remote)
      return Checkout(branch, remote, url, self.git("rev-parse", "--verify", "HEAD"))
    except GitError as e:
      if str(e) == "timeout":
        raise
      raise GitError("tracking") from e

  def run(self, expected: Checkout, update: bool, params, offroad, request_download) -> str:
    def check():
      if not offroad() or not params.get_bool("IsOffroad") or params.get_bool("IsEngaged"):
        raise GitError("offroad")
      if params.get_bool("UpdateAvailable") or params.get("UpdaterState") not in (None, "idle"):
        raise GitError("busy")
      if self.checkout() != expected:
        raise GitError("changed")
      if update:
        # updated fetches origin in a separate overlay. Never redirect a different upstream to origin.
        if expected.remote != "origin" or params.get("UpdaterTargetBranch") not in (None, "", expected.branch):
          raise GitError("target")
        if params.get_bool("DisableUpdates") or params.get("UpdaterState") != "idle":
          raise GitError("disabled")
        if self.git("status", "--porcelain", "--untracked-files=normal", "--ignore-submodules=none"):
          raise GitError("dirty")

    check()
    remote = expected.remote
    self.git("fetch", "--no-tags", "--no-prune-tags", "--prune", "--no-recurse-submodules", "--refmap=", remote,
             f"+refs/heads/*:refs/remotes/{remote}/*", network=True)
    check()
    ref = f"refs/remotes/{remote}/{expected.branch}"
    try:
      tip = self.git("rev-parse", "--verify", ref)
    except GitError as e:
      raise GitError("missing") from e
    if tip == expected.commit:
      return "current"
    if not update:
      return "synced"
    try:
      self.git("merge-base", "--is-ancestor", expected.commit, tip)
    except GitError as e:
      raise GitError("diverged") from e
    check()
    request_download()
    return "requested"
