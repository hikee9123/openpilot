"""PC-only camera preview. No manager, vehicle processes, or simulated vehicle/DM publishers."""
import os
import sys
import time

from openpilot.tools.cam_sim.road_camerad import RoadFrameGenerator


def options(env, pc):
  if not pc:
    raise RuntimeError("Camera preview is PC-only")
  mode = env.get("CAM_SIM", "").lower()
  if mode not in ("road", "webcam"):
    raise ValueError("Set CAM_SIM=road or CAM_SIM=webcam")
  width, height = int(env.get("CAM_SIM_WIDTH", "1928")), int(env.get("CAM_SIM_HEIGHT", "1208"))
  fps = int(env.get("CAM_SIM_FPS", "20"))
  if width % 2 or height % 2 or not (64 <= width <= 3840 and 64 <= height <= 2160 and 1 <= fps <= 60):
    raise ValueError("Use even NV12 dimensions, 64x64 to 3840x2160, and 1 to 60 FPS")
  return mode, width, height, fps


def preview_messages(new_message, frame_id, timestamp):
  # Feed the local UI's SubMaster directly. These messages never enter the message bus.
  camera = new_message("narrowRoadCameraState", valid=True)
  camera.narrowRoadCameraState.frameId = frame_id
  camera.narrowRoadCameraState.timestampSof = timestamp
  camera.narrowRoadCameraState.timestampEof = timestamp
  driver = new_message("driverStateV2", valid=True)
  driver.driverStateV2.frameId = frame_id
  for data in (driver.driverStateV2.leftDriverData, driver.driverStateV2.rightDriverData):
    data.faceOrientation = [0., 0., 0.]
    data.faceOrientationStd = [.01, .01, .01]
    data.facePosition = [0., 0.]
    data.faceProb = 1.
  monitor = new_message("driverMonitoringState", valid=True)
  monitor.driverMonitoringState.activePolicy = "vision"
  monitor.driverMonitoringState.visionPolicyState.faceDetected = True
  return [camera, driver, monitor, new_message("selfdriveState", valid=True)]


def viewer(mode, width, height, fps):
  from openpilot.common.hardware import PC
  if not PC or not os.environ.get("OPENPILOT_PREFIX"):
    raise RuntimeError("A private PC preview session is required")
  import raylib_nb as rl
  from msgq.visionipc import VisionIpcServer
  from openpilot.cereal import messaging
  from openpilot.selfdrive.ui.onroad.augmented_road_view import AugmentedRoadView, NARROW_ROAD_CAM
  from openpilot.selfdrive.ui.ui_state import ui_state
  from openpilot.system.ui.lib.application import gui_app, FontWeight

  cam = None
  if mode == "webcam":
    from openpilot.system.camerad.webcam.camera import Camera
    source = os.getenv("NARROW_ROAD_CAM", os.getenv("ROAD_CAM", "0"))
    if sys.platform.startswith("linux") and source.isdigit():
      source = f"/dev/video{source}"
    cam = Camera("narrowRoadCameraState", NARROW_ROAD_CAM, source)
    width, height = cam.W, cam.H
    if not cam.cap.isOpened() or width <= 0 or height <= 0 or width % 2 or height % 2:
      cam.cap.release()
      raise RuntimeError("Webcam unavailable or incompatible with NV12")
  else:
    road = RoadFrameGenerator(width, height)

  try:
    server = VisionIpcServer("camerad")
    server.create_buffers(NARROW_ROAD_CAM, 4, width, height)
    server.start_listener()
    gui_app.init_window("openpilot PC camera preview", fps=fps)
    ui_state.started = True
    ui_state.started_time = time.monotonic()
    gui_app.push_widget(AugmentedRoadView())
    frame_id = 0
    for render, _, _ in gui_app.render():
      if not render:
        continue
      if cam is None:
        yuv = road.frame(frame_id)
      else:
        ok, frame = cam.cap.read()
        if not ok:
          raise RuntimeError("Webcam frame unavailable")
        # The legacy PC camera preview uses the webcam's original orientation.
        yuv = cam.bgr2nv12(frame).tobytes()
      stamp = time.monotonic_ns()
      server.send(NARROW_ROAD_CAM, yuv, frame_id, stamp, stamp)
      ui_state.sm.update_msgs(time.monotonic(), preview_messages(messaging.new_message, frame_id, stamp))
      rl.draw_text_ex(gui_app.font(FontWeight.BOLD), f"PC SIM  /  {mode.upper()}  /  DM SIM", rl.Vector2(50, gui_app.height - 75),
                      34, 0, rl.YELLOW)
      frame_id += 1
  finally:
    if cam is not None:
      cam.cap.release()


def main():
  from openpilot.common.hardware import PC
  settings = options(os.environ, PC)
  # OpenpilotPrefix cleans its private paths on exit. Never inherit custom paths for this session.
  for key in ("LOG_ROOT", "PARAMS_ROOT", "COMMA_CACHE", "ZMQ"):
    os.environ.pop(key, None)
  os.environ["BIG"] = "1"
  from openpilot.common.prefix import OpenpilotPrefix
  with OpenpilotPrefix():
    viewer(*settings)


if __name__ == "__main__":
  main()
