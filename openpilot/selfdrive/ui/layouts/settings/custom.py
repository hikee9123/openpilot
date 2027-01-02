import raylib_nb as rl
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from openpilot.common.hardware.hw import Paths
from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.ui.custom_settings import DEFAULTS, RANGES, custom_setting_editable, update_custom_setting
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.loggerd.driving_logs import delete_driving_logs, log_usage
from openpilot.system.ui.lib.application import FontWeight, TextAlignment, gui_app
from openpilot.system.ui.lib.multilang import multilang, tr, tr_noop
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.widgets import DialogResult, Widget
from openpilot.system.ui.widgets.button import Button, ButtonStyle
from openpilot.system.ui.widgets.confirm_dialog import ConfirmDialog
from openpilot.system.ui.widgets.label import gui_label
from openpilot.system.ui.widgets.list_view import BUTTON_HEIGHT, ITEM_TEXT_VALUE_COLOR, ItemAction, ListItem, ToggleAction, button_item, text_item
from openpilot.system.ui.widgets.scroller_tici import Scroller


class CustomValue(ItemAction):
  def __init__(self, key, step, formatter):
    super().__init__(enabled=lambda: custom_setting_editable(key, ui_state.started, ui_state.ignition, ui_state.custom_settings))
    self.key, self.step, self.formatter = key, step, formatter
    self._button_size = 45
    self._minus = self._child(Button("-", lambda: self._change(-1), font_size=self._button_size, button_style=ButtonStyle.PILL))
    self._plus = self._child(Button("+", lambda: self._change(1), font_size=self._button_size, button_style=ButtonStyle.PILL))

  def get_width_hint(self) -> float:
    # Reserve 320 px between the buttons for "사용 안 함" at size 48, including the larger UI scale.
    return 540 if multilang.language == "ko" else 450

  def set_touch_valid_callback(self, callback):
    super().set_touch_valid_callback(callback)
    self._minus.set_touch_valid_callback(callback)
    self._plus.set_touch_valid_callback(callback)

  def _change(self, direction):
    if not self.enabled:
      return
    current = ui_state.custom_settings.get(self.key, DEFAULTS[self.key])
    low, high = RANGES[self.key]
    new_value = max(low, min(high, current + direction * self.step))
    ui_state.custom_settings = update_custom_setting(ui_state.params, self.key, new_value)

  def _render(self, rect):
    korean = multilang.language == "ko"
    button_size = 52 if korean else 45
    if self._button_size != button_size:
      self._button_size = button_size
      self._minus.set_font_size(button_size)
      self._plus.set_font_size(button_size)
    width = min(110, rect.width / 3)
    y = rect.y + (rect.height - BUTTON_HEIGHT) / 2
    self._minus.set_enabled(self.enabled)
    self._plus.set_enabled(self.enabled)
    self._minus.render(rl.Rectangle(rect.x, y, width, BUTTON_HEIGHT))
    self._plus.render(rl.Rectangle(rect.x + rect.width - width, y, width, BUTTON_HEIGHT))
    value = ui_state.custom_settings.get(self.key, DEFAULTS[self.key])
    label = self.formatter(value)
    value_rect = rl.Rectangle(rect.x + width, y, rect.width - 2 * width, BUTTON_HEIGHT)
    size = 48 if korean else 38
    if korean:
      font = gui_app.font(FontWeight.MEDIUM)
      while size > 28 and measure_text_cached(font, label, size).x > value_rect.width:
        size -= 2
    color = ITEM_TEXT_VALUE_COLOR if korean else rl.WHITE
    gui_label(value_rect, label, size, color=color if self.enabled else rl.GRAY,
              font_weight=FontWeight.MEDIUM, alignment=TextAlignment.CENTER)


def _toggle(value):
  return "ON" if value else "OFF"


class CustomSettingItem(ListItem):
  def show_event(self):
    super().show_event()
    self._set_description_visible(True)

  def _handle_mouse_release(self, _mouse_pos):
    # 설명은 항상 보이게 두고 우측 버튼만 설정값을 변경한다.
    pass


def _row(title, key, step, formatter, description):
  return CustomSettingItem(title=lambda: tr(title), description=lambda: tr(description), action_item=CustomValue(key, step, formatter))


def _offroad():
  return not ui_state.started and not ui_state.ignition and ui_state.params.get_bool("IsOffroad")


