import time

import numpy as np
import raylib_nb as rl
from openpilot.cereal import log
from openpilot.cereal.visionipc import VisionStreamType
from openpilot.selfdrive.ui import UI_BORDER_SIZE
from openpilot.selfdrive.ui.departure_alert import camera_monotonic
from openpilot.selfdrive.ui.ui_state import ui_state, UIStatus
from openpilot.selfdrive.ui.onroad.alert_renderer import AlertRenderer
from openpilot.selfdrive.ui.onroad.custom_hud import draw_camera_fallback, draw_custom_hud, draw_no_camera, draw_signal_box, tracked_vehicles
from openpilot.selfdrive.ui.onroad.road_feed import RoadFeed, prefer_wide, projection_ready, select_wide
from openpilot.selfdrive.ui.onroad.driver_state import DriverStateRenderer
from openpilot.selfdrive.ui.onroad.hud_renderer import HudRenderer
from openpilot.selfdrive.ui.onroad.model_renderer import ModelRenderer
from openpilot.selfdrive.ui.onroad.rear_lamps import RoadImage
from openpilot.selfdrive.ui.onroad.vehicle_cues import VehicleCues
from openpilot.selfdrive.ui.onroad.cameraview import CameraView
from openpilot.system.ui.lib.application import gui_app
from openpilot.common.transformations.camera import DEVICE_CAMERAS, DeviceCameraConfig, view_frame_from_device_frame
from openpilot.common.transformations.orientation import rot_from_euler

OpState = log.SelfdriveState.OpenpilotState
NARROW_ROAD_CAM = VisionStreamType.VISION_STREAM_NARROW_ROAD
WIDE_CAM = VisionStreamType.VISION_STREAM_WIDE_ROAD
DEFAULT_DEVICE_CAMERA = DEVICE_CAMERAS["tici", "ar0231"]

BORDER_COLORS = {
  UIStatus.DISENGAGED: rl.Color(0x12, 0x28, 0x39, 0xFF),  # Blue for disengaged state
  UIStatus.OVERRIDE: rl.Color(0x89, 0x92, 0x8D, 0xFF),  # Gray for override state
  UIStatus.ENGAGED: rl.Color(0x16, 0x7F, 0x40, 0xFF),  # Green for engaged state
}

INF_POINT = np.array([1000.0, 0.0, 0.0])


