from collections.abc import Callable

import raylib_nb as rl

from openpilot.system.ui.lib.application import FontWeight, MouseEvent, MousePos, TextAlignment, gui_app
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.lib.scroll_panel import DRAG_THRESHOLD
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.label import gui_label
from openpilot.system.ui.widgets.scroller_tici import Scroller

TAB_HEIGHT = 110
TAB_GAP = 10


class Section(Widget):
  def __init__(self, title: str):
    super().__init__()
    self.title = title
    self._rect.height = 72

  def set_parent_rect(self, parent_rect):
    super().set_parent_rect(parent_rect)
    self._rect.width = parent_rect.width

  def _render(self, rect):
    gui_label(rl.Rectangle(rect.x + 40, rect.y, rect.width - 80, rect.height), tr(self.title),
              36, rl.Color(175, 195, 215, 255), FontWeight.MEDIUM)


class CustomTabs(Widget):
  def __init__(self, sections: dict[str, list[Widget]], initial: int, on_change: Callable[[int], None]):
    super().__init__()
    self.names = tuple(sections)
    self.current = self.names[initial] if type(initial) is int and 0 <= initial < len(self.names) else self.names[0]
    self.on_change = on_change
    self.scrollers = {name: Scroller(items, line_separator=True, spacing=0) for name, items in sections.items()}
    self._outside_page = False
    for items in sections.values():
      for item in items:
        item.set_touch_valid_callback(self._page_touch_valid)
    self.badges: dict[str, str] = {}
    self._buttons: dict[str, rl.Rectangle] = {}
    self._pressed: str | None = None
    self._start: MousePos | None = None

  def _page_touch_valid(self):
    return not self._outside_page and self.scrollers[self.current].scroll_panel.is_touch_valid()

  def _show_page(self):
    # Scroller resets to the top on show. Restore this page without restoring inertia.
    page = self.scrollers[self.current]
    offset = page.scroll_panel.offset
    page.show_event()
    page.scroll_panel.set_offset(offset)

  def show_event(self):
    super().show_event()
    self._show_page()

  def hide_event(self):
    self._pressed = self._start = None
    self.scrollers[self.current].hide_event()
    super().hide_event()

  def _update_layout_rects(self):
    r = self.rect
    width = (r.width - TAB_GAP * (len(self.names) - 1)) / len(self.names)
    self._buttons = {name: rl.Rectangle(r.x + i * (width + TAB_GAP), r.y, width, TAB_HEIGHT)
                     for i, name in enumerate(self.names)}

  def _render(self, rect):
    font = gui_app.font(FontWeight.MEDIUM)
    for name, button in self._buttons.items():
      selected = name == self.current
      color = rl.WHITE if selected else rl.DARKGRAY if name == self._pressed else rl.BLACK
      rl.draw_rectangle_rounded(button, 0.35, 12, color)
      rl.draw_rectangle_rounded_lines_ex(button, 0.35, 12, 2, rl.LIGHTGRAY)
      label = tr(name)
      size = 38
      while size > 28 and measure_text_cached(font, label, size).x > button.width - 18:
        size -= 2
      badge = self.badges.get(name)
      title = rl.Rectangle(button.x, button.y, button.width, button.height - 28) if badge else button
      gui_label(title, label, size, rl.BLACK if selected else rl.WHITE, FontWeight.MEDIUM, TextAlignment.CENTER)
      if badge:
        marker = rl.Rectangle(button.x, button.y + button.height - 36, button.width, 32)
        gui_label(marker, badge, 26, rl.RED if badge == "!" else rl.SKYBLUE if not selected else rl.DARKBLUE,
                  FontWeight.MEDIUM, TextAlignment.CENTER)

    top = TAB_HEIGHT + TAB_GAP
    page = rl.Rectangle(rect.x, rect.y + top, rect.width, rect.height - top)
    # Scissoring clips the drawing, but nested action buttons have their own hit boxes.
    self._outside_page = any(e.slot == 0 and not rl.check_collision_point_rec(rl.Vector2(e.pos.x, e.pos.y), page)
                             for e in gui_app.mouse_events)
    self.scrollers[self.current].render(page)

  def _tab_at(self, pos: MousePos):
    return next((name for name, r in self._buttons.items() if r.x <= pos.x < r.x + r.width and r.y <= pos.y < r.y + r.height), None)

  def _handle_mouse_press(self, mouse_pos: MousePos):
    self._start = mouse_pos
    self._pressed = self._tab_at(mouse_pos)

  def _handle_mouse_event(self, mouse_event: MouseEvent):
    if self._start is not None:
      pos = mouse_event.pos
      if max(abs(pos.x - self._start.x), abs(pos.y - self._start.y)) > DRAG_THRESHOLD:
        self._pressed = None

  def _handle_mouse_release(self, mouse_pos: MousePos):
    target = self._pressed
    self._pressed = self._start = None
    if target is not None and target != self.current and target == self._tab_at(mouse_pos):
      self.scrollers[self.current].hide_event()
      self.current = target
      self._show_page()
      self.on_change(self.names.index(target))
