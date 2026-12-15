import textwrap
import threading
import time

import raylib_nb as rl

from openpilot.common.hardware import HARDWARE
from openpilot.selfdrive.modeld.model_make import ModelCompiler, drop_priority, log_tail
from openpilot.selfdrive.modeld.model_selection import MODELS, STOCK, Selection, artifact, read_state, verified
from openpilot.selfdrive.ui.custom import model_offroad
from openpilot.selfdrive.ui.layouts.settings.operations import offroad
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import gui_app, TextAlignment
from openpilot.system.ui.lib.multilang import tr, tr_noop
from openpilot.system.ui.widgets import DialogResult, Widget
from openpilot.system.ui.widgets.button import Button
from openpilot.system.ui.widgets.confirm_dialog import ConfirmDialog
from openpilot.system.ui.widgets.label import Label, gui_label
from openpilot.system.ui.widgets.list_view import button_item, text_item
from openpilot.system.ui.widgets.option_dialog import MultiOptionDialog
from openpilot.system.ui.widgets.scroller_tici import Scroller

STAGES = {
  0: tr_noop("Preparing"), 5: tr_noop("Checking ONNX"), 15: tr_noop("Checking cache"),
  25: tr_noop("Compiling"), 65: tr_noop("Testing compiled file"), 80: tr_noop("Testing inference"),
  90: tr_noop("Checking checksum"), 95: tr_noop("Saving selection"), 100: tr_noop("Ready"),
}
REASONS = {
  "restart": tr_noop("Interrupted by restart"), "offroad": tr_noop("Ignition, connection or update changed"),
  "timeout": tr_noop("Compilation timed out"), "storage": tr_noop("Cannot save model data"),
  "validation": tr_noop("Inference validation failed"), "source": tr_noop("Check model files and Git LFS"),
  "warmup": tr_noop("Startup failed. Stock restored"), "cache": tr_noop("Recompile required"),
  "compile": tr_noop("Compiler failed"), "cancel": tr_noop("Compilation cancelled"), "cleared": tr_noop("Unused cache cleared"),
}


class LogPreview(Widget):
  def __init__(self):
    super().__init__()
    self.lines: list[str] = []
    self.set_rect(rl.Rectangle(0, 0, 0, 218))
    self.set_visible(lambda: bool(self.lines))

  def set_parent_rect(self, parent_rect):
    super().set_parent_rect(parent_rect)
    self._rect.width = parent_rect.width

  def _render(self, rect):
    rl.draw_rectangle_rounded(rect, 0.04, 8, rl.Color(23, 23, 23, 255))
    for i, line in enumerate(self.lines[-5:]):
      gui_label(rl.Rectangle(rect.x + 24, rect.y + 12 + 38 * i, rect.width - 48, 38), line.expandtabs(2)[-160:], 30)


class LogDialog(Widget):
  def __init__(self, lines):
    super().__init__()
    rows = []
    for line in reversed(lines):
      for part in textwrap.wrap(line, width=76):
        label = Label(part, 35, text_alignment=TextAlignment.LEFT)
        label.set_rect(rl.Rectangle(0, 0, gui_app.width - 140, 62))
        rows.append(label)
    self.scroller = self._child(Scroller(rows, spacing=6))
    self.close = self._child(Button(tr("Close"), lambda: gui_app.pop_widget()))

  def _render(self, rect):
    rl.draw_rectangle_rec(rect, rl.Color(24, 24, 24, 255))
    self.scroller.render(rl.Rectangle(rect.x + 70, rect.y + 36, rect.width - 140, rect.height - 230))
    self.close.render(rl.Rectangle(rect.x + 70, rect.y + rect.height - 168, rect.width - 140, 130))


