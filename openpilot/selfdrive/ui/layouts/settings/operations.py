import os
import signal
import threading
import time
from pathlib import Path

from openpilot.common.basedir import BASEDIR
from openpilot.common.hardware import PC
from openpilot.common.realtime import drop_realtime
from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.ui.git_ops import GitError, Repository
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.lib.multilang import tr, tr_noop
from openpilot.system.ui.widgets import DialogResult
from openpilot.system.ui.widgets.confirm_dialog import ConfirmDialog
from openpilot.system.ui.widgets.list_view import button_item, text_item, toggle_item

STATUS = {
  "idle": tr_noop("Ready"),
  "running": tr_noop("Working…"),
  "current": tr_noop("Already up to date"),
  "synced": tr_noop("Remote refs synced"),
  "requested": tr_noop("Download requested"),
  "pending": tr_noop("Install in Software"),
  "failed": tr_noop("Update failed"),
  "timeout": tr_noop("Git timed out"),
  "git": tr_noop("Git operation failed"),
  "tracking": tr_noop("Check upstream"),
  "offroad": tr_noop("Turn ignition off"),
  "busy": tr_noop("Check Software"),
  "changed": tr_noop("Checkout changed"),
  "target": tr_noop("Check origin and branch"),
  "disabled": tr_noop("Updater unavailable"),
  "dirty": tr_noop("Local changes found"),
  "fetch": tr_noop("Fetch failed"),
  "missing": tr_noop("Remote branch missing"),
  "diverged": tr_noop("History diverged"),
  "interrupted": tr_noop("Operation interrupted"),
}


def offroad():
  return not ui_state.started and not ui_state.ignition and ui_state.params.get_bool("IsOffroad") and not ui_state.params.get_bool("IsEngaged")


def request_download():
  sm = ui_state.sm
  if PC or not offroad() or not sm.valid["managerState"] or not sm.alive["managerState"]:
    raise GitError("disabled")
  for proc in sm["managerState"].processes:
    if proc.name == "updated" and proc.running and proc.shouldBeRunning and proc.pid > 1:
      # Reject a stale managerState PID before sending the standard download signal.
      if Path(f"/proc/{proc.pid}/cmdline").read_bytes().split(b"\0")[0] == b"openpilot.system.updated.updated":
        os.kill(proc.pid, signal.SIGHUP)
        return
  raise GitError("disabled")


class Operations:
  def __init__(self):
    self.repo = Repository(BASEDIR)
    self.params = ui_state.params
    self.busy = False
    self.prompt = None
    self.requested_at = 0.
    self.next_refresh = 0.
    self.status = self.params.get("CustomGitUpdateStatus") or "idle"
    if self.status in ("running", "requested"):
      self.status = "interrupted"
    if self.status == "pending" and not self.params.get_bool("UpdateAvailable"):
      self.status = "idle"
    self.error = self.params.get("CustomGitUpdateError") or ""
    self.record = toggle_item(lambda: tr("Enable logging"),
                              lambda: tr("Save drives, camera recordings and boot logs. Existing uploads, diagnostic logs and live streams are unaffected."),
                              self.params.get("EnableLogging") is not False, lambda value: self.save("EnableLogging", value), enabled=self.editable)
    self.ota = toggle_item(lambda: tr("Disable OTA updates"),
                           lambda: tr("Applies when the updater next starts. Re-enable OTA before requesting a download."),
                           self.params.get_bool("DisableUpdates"), lambda value: self.save("DisableUpdates", value), enabled=self.editable)
    self.items = [
      self.record, self.ota,
      button_item(lambda: tr("Sync remote branches"), lambda: tr("SYNC"),
                  lambda: tr("Fetch the tracked remote and prune its stale tracking branches. Local files are preserved."),
                  lambda: self.confirm(False), enabled=self.editable),
      button_item(lambda: tr("Update from remote"), lambda: tr("UPDATE"),
                  lambda: tr("Stage the current origin branch with the system updater. Install from Software after download."),
                  lambda: self.confirm(True), enabled=lambda: not PC and self.editable() and not self.ota.action_item.get_state()),
      text_item(lambda: tr("Git status"), self.status_text,
                description=lambda: tr("Turn ignition off to change recording or update settings. Tap for the latest result.") + " " +
                                    tr(STATUS.get(self.error or self.status, STATUS["idle"]))),
    ]

  def editable(self):
    return not self.busy and self.status != "requested" and offroad() and self.params.get("UpdaterState") in (None, "idle")

  def save(self, key, value):
    if self.editable():
      self.params.put_bool(key, value, block=True)
    else:
      self.result("failed", "offroad")
    self.next_refresh = 0.

  def refresh(self):
    if not self.busy and self.prompt is not None:
      checkout, update = self.prompt
      self.prompt = None
      if self.editable():
        self.show_prompt(checkout, update)
    if time.monotonic() < self.next_refresh:
      return
    self.next_refresh = time.monotonic() + 1.
    self.record.action_item.set_state(self.params.get("EnableLogging") is not False)
    self.ota.action_item.set_state(self.params.get_bool("DisableUpdates"))
    if self.status == "requested" and not self.busy:
      if self.params.get_bool("UpdateAvailable"):
        self.result("pending")
      elif not offroad():
        self.result("interrupted")
      elif self.params.get("UpdaterState") in (None, "idle"):
        elapsed = time.monotonic() - self.requested_at
        if self.params.get("UpdateFailedCount") and elapsed > 5:
          self.result("failed", "failed")
        elif elapsed > 120:
          self.result("failed", "timeout")

  def status_text(self):
    if self.busy:
      return tr(STATUS["running"])
    return tr(STATUS.get(self.error or self.status, STATUS["idle"]))

  def result(self, status, error=""):
    self.status, self.error = status, error
    if status == "requested":
      self.requested_at = time.monotonic()
    self.params.put("CustomGitUpdateStatus", status, block=True)
    self.params.put("CustomGitUpdateError", error, block=True)
    if error:
      cloudlog.warning(f"Custom Git operation failed: {error}")
    else:
      cloudlog.info(f"Custom Git operation: {status}")

  def confirm(self, update):
    if not self.editable():
      return
    self.busy = True

    def lookup():
      try:
        drop_realtime()
        checkout = self.repo.checkout()
        self.prompt = checkout, update
      except GitError as e:
        self.result("failed", str(e))
      finally:
        self.busy = False

    threading.Thread(target=lookup, daemon=True, name="git-lookup").start()

  def show_prompt(self, checkout, update):
    def confirmed(answer):
      if answer != DialogResult.CONFIRM or not self.editable():
        return
      self.busy = True

      def worker():
        try:
          drop_realtime()
          self.result("running")
          self.result(self.repo.run(checkout, update, self.params, offroad, request_download))
        except GitError as e:
          self.result("failed", str(e))
        except Exception:
          self.result("failed", "git")
        finally:
          self.busy = False

      threading.Thread(target=worker, daemon=True, name="custom-git").start()

    prompt = tr("Prepare an update for this branch?") if update else tr("Fetch and prune tracking branches for this remote?")
    gui_app.push_widget(ConfirmDialog(f"{prompt}\n{checkout.label}", tr("UPDATE") if update else tr("SYNC"), callback=confirmed))
