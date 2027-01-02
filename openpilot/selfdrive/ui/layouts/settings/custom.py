import raylib_nb as rl

from openpilot.selfdrive.ui import custom_settings as settings
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import FontWeight, TextAlignment, gui_app
from openpilot.system.ui.lib.multilang import tr, tr_noop
from openpilot.system.ui.widgets import DialogResult, Widget
from openpilot.system.ui.widgets.button import Button, ButtonStyle
from openpilot.system.ui.widgets.confirm_dialog import ConfirmDialog
from openpilot.system.ui.widgets.label import gui_label
from openpilot.system.ui.widgets.list_view import BUTTON_HEIGHT, ItemAction, ListItem, ToggleAction, button_item, text_item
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

  def set_parent_rect(self, parent_rect):
    super().set_parent_rect(parent_rect)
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


class ValueControl(ItemAction):
  def __init__(self, option: settings.Option):
    super().__init__(width=510, enabled=option.editable)
    self.option = option
    self.minus = self._child(Button("-", lambda: self._step(-1), font_size=50, button_style=ButtonStyle.PILL))
    self.plus = self._child(Button("+", lambda: self._step(1), font_size=50, button_style=ButtonStyle.PILL))

  def _step(self, direction):
    if self.enabled:
      self.option.save(self.option.value + direction * self.option.step)

  def set_touch_valid_callback(self, touch_callback):
    super().set_touch_valid_callback(touch_callback)
    self.minus.set_touch_valid_callback(touch_callback)
    self.plus.set_touch_valid_callback(touch_callback)

  def _render(self, rect):
    low, high = settings.RANGES[self.option.key]
    width = min(100, rect.width / 4)
    y = rect.y + (rect.height - BUTTON_HEIGHT) / 2
    self.minus.set_enabled(self.enabled and self.option.value > low)
    self.plus.set_enabled(self.enabled and self.option.value < high)
    self.minus.render(rl.Rectangle(rect.x, y, width, BUTTON_HEIGHT))
    self.plus.render(rl.Rectangle(rect.x + rect.width - width, y, width, BUTTON_HEIGHT))
    gui_label(rl.Rectangle(rect.x + width, y, rect.width - 2 * width, BUTTON_HEIGHT), self.option.label(), 36,
              color=rl.WHITE if self.enabled else rl.GRAY, font_weight=FontWeight.MEDIUM, alignment=TextAlignment.CENTER)


class OptionItem(ListItem):
  def __init__(self, option: settings.Option):
    self.option = option
    action = ToggleAction(enabled=option.editable, callback=self._change) if option.toggle else ValueControl(option)
    super().__init__(title=lambda: tr(option.title), description=lambda: tr(option.description), action_item=action)

  def _change(self, enabled: bool):
    self.option.save(int(enabled))
    self.action_item.set_state(bool(self.option.value))

  def show_event(self):
    super().show_event()
    if self.option.toggle:
      self.action_item.set_state(bool(self.option.value))

  def set_parent_rect(self, parent_rect):
    super().set_parent_rect(parent_rect)
    self._set_description_visible(True)

  def _handle_mouse_release(self, mouse_pos):
    pass


class CustomSettingsLayout(Widget):
  def __init__(self):
    super().__init__()
    self._tab = 0
    titles = [title for title, _ in settings.OPTION_GROUPS] + [tr_noop("Log management"), tr_noop("System")]
    self._tabs = [self._child(Button(lambda title=title: tr(title), lambda i=i: self._select_tab(i),
                                    font_size=40, button_style=ButtonStyle.PILL)) for i, title in enumerate(titles)]
    self._panels: list[Scroller] = []
    for title, options in settings.OPTION_GROUPS:
      items: list[ListItem] = []
      if title == settings.DISPLAY_GROUP:
        preview = button_item(lambda: tr("Driving screen preview"), lambda: tr("▶ Launch"),
                              callback=settings.open_road_preview, enabled=settings.can_edit)
        preview._icon_texture = gui_app.texture("icons_mici/settings/device/cameras.png", 64, 64)
        preview.action_item._button.set_button_style(ButtonStyle.PRIMARY)
        items.append(preview)
      items.extend(OptionItem(o) for o in options)
      self._panels.append(Scroller(items, line_separator=True, spacing=0))
    self._panels.extend([LogSettings(), BootSettings()])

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
    width = (rect.width + 12) / len(self._tabs) - 12
    for i, button in enumerate(self._tabs):
      button.set_button_style(ButtonStyle.PRIMARY if i == self._tab else ButtonStyle.PILL)
      button.render(rl.Rectangle(rect.x + i * (width + 12), rect.y, width, 100))
    self._panels[self._tab].render(rl.Rectangle(rect.x, rect.y + 115, rect.width, rect.height - 115))
