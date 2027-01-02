from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

from openpilot.common.hardware.hw import Paths
from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.loggerd.driving_logs import delete_driving_logs, log_usage
from openpilot.system.ui.lib.multilang import tr, tr_noop

PREFERENCES = {
  "UsePrebuilt": (tr_noop("Fast boot (Prebuilt)"),
                  tr_noop("Reuse a successful build. Updates, missing files or a failed boot trigger a rebuild.")),
  "RebuildOnNextBoot": (tr_noop("Rebuild on next boot"),
                        tr_noop("Run the normal build once, keeping your fast boot preference.")),
  "RecordDrivingLogs": (tr_noop("Record driving logs"),
                        tr_noop("Save driving data and video on this device. Diagnostic logs are kept separately.")),
}


def can_edit() -> bool:
  return not ui_state.started and not ui_state.ignition and ui_state.params.get_bool("IsOffroad")


def set_preference(key: str, enabled: bool) -> bool:
  if key not in PREFERENCES:
    raise KeyError(key)
  if can_edit():
    ui_state.params.put_bool(key, enabled, block=True)
  return ui_state.params.get_bool(key)


def boot_mode() -> str:
  return tr("Prebuilt") if ui_state.params.get_bool("PrebuiltActive") else tr("Normal build")


def can_reboot() -> bool:
  return can_edit() and not ui_state.engaged and ui_state.params.get("UpdaterState") == "idle"


def reboot():
  if can_reboot():
    ui_state.params.put_bool("DoReboot", True, block=True)


def format_size(size: int) -> str:
  if size >= 1e9:
    return f"{size / 1e9:.2f} GB"
  if size >= 1e6:
    return f"{size / 1e6:.1f} MB"
  return f"{size / 1e3:.1f} KB" if size >= 1e3 else f"{size} B"


class DrivingLogs:
  """Keep disk operations off the render thread and serialize scans with deletion."""
  def __init__(self):
    self._worker = ThreadPoolExecutor(max_workers=1)
    self._job: Future[tuple[int, int]] | None = None
    self._deleting = False
    self._count = 0
    self.usage = ""

  def can_delete(self) -> bool:
    return self._job is None and self._count > 0 and can_edit()

  def refresh(self):
    if self._job is None:
      self._start_job(delete=False)

  def delete(self):
    # The ignition may have changed while the confirmation dialog was open.
    if self.can_delete():
      self._start_job(delete=True)

  def _start_job(self, delete: bool):
    root = Path(Paths.log_root())
    self._deleting = delete
    self.usage = tr("Deleting...") if delete else tr("Calculating...")

    def run():
      if delete:
        delete_driving_logs(root, can_edit)
      return log_usage(root)

    self._job = self._worker.submit(run)

  def update(self):
    if self._job is None or not self._job.done():
      return
    try:
      self._count, size = self._job.result()
      self.usage = format_size(size)
      if self._deleting:
        status = tr("Some logs remain") if self._count else tr("Deleted")
        self.usage = f"{status} · {self.usage}"
    except OSError:
      cloudlog.exception("driving log operation failed")
      self._count = 0
      self.usage = tr("Log operation failed")
    finally:
      self._job = None
