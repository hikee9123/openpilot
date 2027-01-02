from openpilot.selfdrive.ui import custom_settings as settings
from openpilot.selfdrive.ui.mici.widgets.button import BigButton, BigToggle, GreyBigButton
from openpilot.selfdrive.ui.mici.widgets.dialog import BigConfirmationDialog
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.widgets.scroller import NavScroller


class PreferenceToggle(BigToggle):
  def __init__(self, key: str):
    self._key = key
    title, description = settings.PREFERENCES[key]
    super().__init__(tr(title), toggle_callback=self._change, description=tr(description))
    self.set_enabled(settings.can_edit)

  def show_event(self):
    super().show_event()
    self.set_checked(ui_state.params.get_bool(self._key))

  def _change(self, enabled: bool):
    self.set_checked(settings.set_preference(self._key, enabled))


class BootSettings(NavScroller):
  def __init__(self):
    super().__init__()
    self._mode = GreyBigButton(tr("Current boot mode"), settings.boot_mode())
    reboot = BigButton(tr("Reboot Device"))
    reboot.set_enabled(settings.can_reboot)
    reboot.set_click_callback(self._confirm_reboot)
    self._scroller.add_widgets([PreferenceToggle("UsePrebuilt"), self._mode, PreferenceToggle("RebuildOnNextBoot"), reboot])

  def show_event(self):
    super().show_event()
    self._mode.set_value(settings.boot_mode())

  def _confirm_reboot(self):
    if settings.can_reboot():
      icon = gui_app.texture("icons_mici/settings/device/reboot.png", 64, 70)
      gui_app.push_widget(BigConfirmationDialog(tr("Slide to reboot"), icon, settings.reboot))


class LogSettings(NavScroller):
  def __init__(self):
    super().__init__()
    self._logs = settings.DrivingLogs()
    self._usage = GreyBigButton(tr("Stored driving logs"), "")
    delete = BigButton(tr("Delete all driving logs"), description=tr("Permanently delete all driving logs and videos on this device?"))
    delete.set_enabled(self._logs.can_delete)
    delete.set_click_callback(self._confirm_delete)
    self._scroller.add_widgets([PreferenceToggle("RecordDrivingLogs"), self._usage, delete])

  def show_event(self):
    super().show_event()
    self._logs.refresh()

  def _confirm_delete(self):
    if self._logs.can_delete():
      icon = gui_app.texture("icons_mici/settings/network/new/trash.png", 64, 64)
      gui_app.push_widget(BigConfirmationDialog(tr("Slide to delete driving logs"), icon, self._logs.delete, red=True))

  def _update_state(self):
    super()._update_state()
    self._logs.update()
    if self._usage.get_value() != self._logs.usage:
      self._usage.set_value(self._logs.usage)


class CustomSettingsMici(NavScroller):
  def __init__(self):
    super().__init__()
    logs = LogSettings()
    system = BootSettings()
    logs_button = BigButton(tr("Log management"))
    logs_button.set_click_callback(lambda: gui_app.push_widget(logs))
    system_button = BigButton(tr("System"))
    system_button.set_click_callback(lambda: gui_app.push_widget(system))
    self._scroller.add_widgets([logs_button, system_button])