class DrivingModels:
  def __init__(self, operations):
    self.params = ui_state.params
    self.operations = operations
    self.compiler = ModelCompiler(self.params, self.allowed)
    ui_state.model_compiler = self.compiler
    self.state = read_state(self.params)
    self.last_load = ""
    self.next_refresh = 0.
    self.preview = LogPreview()
    self.checking: threading.Thread | None = None
    self.checked = None
    self.cache_ok: bool | None = None

    select = button_item(lambda: tr("Driving model"), lambda: tr("WAIT") if self.compiler.busy else tr("CHANGE"),
                         lambda: tr("Turn ignition off to compile. The selection applies on the next drive. Crumbly Cheddar is the default."),
                         self.select, enabled=self.editable)
    select.action_item.set_value(lambda: self.state.active)
    loaded = text_item(lambda: tr("Last model loaded"), lambda: self.last_load)
    loaded.set_visible(lambda: bool(self.last_load))
    pending = text_item(lambda: tr("Requested model"), lambda: self.state.name)
    pending.set_visible(lambda: self.compiler.busy and self.compiler.action != "clear" and bool(self.state.name))
    cancel = button_item(lambda: tr("Cancel compilation"), lambda: tr("Cancel"), callback=self.compiler.cancel,
                         enabled=lambda: not self.compiler.cancelled.is_set() and self.compiler.progress < 95)
    cancel.set_visible(lambda: self.compiler.busy and self.compiler.action != "clear")
    retry = button_item(lambda: tr("Retry compilation"), lambda: tr("RETRY"), callback=self.retry, enabled=self.editable)
    retry.action_item.set_value(lambda: self.state.name)
    retry.set_visible(lambda: not self.compiler.busy and self.state.status in ("failed", "cancelled") and self.state.name in MODELS
                      and self.state.name != STOCK)
    rebuild = button_item(lambda: tr("Recompile selected model"), lambda: tr("REBUILD"), callback=self.rebuild, enabled=self.editable)
    rebuild.set_visible(lambda: self.state.active != STOCK)
    restore = button_item(lambda: tr("Restore Crumbly Cheddar"), lambda: tr("RESTORE"),
                          callback=lambda: self.confirm(STOCK, "select", tr("Restore the stock model without compiling?")), enabled=self.editable)
    restore.set_visible(lambda: self.state.active != STOCK or self.state.status in ("failed", "cancelled"))
    clear = button_item(lambda: tr("Clear unused model cache"), lambda: tr("CLEAR"),
                        callback=lambda: self.confirm(self.state.active, "clear", tr("Delete unused builds? The selected model and ONNX files are kept.")),
                        enabled=self.editable)
    detail = button_item(lambda: tr("Compile log"), lambda: tr("VIEW"), callback=self.show_log)
    detail.set_visible(lambda: bool(self.preview.lines))
    status = text_item(lambda: tr("Compile status"), self.status_text)
    cache = text_item(lambda: tr("Selected model cache"), self.cache_text)
    cache.set_visible(lambda: self.state.active != STOCK and not self.compiler.busy)
    self.items = [select, loaded, pending, status, cache, cancel, retry, rebuild, restore, clear, detail, self.preview]

  def allowed(self) -> bool:
    return (HARDWARE.get_device_type() in ("tici", "tizi") and offroad() and model_offroad(ui_state.sm, time.monotonic())
            and not self.operations.busy and ui_state.git_monitor.status not in ("running", "requested", "stalled")
            and self.params.get("UpdaterState") in (None, "idle")
            and not any(self.params.get_bool(k) for k in ("UpdateAvailable", "DoShutdown", "DoReboot", "DoUninstall")))

  def editable(self):
    return not self.compiler.busy and (ui_state.signal_compiler is None or not ui_state.signal_compiler.busy) and self.allowed()

  def open(self):
    self.checked = None
    self.cache_ok = None
    self.next_refresh = 0.

  def check_cache(self, state: Selection):
    path = artifact(state.active, state.slot(state.active))
    try:
      stamps = tuple((stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size) for stat in (path.stat(), artifact(STOCK).stat()))
    except OSError:
      stamps = ()
    key = (state, stamps)
    if self.checked == key:
      return
    self.cache_ok = None
    if self.checking is not None and self.checking.is_alive():
      return

    def check():
      drop_priority()
      ok = verified(state, state.active)
      if self.checked == key:
        self.cache_ok = ok

    self.checked = key
    self.checking = threading.Thread(target=check, daemon=True, name="model-cache")
    self.checking.start()

  def refresh(self):
    now = time.monotonic()
    if now < self.next_refresh:
      return
    self.next_refresh = now + 1.
    self.state = self.compiler.poll()
    self.last_load = self.params.get("CustomModelLastLoad") or ""
    if self.compiler.busy or self.state.active == STOCK:
      self.checked = self.cache_ok = None
    elif not ui_state.started and not ui_state.ignition:
      self.check_cache(self.state)
    self.preview.lines = self.log_lines(5)

  def log_lines(self, limit):
    lines = log_tail(limit) if self.state.name in MODELS and self.state.name != STOCK else []
    if self.state.error and (not lines or not lines[-1].endswith(self.state.error)):
      lines.extend(self.state.error.splitlines())
    return lines

  def show_log(self):
    gui_app.push_widget(LogDialog(self.log_lines(80)))

  def cache_text(self):
    if self.cache_ok is None:
      return tr("Checking cache")
    return tr("Verified") if self.cache_ok else tr("Recompile required")

  def status_text(self):
    if self.compiler.busy:
      if self.compiler.action == "clear":
        return tr("Clearing cache")
      elapsed = int(time.monotonic() - self.compiler.started_at)
      progress = self.compiler.progress
      stage = tr("Cancelling") if self.compiler.cancelled.is_set() else tr(STAGES[progress])
      return f"{stage} · {progress}% · {elapsed}s"
    if self.compiler.storage_error:
      return tr(REASONS["storage"])
    if self.state.reason in REASONS:
      return tr(REASONS[self.state.reason])
    if self.state.status == "failed":
      return tr("Failed")
    if self.state.active != STOCK and self.cache_ok is not True:
      return self.cache_text()
    if self.state.status == "success":
      return tr("Stock selected") if self.state.active == STOCK else tr("Compiled")
    return tr("Idle")

  def retry(self):
    if self.state.status in ("failed", "cancelled") and self.state.name in MODELS and self.state.name != STOCK:
      self.compiler.start(self.state.name, "rebuild")
      self.open()

  def rebuild(self):
    self.confirm(self.state.active, "rebuild", tr("Recompile this model and keep the current build until it succeeds?"))

  def confirm(self, name, action, prompt):
    def confirmed(result):
      if result == DialogResult.CONFIRM and self.editable() and (action == "select" or read_state(self.params).active == name):
        self.compiler.start(name, action)
        self.open()

    if self.editable():
      gui_app.push_widget(ConfirmDialog(prompt, tr("Confirm"), callback=confirmed))

  def select(self):
    if not self.editable():
      return

    def selected(result):
      if result == DialogResult.CONFIRM and self.editable():
        self.compiler.start(dialog.selection)
        self.open()

    dialog = MultiOptionDialog(tr("Driving model"), list(MODELS), read_state(self.params).active, callback=selected)
    gui_app.push_widget(dialog)