class AugmentedRoadView(CameraView):
  def __init__(self, stream_type: VisionStreamType = VisionStreamType.VISION_STREAM_NARROW_ROAD):
    super().__init__("camerad", stream_type)
    self._set_placeholder_color(BORDER_COLORS[UIStatus.DISENGAGED])

    self.device_camera: DeviceCameraConfig | None = None
    self.view_from_calib = view_frame_from_device_frame.copy()
    self.view_from_wide_calib = view_frame_from_device_frame.copy()

    self._feeds = {stream: RoadFeed() for stream in (NARROW_ROAD_CAM, WIDE_CAM)}
    self._dual_requested = False
    self._prefer_wide = False
    self._fallback = False
    self._last_discovery = -1.
    self._calibration_frame = -1
    self._matrix_cache_key: tuple | None = None
    self._cached_matrix: np.ndarray | None = None
    self._signal_transform: np.ndarray | None = None
    self._content_rect = rl.Rectangle()

    self.model_renderer = ModelRenderer()
    self.vehicle_cues = VehicleCues()
    self._hud_renderer = HudRenderer()
    self.alert_renderer = AlertRenderer()
    self.driver_state_renderer = DriverStateRenderer()

  def _render(self, rect):
    # Only render when system is started to avoid invalid data access
    if not ui_state.started:
      return

    full = rl.Rectangle(rect.x + UI_BORDER_SIZE, rect.y + UI_BORDER_SIZE,
                        rect.width - 2 * UI_BORDER_SIZE, rect.height - 2 * UI_BORDER_SIZE)
    self._content_rect = full
    dual = bool(ui_state.custom["DUAL_CAMERA_VIEW"])
    if dual != self._dual_requested:
      self._reset_feeds()
      self._dual_requested = dual

    self._prepare_view(full, dual)
    calibrated = self._update_calibration()

    road = self._content_rect
    rl.begin_scissor_mode(int(road.x), int(road.y), int(road.width), int(road.height))
    if self.frame is not None:
      self._draw_frame(road)
    else:
      self._draw_placeholder(road)
      draw_no_camera(road)

    targets = tracked_vehicles()
    project = calibrated and self.device_camera is not None and self.frame is not None
    self.model_renderer.targets = targets if project else {}
    if project:
      self.model_renderer.render(road)
      if self.stream_type == NARROW_ROAD_CAM and self._signal_transform is not None:
        draw_signal_box(self._signal_transform, self.frame.width, self.frame.height)
    rl.end_scissor_mode()

    # Keep the speedometer, alerts and driver monitoring at their original full-screen size.
    rl.begin_scissor_mode(int(full.x), int(full.y), int(full.width), int(full.height))
    self._hud_renderer.render(full)
    cues = self._vehicle_cues(targets, project)
    draw_custom_hud(full, targets, cues)
    if self._fallback:
      draw_camera_fallback(full, self.stream_type == WIDE_CAM)
    self.alert_renderer.render(full)
    self.driver_state_renderer.render(full)
    rl.end_scissor_mode()
    self._draw_border(rect)

  def _vehicle_cues(self, targets, project):
    if not targets or not project or not (ui_state.custom["VehicleMotion"] or ui_state.custom["RearLamps"]):
      return self.vehicle_cues.clear()
    now = time.monotonic()
    sm = ui_state.sm
    image = None
    frame = self._feeds[NARROW_ROAD_CAM].frame
    device = DEVICE_CAMERAS.get((str(sm["deviceState"].deviceType), str(sm["narrowRoadCameraState"].sensor)))
    calib = sm["extrinsicsCalibration"]
    if (ui_state.custom["RearLamps"] and frame is not None and device is not None and device.narrow_road.size == (frame.width, frame.height)
        and calib.height and 0 <= now - sm.recv_time["extrinsicsCalibration"] < .8):
      client = self._clients[NARROW_ROAD_CAM]
      image = RoadImage(frame, client.frame_id, camera_monotonic(client.timestamp_eof) * 1e-9,
                        device.narrow_road.intrinsics @ self.view_from_calib, calib.height[0])
    return self.vehicle_cues.update(sm, targets, ui_state.custom, now, ui_state.started_time, image)

  def _reset_feeds(self):
    self.vehicle_cues.clear()
    for stream, feed in self._feeds.items():
      feed.discard(self._clients[stream])
    self.frame = None
    self._matrix_cache_key = None
    self._last_discovery = -1.

  def _offroad_transition(self):
    self._reset_feeds()
    self._target_client = self._target_stream_type = None
    self._switching = False
    self._prefer_wide = False
    self.available_streams.clear()
    self._calibration_frame = -1
    self.view_from_calib = view_frame_from_device_frame.copy()
    self.view_from_wide_calib = view_frame_from_device_frame.copy()

  def _prepare_view(self, full, dual):
    now = rl.get_time()
    sm = ui_state.sm
    if not self._feeds.keys() <= self.available_streams and now - self._last_discovery >= 1.:
      self._last_discovery = now
      self.available_streams = {VisionStreamType(s) for s in self.client.available_streams(self._name, block=False)}

    # Poll both non-blocking clients so a fallback never starts with an old queued frame.
    frames = {}
    for stream, service in ((NARROW_ROAD_CAM, "narrowRoadCameraState"), (WIDE_CAM, "wideRoadCameraState")):
      feed = self._feeds[stream]
      if stream in self.available_streams and sm.alive[service] and sm.valid[service] and ui_state.received_since_started(service):
        frames[stream] = feed.poll(self._clients[stream], now)
      else:
        feed.discard(self._clients[stream])

    narrow, wide = frames.get(NARROW_ROAD_CAM), frames.get(WIDE_CAM)
    if self._switching:  # Explicit stream selection in the standalone camera viewer.
      self._prefer_wide = self._target_stream_type == WIDE_CAM
    else:
      self._prefer_wide = prefer_wide(sm["carParams"].openpilotLongitudinalControl, sm["carState"].vEgo, self._prefer_wide)
    use_wide = select_wide(narrow, wide, self._prefer_wide and not dual)
    active = WIDE_CAM if use_wide else NARROW_ROAD_CAM
    self._new_frame = self._new_frame or dual or active != self.stream_type or self._feeds[active].updated
    self._stream_type = active
    self.client = self._clients[self.stream_type]
    self.frame = frames.get(self.stream_type)
    fallback = (narrow is None or wide is None) if dual else use_wide != self._prefer_wide
    self._fallback = self.frame is not None and fallback
    if not dual or narrow is None or wide is None:
      return

    # Fit the entire wide field of view on the left. Only project onto the calibrated main image.
    width = (full.width - UI_BORDER_SIZE) / 2
    self._content_rect = rl.Rectangle(full.x + width + UI_BORDER_SIZE, full.y, width, full.height)
    rl.draw_rectangle_rec(rl.Rectangle(full.x, full.y, width + UI_BORDER_SIZE, full.height), rl.BLACK)
    scale = min(width / wide.width, full.height / wide.height)
    w, h = wide.width * scale, wide.height * scale
    dest = rl.Rectangle(full.x + (width - w) / 2, full.y + (full.height - h) / 2, w, h)
    curve, saturation = self._frame_color()
    rl.cpu.target_raylib()
    rl.cpu.nv12(wide.data, wide.uv_offset, wide.stride, wide.width, wide.height, dest, False, curve, round(saturation * 256), True)

  def _handle_mouse_press(self, _):
    if self._click_callback is not None:
      self._click_callback()

  def _handle_mouse_release(self, _):
    # We only call click callback on press
    pass

  def _draw_border(self, rect: rl.Rectangle):
    rl.draw_rectangle_lines_ex(rect, UI_BORDER_SIZE, rl.BLACK)
    border_roundness = 0.12
    border_color = BORDER_COLORS.get(ui_state.status, BORDER_COLORS[UIStatus.DISENGAGED])
    border_rect = rl.Rectangle(rect.x + UI_BORDER_SIZE, rect.y + UI_BORDER_SIZE,
                               rect.width - 2 * UI_BORDER_SIZE, rect.height - 2 * UI_BORDER_SIZE)
    rl.draw_rectangle_rounded_lines_ex(border_rect, border_roundness, 10, UI_BORDER_SIZE, border_color)

  def _update_calibration(self) -> bool:
    sm = ui_state.sm
    key = "extrinsicsCalibration"
    if not (ui_state.received_since_started(key) and sm.alive[key] and sm.valid[key]):
      return False
    calib = sm[key]
    if not projection_ready(calib, self.stream_type == WIDE_CAM):
      return False
    if self._calibration_frame != sm.recv_frame[key]:
      device_from_calib = rot_from_euler(calib.rpyCalib)
      self.view_from_calib = view_frame_from_device_frame @ device_from_calib
      if projection_ready(calib, True):
        wide_from_device = rot_from_euler(calib.wideFromDeviceEuler)
        self.view_from_wide_calib = view_frame_from_device_frame @ wide_from_device @ device_from_calib
      self._calibration_frame = sm.recv_frame[key]
      self._matrix_cache_key = None
    return True

  def _calc_frame_matrix(self, rect: rl.Rectangle) -> np.ndarray:
    # The wide camera can be the only live stream at startup or after a dropout.
    sm = ui_state.sm
    is_wide_camera = self.stream_type == WIDE_CAM
    service = "wideRoadCameraState" if is_wide_camera else "narrowRoadCameraState"
    camera_key = (str(sm["deviceState"].deviceType), str(sm[service].sensor)) if sm.valid["deviceState"] and sm.alive["deviceState"] else None
    cache_key = (
      camera_key,
      sm.recv_frame['extrinsicsCalibration'],
      self._content_rect.x,
      self._content_rect.y,
      self._content_rect.width,
      self._content_rect.height,
      self.stream_type
    )
    if cache_key == self._matrix_cache_key and self._cached_matrix is not None:
      return self._cached_matrix

    # Get camera configuration
    self.device_camera = DEVICE_CAMERAS.get(camera_key) if camera_key is not None else None
    device_camera = self.device_camera or DEFAULT_DEVICE_CAMERA
    intrinsic = device_camera.wide_road.intrinsics if is_wide_camera else device_camera.narrow_road.intrinsics
    calibration = self.view_from_wide_calib if is_wide_camera else self.view_from_calib
    zoom = 2.0 if is_wide_camera else 1.1

    # Calculate transforms for vanishing point
    calib_transform = intrinsic @ calibration
    kep = calib_transform @ INF_POINT

    # Calculate center points and dimensions
    x, y = self._content_rect.x, self._content_rect.y
    w, h = self._content_rect.width, self._content_rect.height
    cx, cy = intrinsic[0, 2], intrinsic[1, 2]

    # Ensure zoom views the whole area
    zoom = max(zoom, w / (2 * cx), h / (2 * cy))

    # Calculate max allowed offsets with margins
    margin = 5
    max_x_offset = max(0.0, cx * zoom - w / 2 - margin)
    max_y_offset = max(0.0, cy * zoom - h / 2 - margin)

    # Calculate and clamp offsets to prevent out-of-bounds issues
    try:
      if abs(kep[2]) > 1e-6:
        x_offset = np.clip((kep[0] / kep[2] - cx) * zoom, -max_x_offset, max_x_offset)
        y_offset = np.clip((kep[1] / kep[2] - cy) * zoom, -max_y_offset, max_y_offset)
      else:
        x_offset, y_offset = 0, 0
    except (ZeroDivisionError, OverflowError):
      x_offset, y_offset = 0, 0

    # Cache the computed transformation matrix to avoid recalculations
    self._matrix_cache_key = cache_key
    self._cached_matrix = np.array([
      [zoom * 2 * cx / w, 0, -x_offset / w * 2],
      [0, zoom * 2 * cy / h, -y_offset / h * 2],
      [0, 0, 1.0]
    ])

    video_transform = np.array([
      [zoom, 0.0, (w / 2 + x - x_offset) - (cx * zoom)],
      [0.0, zoom, (h / 2 + y - y_offset) - (cy * zoom)],
      [0.0, 0.0, 1.0]
    ])
    self._signal_transform = video_transform
    self.model_renderer.set_transform(video_transform @ calib_transform)

    return self._cached_matrix


if __name__ == "__main__":
  gui_app.init_window("OnRoad Camera View")
  road_camera_view = AugmentedRoadView(NARROW_ROAD_CAM)
  gui_app.push_widget(road_camera_view)
  print("***press space to switch camera view***")
  try:
    for _ in gui_app.render():
      ui_state.update()
      if rl.is_key_released(rl.KeyboardKey.KEY_SPACE):
        if WIDE_CAM in road_camera_view.available_streams:
          stream = NARROW_ROAD_CAM if road_camera_view.stream_type == WIDE_CAM else WIDE_CAM
          road_camera_view.switch_stream(stream)
  finally:
    road_camera_view.close()
