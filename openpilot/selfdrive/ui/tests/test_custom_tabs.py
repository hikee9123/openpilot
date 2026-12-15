from unittest.mock import Mock

import pytest
import raylib_nb as rl

from openpilot.selfdrive.ui.layouts.settings import custom_tabs
from openpilot.selfdrive.ui.layouts.settings.custom_tabs import CustomTabs
from openpilot.system.ui.lib.application import MouseEvent, MousePos


def make_tabs(initial=0):
  names = ("UI", "Community", "Vehicle AI", "Signals", "Departure", "Model", "Git")
  tabs = CustomTabs({name: [] for name in names}, initial, Mock())
  tabs.set_rect(rl.Rectangle(550, 25, 1560, 1030))
  return tabs


def tap(tabs, pos):
  tabs._handle_mouse_press(pos)
  tabs._handle_mouse_release(pos)


def test_tab_geometry_and_independent_offsets():
  tabs = make_tabs()
  tabs.show_event()
  assert tabs.current == "UI"
  tabs.scrollers["UI"].scroll_panel.set_offset(-305)
  tap(tabs, MousePos(2010, 60))
  assert tabs.current == "Git"
  tabs.on_change.assert_called_once_with(6)
  assert tabs.scrollers["Git"].scroll_panel.offset == 0
  tabs.scrollers["Git"].scroll_panel.set_offset(-55)
  tap(tabs, MousePos(620, 60))
  tabs.hide_event()
  tabs.show_event()
  assert tabs.scrollers["UI"].scroll_panel.offset == -305
  tap(tabs, MousePos(2010, 60))
  assert tabs.scrollers["Git"].scroll_panel.offset == -55
  assert make_tabs(6).current == "Git"


@pytest.mark.parametrize("initial", [-1, 7, True, None, "Git"])
def test_invalid_saved_tab(initial):
  assert make_tabs(initial).current == "UI"


def test_scroll_and_drag_do_not_change_tabs():
  tabs = make_tabs()
  target = MousePos(2010, 60)
  tabs._handle_mouse_press(MousePos(2010, 255))
  tabs._handle_mouse_release(target)
  tabs._handle_mouse_press(target)
  tabs._handle_mouse_event(MouseEvent(MousePos(2010, 100), 0, False, False, True, 0.1))
  tabs._handle_mouse_release(target)
  tabs._handle_mouse_press(MousePos(620, 60))
  tabs._handle_mouse_release(target)
  tap(tabs, MousePos(768, 60))  # gap between the first two buttons
  tabs.on_change.assert_not_called()


def test_tab_tap_cannot_reach_clipped_actions(monkeypatch):
  tabs = make_tabs()
  page = tabs.scrollers["UI"]
  monkeypatch.setattr(tabs, "_buttons", {})
  monkeypatch.setattr(page, "render", Mock())
  app = Mock()
  monkeypatch.setattr(custom_tabs, "gui_app", app)
  for y, allowed in ((60, False), (180, True)):
    app.mouse_events = [MouseEvent(MousePos(2010, y), 0, True, False, True, 0.1)]
    tabs._render(tabs.rect)
    assert tabs._page_touch_valid() is allowed