class BootSettings(Scroller):
  def __init__(self):
    self._active = False
    self._fast = ToggleAction(enabled=_offroad, callback=self._set_fast)
    self._rebuild = ToggleAction(enabled=_offroad, callback=self._set_rebuild)
    super().__init__([
      CustomSettingItem(title=lambda: tr("Fast boot (Prebuilt)"), action_item=self._fast,
                        description=lambda: tr("Reuse a successful build. Updates, missing files or a failed boot trigger a rebuild.")),
      text_item(lambda: tr("Current boot mode"), lambda: tr("Prebuilt") if self._active else tr("Normal build")),
      CustomSettingItem(title=lambda: tr("Rebuild on next boot"), action_item=self._rebuild,
                        description=lambda: tr("Run the normal build once, keeping your fast boot preference.")),
      button_item(lambda: tr("Reboot Device"), lambda: tr("Reboot"), enabled=self._can_reboot, callback=self._confirm_reboot),
    ], line_separator=True, spacing=0)

  def show_event(self):
    super().show_event()
    self._active = ui_state.params.get_bool("PrebuiltActive")
    self._fast.set_state(ui_state.params.get_bool("UsePrebuilt"))
    self._rebuild.set_state(ui_state.params.get_bool("RebuildOnNextBoot"))

  def _set_fast(self, enabled):
    if _offroad():
      ui_state.params.put_bool("UsePrebuilt", enabled, block=True)
    self._fast.set_state(ui_state.params.get_bool("UsePrebuilt"))

  def _set_rebuild(self, enabled):
    if _offroad():
      ui_state.params.put_bool("RebuildOnNextBoot", enabled, block=True)
    self._rebuild.set_state(ui_state.params.get_bool("RebuildOnNextBoot"))

  @staticmethod
  def _can_reboot():
    return _offroad() and not ui_state.engaged and ui_state.params.get("UpdaterState") == "idle"

  def _confirm_reboot(self):
    def reboot(result):
      if result == DialogResult.CONFIRM and self._can_reboot():
        ui_state.params.put_bool("DoReboot", True, block=True)

    if self._can_reboot():
      gui_app.push_widget(ConfirmDialog(tr("Are you sure you want to reboot?"), tr("Reboot"), callback=reboot))


class DrivingLogs(Scroller):
  def __init__(self):
    self._worker = ThreadPoolExecutor(max_workers=1)
    self._job = None
    self._refresh = True
    self._deleting = False
    self._count = 0
    self._usage = ""
    self._record = ToggleAction(enabled=_offroad, callback=self._set_recording)
    super().__init__([
      CustomSettingItem(title=lambda: tr("Record driving logs"), action_item=self._record,
                        description=lambda: tr("Save driving data and video on this device. Diagnostic logs are kept separately.")),
      text_item(lambda: tr("Stored driving logs"), lambda: self._usage),
      button_item(lambda: tr("Delete all driving logs"), lambda: tr("Delete"), callback=self._confirm_delete,
                  enabled=self._can_delete),
    ], line_separator=True, spacing=0)

  def show_event(self):
    super().show_event()
    self._record.set_state(ui_state.params.get_bool("RecordDrivingLogs"))
    self._refresh = True

  def _set_recording(self, enabled):
    if _offroad():
      ui_state.params.put_bool("RecordDrivingLogs", enabled, block=True)
    self._record.set_state(ui_state.params.get_bool("RecordDrivingLogs"))

  def _can_delete(self):
    return self._job is None and self._count > 0 and _offroad()

  def _confirm_delete(self):
    if self._can_delete():
      gui_app.push_widget(ConfirmDialog(tr("Permanently delete all driving logs and videos on this device?"),
                                        tr("Delete"), callback=self._on_delete))

  def _on_delete(self, result):
    # 확인 창을 띄운 사이 시동이 켜졌는지 다시 확인한다.
    if result == DialogResult.CONFIRM and self._can_delete():
      self._start_job(delete=True)

  def _start_job(self, delete=False):
    root = Path(Paths.log_root())
    self._refresh = False
    self._deleting = delete
    self._usage = tr("Deleting...") if delete else tr("Calculating...")

    def run():
      if delete:
        delete_driving_logs(root, _offroad)
      return log_usage(root)

    self._job = self._worker.submit(run)

  def _update_state(self):
    # 대용량 로그의 조회와 삭제는 별도 스레드에서 처리한다.
    if self._job is None and self._refresh:
      self._start_job()
    if self._job is not None and self._job.done():
      try:
        self._count, size = self._job.result()
        if size >= 1e9:
          self._usage = f"{size / 1e9:.2f} GB"
        elif size >= 1e6:
          self._usage = f"{size / 1e6:.1f} MB"
        else:
          self._usage = f"{size / 1e3:.1f} KB" if size >= 1e3 else f"{size} B"
        if self._deleting:
          status = tr("Some logs remain") if self._count else tr("Deleted")
          self._usage = f"{status} · {self._usage}"
      except OSError:
        cloudlog.exception("driving log operation failed")
        self._count = 0
        self._usage = tr("Log operation failed")
      finally:
        self._job = None


