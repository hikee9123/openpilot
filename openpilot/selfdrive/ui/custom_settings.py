from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import NamedTuple

from openpilot.common.hardware.hw import Paths
from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.ui.custom_params import RANGES, custom_setting_editable, update_custom_setting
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


def open_road_preview():
  if can_edit():
    from openpilot.selfdrive.ui.onroad.road_preview import show_preview
    show_preview()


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


class Option(NamedTuple):
  key: str
  title: str
  description: str
  step: int = 1

  @property
  def toggle(self) -> bool:
    return RANGES[self.key] == (0, 1)

  @property
  def value(self) -> int:
    return ui_state.custom_settings[self.key]

  def editable(self) -> bool:
    return can_edit() and custom_setting_editable(self.key, ui_state.started, ui_state.ignition, ui_state.custom_settings)

  def save(self, value: int):
    if self.editable() and self.value != value:
      ui_state.custom_settings = update_custom_setting(ui_state.params, self.key, value)

  def label(self) -> str:
    value = self.value
    if self.key == "ParamCruiseMode":
      return f"{tr('Custom mode')} {value}" if value else "OFF"
    if self.key == "ParamCruiseGap":
      return str(value) if value else tr("Custom not used")
    if self.key == "ParamAutoLaneChange":
      return f"{value / 100:.1f} s" if value else tr("Custom manual")
    if self.key == "ParamBrightness":
      return f"{value:+d}" if value else tr("Custom automatic")
    if self.key == "ParamAutoScreenOff":
      return f"{value * 10} s" if value else tr("Custom default")
    if self.key == "ParamAutoEngage" and value == 30:
      return "OFF"
    return f"{value} km/h"


DISPLAY_GROUP = tr_noop("Custom Display")
OPTION_GROUPS = (
  (tr_noop("Custom Cruise"), (
    Option("ParamCruiseMode", tr_noop("Custom cruise control mode"),
           tr_noop("Zero disables custom speed control; other values currently enable it.")),
    Option("ParamCruiseGap", tr_noop("Custom following distance"),
           tr_noop("Use the speed plan at the selected stock following distance.")),
    Option("ParamCurveSpeedLimit", tr_noop("Custom curve speed"), tr_noop("Adjust speed for curvature above this speed."), 5),
    Option("ParamAutoEngage", tr_noop("Custom automatic cruise engagement"),
           tr_noop("Request engagement above this speed when the accelerator and other conditions are met."), 5),
    Option("ParamAutoLaneChange", tr_noop("Custom lane change delay"), tr_noop("Set the delay after using the turn signal."), 50),
  )),
  (DISPLAY_GROUP, (
    Option("ParamBrightness", tr_noop("Custom brightness adjustment"), tr_noop("Adjust automatic screen brightness.")),
    Option("ParamAutoScreenOff", tr_noop("Custom screen timeout"), tr_noop("Screen timeout while ignition is off.")),
    Option("ShowCarTracking", tr_noop("Custom vehicle tracking"), tr_noop("Show lead vehicles with stock longitudinal control.")),
    Option("ShowDebugMessage", tr_noop("Custom debug messages"), tr_noop("Show up to six trace lines in a separate box on the driving screen.")),
    Option("ShowSystemInfo", tr_noop("Custom system information"), tr_noop("Show CPU and memory usage.")),
  )),
  (tr_noop("Custom Vehicle"), (
    Option("tpms", tr_noop("Custom tire pressure"), tr_noop("Show tire pressures on the driving screen.")),
    Option("ShowLeadDistance", tr_noop("Custom lead distance"), tr_noop("Show lead vehicle distance on the driving screen.")),
    Option("ShowCruiseGap", tr_noop("Custom gap display"), tr_noop("Show the stock cruise following distance.")),
    Option("ShowVehicleDiagnostics", tr_noop("Custom vehicle diagnostics"), tr_noop("Show the vehicle brake input value.")),
  )),
)
