"""Optional C3X stop-only traffic light observer. Publishes no car commands."""
import math
import time

from openpilot.selfdrive.modeld.traffic_light import SignalTracker, detect, prepare
from openpilot.selfdrive.modeld.traffic_model import artifact, load_detector, selected, verified_path
from openpilot.selfdrive.ui.custom import display_settings
from openpilot.selfdrive.ui.departure_alert import camera_monotonic, fresh, quiet, stopped


def available(sm, now):
  if not all(fresh(sm, k, now) for k in ("modelV2", "selfdriveState", "carState", "narrowRoadCameraState")):
    return False
  if not stopped(sm["carState"]) or not quiet(sm["selfdriveState"]):
    return False
  device, model = sm["deviceState"], sm["modelV2"]
  return (sm.alive["deviceState"] and sm.valid["deviceState"] and 0 <= now - sm.recv_time["deviceState"] < 2.
          and device.started and device.thermalStatus == 0 and device.gpuUsagePercent < 90
          and 0 < model.modelExecutionTime < .048 and 0 <= model.frameDropPerc < 3.)


def vanishing_point(sm, buf):
  from openpilot.common.transformations.camera import DEVICE_CAMERAS, view_frame_from_device_frame
  from openpilot.common.transformations.orientation import rot_from_euler
  from openpilot.selfdrive.ui.onroad.road_feed import projection_ready

  calib = sm["extrinsicsCalibration"]
  if not (sm.valid["extrinsicsCalibration"] and sm.alive["extrinsicsCalibration"]
          and 0 <= time.monotonic() - sm.recv_time["extrinsicsCalibration"] < .8 and projection_ready(calib, False)):
    return None
  camera = DEVICE_CAMERAS.get((str(sm["deviceState"].deviceType), str(sm["narrowRoadCameraState"].sensor)))
  if camera is None or camera.narrow_road.size != (buf.width, buf.height):
    return None
  x, y, z = camera.narrow_road.intrinsics @ view_frame_from_device_frame @ rot_from_euler(calib.rpyCalib)[:, 0]
  if not math.isfinite(z) or z <= .1:
    return None
  return x / z / buf.width, y / z / buf.height


def observe(params):
  from msgq.visionipc import VisionIpcClient
  from openpilot.cereal import messaging
  from openpilot.cereal.visionipc import VisionStreamType
  from openpilot.common.swaglog import cloudlog
  from tinygrad import Context

  sm = messaging.SubMaster(["deviceState", "carState", "selfdriveState", "modelV2", "extrinsicsCalibration", "narrowRoadCameraState"],
                           frequency=5)
  pm = messaging.PubMaster(["trafficLight"])
  client = VisionIpcClient("camerad", VisionStreamType.VISION_STREAM_NARROW_ROAD, True)
  settings = display_settings(params.get("CustomParam"))
  name = selected(settings)
  tracker = SignalTracker()
  infer = None
  deadline = 0.
  last_frame = -1
  last_log = 0
  while True:
    time.sleep(max(0., deadline - time.monotonic()))
    sm.update(0)
    now = time.monotonic()
    deadline = now + .2
    if not available(sm, now):
      tracker = SignalTracker()
      continue
    settings = display_settings(params.get("CustomParam"))
    if not settings["SignalDetection"] or selected(settings) != name:
      return
    if infer is None:
      with Context(DEV="QCOM"):
        infer = load_detector(verified_path(name))
      continue
    if not client.is_connected() and not client.connect(False):
      continue
    buf = client.recv(timeout_ms=25)
    if buf is None:
      continue
    frame, eof = client.frame_id, camera_monotonic(client.timestamp_eof)
    stamp = eof * 1e-9
    if frame <= last_frame or not 0 <= time.monotonic() - stamp < .15:
      tracker = SignalTracker()
      last_frame = frame
      continue
    last_frame = frame
    horizon = vanishing_point(sm, buf)
    if horizon is None:
      tracker = SignalTracker()
      continue
    start = time.monotonic()
    image = prepare(buf)
    if buf.frame_id != frame:
      tracker = SignalTracker()
      continue
    with Context(DEV="QCOM"):
      raw = infer(image)
    elapsed = time.monotonic() - start
    obs = tracker.update(detect(raw, buf.width, buf.height, horizon), stamp)
    sm.update(0)
    now = time.monotonic()
    if elapsed > .16 or now - stamp >= .3 or not available(sm, now):
      tracker = SignalTracker()
      if elapsed > .16:
        deadline = now + 5.
      continue
    msg = messaging.new_message("trafficLight", valid=True)
    info = msg.trafficLight
    info.frameId, info.captureMonoTime = frame, eof
    info.tiny = name == "tiny"
    info.inferenceMs = elapsed * 1000.
    if obs is not None:
      info.light, info.score = int(obs.light), obs.score
      info.x, info.y, info.width, info.height = obs.x, obs.y, obs.width, obs.height
      info.redSince = int(tracker.red_since * 1e9)
      info.changed = tracker.changed()
    pm.send("trafficLight", msg)
    if info.light != last_log and settings["SignalLog"]:
      cloudlog.info(f"Traffic light {name}: class={info.light} score={info.score:.2f} ms={info.inferenceMs:.1f}")
    last_log = info.light


def main():
  from openpilot.common.params import Params
  from openpilot.common.realtime import drop_realtime
  from openpilot.common.swaglog import cloudlog
  drop_realtime()
  params = Params()
  try:
    observe(params)
  except Exception:
    cloudlog.exception("Signal observer unavailable for this drive")
    # The manager withdraws this optional process on its next check. Expose the failure in settings.
    try:
      artifact(selected(display_settings(params.get("CustomParam")))).with_suffix(".failed").touch()
    except OSError:
      cloudlog.exception("Could not mark traffic model unavailable")
  # Wait for the manager to stop us, avoiding a restart loop if the cache is read-only.
  while True:
    time.sleep(1)


if __name__ == "__main__":
  main()
