"""Optional, display-only rear lamp inference. Share a 5 Hz budget across active detectors."""
import time

import numpy as np

from openpilot.selfdrive.modeld.lamp_models import SIZE, enabled_models
from openpilot.selfdrive.modeld.traffic_light import prepare
from openpilot.selfdrive.modeld.traffic_model import artifact, load_detector, prepared, verified_path
from openpilot.selfdrive.ui.custom import display_settings
from openpilot.selfdrive.ui.departure_alert import camera_monotonic, fresh, quiet

STRIDES = (8, 16, 32)
ANCHORS = np.concatenate([np.indices((SIZE // s, SIZE // s))[::-1].reshape(2, -1).T + .5 for s in STRIDES])
SCALES = np.concatenate([np.full(((SIZE // s)**2, 1), s) for s in STRIDES])


def decode(raw, width, height):
  """Decode DFL box logits and class scores, removing overlapping duplicates and conflicting states."""
  if raw.shape not in ((len(ANCHORS), 66), (len(ANCHORS), 67)) or not np.isfinite(raw).all():
    return []
  scores = 1. / (1. + np.exp(-raw[:, 64:].clip(-40, 40)))
  ids = np.flatnonzero(scores.max(axis=1) >= .5)
  if not 0 < len(ids) <= 256:
    return []
  logits = raw[ids, :64].reshape(-1, 4, 16)
  weights = np.exp(logits - logits.max(axis=-1, keepdims=True))
  distances = (weights @ np.arange(16)) / weights.sum(axis=-1)
  scale = SCALES[ids] / (np.array([width, height]) * (SIZE / max(width, height)))
  lo = (ANCHORS[ids] - distances[:, :2]) * scale
  hi = (ANCHORS[ids] + distances[:, 2:]) * scale
  areas = (hi - lo).prod(axis=1)
  keep = []
  for i in np.argsort(-scores[ids].max(axis=1)):
    if len(keep) >= 16:
      break
    if np.any(lo[i] < 0) or np.any(hi[i] > 1) or np.any(hi[i] - lo[i] < .025):
      continue
    intersection = np.maximum(0, np.minimum(hi, hi[i]) - np.maximum(lo, lo[i])).prod(axis=1)
    overlaps = intersection > .45 * (areas + areas[i] - intersection)
    if any(overlaps[j] for j in keep):
      continue
    keep.append(i)
    state = int(scores[ids[i]].argmax())
    if np.any(np.delete(scores[ids[overlaps]], state, axis=1) >= .5):
      return []
  boxes = []
  for i in keep:
    x, y = (hi[i] + lo[i]) / 2
    w, h = hi[i] - lo[i]
    score = scores[ids[i]]
    if score.max() >= .75 and np.partition(score, -2)[-2] < .25:
      boxes.append({"x": float(x), "y": float(y), "width": float(w), "height": float(h),
                    "score": float(score.max()), "state": int(score.argmax())})
  return boxes


def available(sm, now):
  if not all(fresh(sm, k, now) for k in ("modelV2", "selfdriveState", "carState", "narrowRoadCameraState")):
    return False
  car, device, model = sm["carState"], sm["deviceState"], sm["modelV2"]
  return (car.canValid and str(car.gearShifter) == "drive" and not car.standstill and .5 <= car.vEgo <= 70
          and quiet(sm["selfdriveState"]) and sm.valid["deviceState"] and sm.alive["deviceState"]
          and 0 <= now - sm.recv_time["deviceState"] < 2. and device.started and device.thermalStatus == 0
          and device.gpuUsagePercent < 85 and 0 < model.modelExecutionTime < .045 and 0 <= model.frameDropPerc < 2.)


def observe(params):
  from msgq.visionipc import VisionIpcClient
  from openpilot.cereal import messaging
  from openpilot.cereal.visionipc import VisionStreamType
  from openpilot.common.swaglog import cloudlog
  from tinygrad import Context

  sm = messaging.SubMaster(["deviceState", "carState", "modelV2", "selfdriveState", "narrowRoadCameraState"], frequency=5)
  pm = messaging.PubMaster(["rearLampPredictions"])
  client = VisionIpcClient("camerad", VisionStreamType.VISION_STREAM_NARROW_ROAD, True)
  loaded = {}
  last_frame, index, deadline = -1, 0, 0.
  while True:
    time.sleep(max(0., deadline - time.monotonic()))
    sm.update(0)
    now = time.monotonic()
    deadline = now + .2
    if not available(sm, now):
      continue
    names = [name for name in enabled_models(display_settings(params.get("CustomParam"))) if prepared(name)]
    if not names:
      return
    name = names[index % len(names)]
    index += 1
    try:
      if name not in loaded:
        with Context(DEV="QCOM"):
          loaded[name] = load_detector(verified_path(name), name)
        continue
      if not client.is_connected() and not client.connect(False):
        continue
      buf = client.recv(timeout_ms=25)
      if buf is None:
        continue
      frame, eof = client.frame_id, camera_monotonic(client.timestamp_eof)
      stamp = eof * 1e-9
      if frame <= last_frame or not 0 <= time.monotonic() - stamp < .13:
        last_frame = frame
        continue
      last_frame = frame
      start = time.monotonic()
      rgb = np.ascontiguousarray(prepare(buf, SIZE)[:, ::-1]) / 255.
      if buf.frame_id != frame:
        continue
      with Context(DEV="QCOM"):
        raw = loaded[name](rgb)
      boxes = decode(raw, buf.width, buf.height)
    except Exception:
      cloudlog.exception(f"Rear lamp detector failed: {name}")
      artifact(name).with_suffix(".failed").touch()
      continue
    sm.update(0)
    now = time.monotonic()
    if now - start > .1 or now - stamp > .23 or not available(sm, now):
      deadline = now + 5.
      continue
    msg = messaging.new_message("rearLampPredictions", valid=True)
    info = msg.rearLampPredictions
    info.captureMonoTime, info.frameId, info.model, info.boxes = eof, frame, name, boxes
    pm.send("rearLampPredictions", msg)


def main():
  from openpilot.common.params import Params
  from openpilot.common.realtime import drop_realtime
  from openpilot.common.swaglog import cloudlog
  drop_realtime()
  params = Params()
  while True:
    try:
      observe(params)
    except Exception:
      cloudlog.exception("Rear lamp observer unavailable")
    time.sleep(5)


if __name__ == "__main__":
  main()