class CustomSettingsLayout(Widget):
  def __init__(self):
    super().__init__()
    self._tab = 0
    tabs = ("Custom Cruise", "Custom Display", "Custom Vehicle", tr_noop("Log management"), tr_noop("System"))
    self._tabs = [self._child(Button(lambda title=title: tr(title), lambda i=i: self._select_tab(i), font_size=40,
                                    button_style=ButtonStyle.PILL))
                  for i, title in enumerate(tabs)]
    groups = [
      [
        _row("Custom cruise control mode", "ParamCruiseMode", 1, lambda v: "OFF" if v == 0 else f"{tr('Custom mode')} {v}",
             "Zero disables custom speed control; other values currently enable it."),
        _row("Custom following distance", "ParamCruiseGap", 1, lambda v: tr("Custom not used") if v == 0 else str(v),
             "Use the speed plan at the selected stock following distance."),
        _row("Custom curve speed", "ParamCurveSpeedLimit", 5, lambda v: f"{v} km/h", "Adjust speed for curvature above this speed."),
        _row("Custom automatic cruise engagement", "ParamAutoEngage", 5, lambda v: "OFF" if v <= 30 else f"{v} km/h",
             "Request engagement above this speed when the accelerator and other conditions are met."),
        _row("Accelerator SET at 5 km/h", "ParamGasSet5", 1, _toggle,
             "Request SET when accelerating past a 5 km/h boundary; requires community cruise mode."),
        _row("Custom lane change delay", "ParamAutoLaneChange", 50, lambda v: tr("Custom manual") if v == 0 else f"{v / 100:.1f} s",
             "Set the delay after using the turn signal."),
      ],
      [
        _row("Custom brightness adjustment", "ParamBrightness", 1, lambda v: tr("Custom automatic") if v == 0 else f"{v:+d}",
             "Adjust automatic screen brightness."),
        _row("Custom screen timeout", "ParamAutoScreenOff", 1, lambda v: tr("Custom default") if v == 0 else f"{v * 10} s",
             "Screen timeout while ignition is off."),
        _row("Custom vehicle tracking", "ShowCarTracking", 1, _toggle, "Show lead vehicles with stock longitudinal control."),
        _row("Custom debug messages", "ShowDebugMessage", 1, _toggle, "Show custom diagnostic messages."),
        _row("Custom system information", "ShowSystemInfo", 1, _toggle, "Show CPU and memory usage."),
      ],
      [
        _row("Custom tire pressure", "tpms", 1, _toggle, "Show tire pressures on the driving screen."),
        _row("Custom lead distance", "ShowLeadDistance", 1, _toggle, "Show lead vehicle distance on the driving screen."),
        _row("Custom gap display", "ShowCruiseGap", 1, _toggle, "Show the stock cruise following distance."),
        _row("Custom vehicle diagnostics", "ShowVehicleDiagnostics", 1, _toggle, "Show the vehicle brake input value."),
      ],
    ]
    self._scrollers = [self._child(Scroller(items, line_separator=True, spacing=0)) for items in groups]
    self._scrollers.append(self._child(DrivingLogs()))
    self._scrollers.append(self._child(BootSettings()))

  def _select_tab(self, index):
    if index != self._tab:
      self._scrollers[self._tab].hide_event()
      self._tab = index
      self._scrollers[index].show_event()

  def _render(self, rect):
    tab_width = rect.width / len(self._tabs)
    for i, button in enumerate(self._tabs):
      button.set_button_style(ButtonStyle.PRIMARY if i == self._tab else ButtonStyle.PILL)
      button.render(rl.Rectangle(rect.x + i * tab_width, rect.y, tab_width - 12, 100))
    self._scrollers[self._tab].render(rl.Rectangle(rect.x, rect.y + 115, rect.width, max(0, rect.height - 115)))
