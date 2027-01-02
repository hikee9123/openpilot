from functools import cache
import math

import raylib_nb as rl

from openpilot.cereal.visionipc import VisionStreamType
from openpilot.selfdrive.ui.custom_settings import can_edit
from openpilot.selfdrive.ui.onroad.cameraview import CameraView
from openpilot.selfdrive.ui.onroad.custom_debug_box import CustomDebugBox
from openpilot.selfdrive.ui.onroad.custom_vehicle_info import CustomVehicleInfo
from openpilot.selfdrive.ui.ui_state import device, ui_state
from openpilot.system.ui.lib.application import FontWeight, MouseEvent, TextAlignment, gui_app
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.widgets.label import gui_label

NARROW = VisionStreamType.VISION_STREAM_NARROW_ROAD
WIDE = VisionStreamType.VISION_STREAM_WIDE_ROAD
PANEL = rl.Color(8, 14, 21, 200)


@cache
def _preview() -> "RoadPreview":
  # CameraView owns persistent VisionIPC reader slots and a UI transition callback.
  return RoadPreview()


def show_preview():
  if can_edit() and not gui_app.widget_in_stack(_preview()):
    gui_app.push_widget(_preview())


class RoadPreview(CameraView):
  def __init__(self):
    super().__init__("camerad", NARROW)
    self._trace = self._child(CustomDebugBox(preview=True))
    self._info = self._child(CustomVehicleInfo(preview=True))
    self._switch_rect: rl.Rectangle | None = None
    self._press: MouseEvent | None = None
    self._multi_touch = True
    device.add_interactive_timeout_callback(self._dismiss_preview)

  @property
  def covers_screen(self) -> bool:
    return True

  def show_event(self):
    super().show_event()
    self._press = None
    self._switch_rect = None
    self._opened = self._last_frame = rl.get_time()
    self._next_probe = self._switch_deadline = 0.0
    self._stream_type = NARROW
    self.client = self._clients[NARROW]
    self.available_streams.clear()
    # Drain any frames left over from a previous preview or drive.
    for stream in (NARROW, WIDE):
      self._clients[stream].recv(timeout_ms=0)
    ui_state.params.put_bool("IsRoadPreviewEnabled", True, block=True)

  def hide_event(self):
    ui_state.params.remove("IsRoadPreviewEnabled")
    self.frame = None
    self._press = None
    self._cancel_switch()
    super().hide_event()

  def _cancel_switch(self):
    self._switching = False
    self._target_stream_type = None
    self._target_client = None

  def _dismiss_preview(self):
    if gui_app.get_active_widget() is self:
      gui_app.pop_widget()

  def _over_switch(self, event: MouseEvent) -> bool:
    return self._switch_rect is not None and rl.check_collision_point_rec(rl.Vector2(event.pos.x, event.pos.y), self._switch_rect)

  def _handle_mouse_event(self, mouse_event: MouseEvent):
    event = mouse_event
    if event.slot != 0:
      self._press = None
    elif event.left_pressed:
      self._press = event
      self._pressed_switch = self._over_switch(event)
    elif self._press is not None:
      start = self._press
      if math.hypot(event.pos.x - start.pos.x, event.pos.y - start.pos.y) > (12 if self.rect.height < 480 else 32):
        self._press = None
      elif event.left_released:
        self._press = None
        if event.t - start.t > 0.6 or self._over_switch(event) != self._pressed_switch:
          return
        if not self._pressed_switch:
          self._dismiss_preview()
        elif not self._switching:
          self._switch_deadline = rl.get_time() + 3
          self.switch_stream(WIDE if self.stream_type == NARROW else NARROW)

  def _calc_frame_matrix(self, rect):
    # Fill the display without stretching the road image.
    transform = super()._calc_frame_matrix(rect)
    scale = min(transform[0, 0], transform[1, 1])
    transform[0, 0] /= scale
    transform[1, 1] /= scale
    if self._new_frame:
      self._last_frame = rl.get_time()
    return transform

  def _draw_switch(self, rect, font):
    rl.draw_rectangle_rounded(rect, 0.45, 10, PANEL)
    radius = rect.height * 0.25
    center = rl.Vector2(rect.x + rect.height * 0.58, rect.y + rect.height / 2)
    for angle, direction in ((0, 1), (180, -1)):
      rl.draw_ring(center, radius * 0.78, radius, angle, angle + 146, 14, rl.WHITE)
      x, y = center.x + direction * radius * 0.89, center.y
      d = radius * direction * 0.37
      arrow = [rl.Vector2(x, y - d), rl.Vector2(x - d, y + d * 0.5), rl.Vector2(x + d, y + d * 0.5)]
      rl.draw_triangle_fan(arrow, 3, rl.WHITE)
    label = tr("Switching") if self._switching else (tr("Wide angle") if self.stream_type == NARROW else tr("Standard view"))
    text = rl.Rectangle(rect.x + rect.height * 0.92, rect.y, rect.width - rect.height * 1.1, rect.height)
    gui_label(text, label, font, alignment=TextAlignment.CENTER, font_weight=FontWeight.BOLD)

  def _render(self, rect):
    if not can_edit():
      self._dismiss_preview()
      return

    now = rl.get_time()
    rl.draw_rectangle_rec(rect, rl.BLACK)
    if self._switching and now >= self._switch_deadline:
      self._cancel_switch()
    if self.stream_type not in self.available_streams and now >= self._next_probe:
      self._next_probe = now + 0.5
      self.available_streams = {VisionStreamType(s) for s in self._clients[NARROW].available_streams("camerad", block=False)}
      if NARROW not in self.available_streams and WIDE in self.available_streams:
        self._stream_type = WIDE
        self.client = self._clients[WIDE]

    if now - self._last_frame > 1.0:
      self.frame = None
    if self.stream_type in self.available_streams:
      super()._render(rect)

    compact = rect.height < 480
    cx = rect.x + rect.width / 2
    top = rect.y + (7 if compact else 26)
    height = 30 if compact else 78
    font = 14 if compact else 34
    title_width = 190 if compact else 480
    title = rl.Rectangle(cx - title_width / 2, top, title_width, height)
    rl.draw_rectangle_rounded(title, 1, 12, PANEL)
    rl.draw_circle_v(rl.Vector2(title.x + height * 0.48, top + height / 2), height * 0.14, rl.Color(22, 129, 255, 255))
    gui_label(rl.Rectangle(title.x + height * 0.65, top, title_width - height * 0.8, height), tr("Driving screen preview"),
              font, alignment=TextAlignment.CENTER, font_weight=FontWeight.BOLD)

    self._switch_rect = None
    if {NARROW, WIDE} <= self.available_streams:
      width = 120 if compact else 315
      switch = rl.Rectangle(rect.x + rect.width - width - (8 if compact else 28), top, width, height)
      self._switch_rect = switch
      self._draw_switch(switch, font)

    # Preview data stays local to the UI. No fake driving messages are published.
    speed_h = 39 if compact else 116
    y = top + height + (2 if compact else 16)
    unit = "km/h" if ui_state.is_metric else "mph"
    for text, pos, size, h in (("0", y, 36 if compact else 106, speed_h), (unit, y + speed_h, font, height * 0.65)):
      for offset, color in ((2 if compact else 4, PANEL), (0, rl.WHITE)):
        gui_label(rl.Rectangle(cx - title_width / 2, pos + offset, title_width, h), text, size,
                  alignment=TextAlignment.CENTER, font_weight=FontWeight.BOLD, color=color)
    self._trace.render(rect)
    self._info.render(rect)
    if not self.frame:
      status = tr("camera starting") if now - self._last_frame < 6 else tr("Camera unavailable")
      gui_label(rl.Rectangle(cx - title_width / 2, rect.y + rect.height / 2, title_width, height),
                status, font, alignment=TextAlignment.CENTER)
    if now - self._opened < 3:
      w = 202 if compact else 620
      hint = rl.Rectangle(cx - w / 2, rect.y + rect.height - height - (8 if compact else 42), w, height)
      rl.draw_rectangle_rounded(hint, 1, 12, PANEL)
      gui_label(hint, tr("Tap anywhere to close"), 13 if compact else 32, alignment=TextAlignment.CENTER, font_weight=FontWeight.MEDIUM)
