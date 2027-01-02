import raylib_nb as rl

from openpilot.selfdrive.ui import custom_settings as settings
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.lib.multilang import tr, tr_noop
from openpilot.system.ui.widgets import DialogResult, Widget
from openpilot.system.ui.widgets.button import Button, ButtonStyle
from openpilot.system.ui.widgets.confirm_dialog import ConfirmDialog
from openpilot.system.ui.widgets.list_view import ListItem, ToggleAction, button_item, text_item
from openpilot.system.ui.widgets.scroller_tici import Scroller


class PreferenceItem(ListItem[ToggleAction]):
  def __init__(self, key: str):
    self._key = key
    title, description = settings.PREFERENCES[key]
    super().__init__(title=lambda: tr(title), description=lambda: tr(description),
                     action_item=ToggleAction(enabled=settings.can_edit, callback=self._change))

  def _change(self, enabled: bool):
    self.action_item.set_state(settings.set_preference(self._key, enabled))

  def show_event(self):
    super().show_event()
    self.action_item.set_state(ui_state.params.get_bool(self._key))

  def set_parent_rect(self, rect):
    super().set_parent_rect(rect)
    self._set_description_visible(True)

  def _handle_mouse_release(self, mouse_pos):
    # Keep the explanation open. Only the toggle changes the preference.
    pass


class BootSettings(Scroller):
  def __init__(self):
    self._mode = ""
    super().__init__([
      PreferenceItem("UsePrebuilt"),
      text_item(lambda: tr("Current boot mode"), lambda: self._mode),
      PreferenceItem("RebuildOnNextBoot"),
      button_item(lambda: tr("Reboot Device"), lambda: tr("Reboot"), enabled=settings.can_reboot, callback=self._confirm_reboot),
    ], line_separator=True, spacing=0)

  def show_event(self):
    super().show_event()
    self._mode = settings.boot_mode()

  def _confirm_reboot(self):
    def on_result(result):
      if result == DialogResult.CONFIRM:
        settings.reboot()

    if settings.can_reboot():
      gui_app.push_widget(ConfirmDialog(tr("Are you sure you want to reboot?"), tr("Reboot"), callback=on_result))


class LogSettings(Scroller):
  def __init__(self):
    self._logs = settings.DrivingLogs()
    super().__init__([
      PreferenceItem("RecordDrivingLogs"),
      text_item(lambda: tr("Stored driving logs"), lambda: self._logs.usage),
      button_item(lambda: tr("Delete all driving logs"), lambda: tr("Delete"), enabled=self._logs.can_delete, callback=self._confirm_delete),
    ], line_separator=True, spacing=0)

  def show_event(self):
    super().show_event()
    self._logs.refresh()

  def _confirm_delete(self):
    def on_result(result):
      if result == DialogResult.CONFIRM:
        self._logs.delete()

    if self._logs.can_delete():
      gui_app.push_widget(ConfirmDialog(tr("Permanently delete all driving logs and videos on this device?"),
                                        tr("Delete"), callback=on_result))

  def _update_state(self):
    self._logs.update()


class CustomSettingsLayout(Widget):
  def __init__(self):
    super().__init__()
    self._tab = 0
    titles = (tr_noop("Log management"), tr_noop("System"))
    self._tabs = [self._child(Button(lambda title=title: tr(title), lambda i=i: self._select_tab(i),
                                    font_size=40, button_style=ButtonStyle.PILL)) for i, title in enumerate(titles)]
    self._panels = (LogSettings(), BootSettings())

  def show_event(self):
    super().show_event()
    self._panels[self._tab].show_event()

  def hide_event(self):
    self._panels[self._tab].hide_event()
    super().hide_event()

  def _select_tab(self, index):
    if index != self._tab:
      self._panels[self._tab].hide_event()
      self._tab = index
      self._panels[index].show_event()

  def _render(self, rect):
    width = (rect.width - 12) / 2
    for i, button in enumerate(self._tabs):
      button.set_button_style(ButtonStyle.PRIMARY if i == self._tab else ButtonStyle.PILL)
      button.render(rl.Rectangle(rect.x + i * (width + 12), rect.y, width, 100))
    self._panels[self._tab].render(rl.Rectangle(rect.x, rect.y + 115, rect.width, rect.height - 115))
