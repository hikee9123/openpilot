import io
from types import SimpleNamespace

import numpy as np
import pytest

from openpilot.cereal import log
from openpilot.selfdrive.modeld import dashboard_bundle, traffic_model
from openpilot.selfdrive.modeld.lamp_models import SOURCES, assemble, enabled_models, validate_logits
from openpilot.selfdrive.modeld.rear_lampd import available, decode
from openpilot.selfdrive.ui.custom import display_settings
from openpilot.selfdrive.ui.onroad import vehicle_cues
from openpilot.selfdrive.ui.onroad.rear_lamps import Lamps
from openpilot.selfdrive.ui.tests.test_vehicle_cues import Scene


def test_defaults_and_models():
  settings = display_settings({"RearLamps": True, "ShowCarTracking": True})
  assert not enabled_models(settings)
  settings.update(RearBrakeAI=True, RearTurnAI=True)
  assert enabled_models(settings) == ["brake8", "turn12"]
  settings["RearBrake11"] = True
  assert enabled_models(settings) == ["brake11", "turn12"]
  settings["ShowCarTracking"] = False
  assert not enabled_models(settings)


@pytest.mark.parametrize("width,height", [(1928, 1208), (1344, 760), (320, 320), (98, 142)])
def test_lamp_rgb_matches_nv12_sampling(width, height):
  from openpilot.selfdrive.modeld.rear_lampd import prepare_rgb
  from openpilot.selfdrive.modeld.traffic_light import prepare
  from openpilot.system.camerad.cameras.nv12_info import get_nv12_info

  stride, rows, _, size = get_nv12_info(width, height)
  buf = SimpleNamespace(width=width, height=height, stride=stride, uv_offset=stride * rows,
                        data=np.random.default_rng(42).integers(0, 256, size, dtype=np.uint8))
  actual = prepare_rgb(buf)
  assert actual.dtype == np.float32 and actual.flags.c_contiguous
  np.testing.assert_array_equal(actual, prepare(buf, 320)[:, ::-1] / 255.)
  buf.data = buf.data[:buf.uv_offset]
  with pytest.raises((ValueError, IndexError)):
    prepare_rgb(buf)


@pytest.mark.parametrize("model", list(SOURCES))
def test_untrusted_source_and_bad_output(model, tmp_path, monkeypatch):
  monkeypatch.setattr(traffic_model, "CACHE", tmp_path)
  monkeypatch.setattr(dashboard_bundle, "BUNDLE", tmp_path)
  monkeypatch.setattr(dashboard_bundle.urllib.request, "urlopen", lambda *args, **kwargs: io.BytesIO(b"bad"))
  with pytest.raises(ValueError, match="checksum"):
    traffic_model.fetch(model)
  assert not list(tmp_path.iterdir())
  with pytest.raises(ValueError, match="checksum"):
    assemble(model, bytes(SOURCES[model][1]))
  with pytest.raises(ValueError, match="reference"):
    validate_logits(model, np.zeros((2100, 67 if model == "turn12" else 66)))


@pytest.mark.parametrize("classes", [2, 3])
def test_raw_heads_and_conflicts(classes):
  raw = np.full((2100, 64 + classes), -20., dtype=np.float32)
  i = 12 * 40 + 19
  raw[i, [3, 19, 35, 51, 65]] = 10
  boxes = decode(raw, 1920, 1200)
  assert len(boxes) == 1 and boxes[0]["state"] == 1
  assert boxes[0]["x"] == pytest.approx(.4875)
  assert boxes[0]["y"] == pytest.approx(.5)
  assert boxes[0]["width"] == pytest.approx(.15)
  raw[i+1] = raw[i]
  assert len(decode(raw, 1920, 1200)) == 1
  raw[i+1, 64:66] = [10, -20]
  assert not decode(raw, 1920, 1200)
  raw[i+1] = -20
  raw[i, 65] = 0
  assert not decode(raw, 1920, 1200)
  raw[i, 65] = np.inf
  assert not decode(raw, 1920, 1200)


def test_turn_overlap_checks_all_active_classes_after_filtering():
  raw = np.full((2100, 67), -20., dtype=np.float32)
  i = 12 * 40 + 19
  raw[i, [3, 19, 35, 51, 66]] = 10
  raw[i + 1] = raw[i]
  raw[i + 1, 66] = 2
  assert decode(raw, 1920, 1200)[0]["state"] == 2
  # The suppressed box still contradicts the winner at the sigmoid boundary.
  raw[i + 1, 64] = -1e-8
  assert not decode(raw, 1920, 1200)


def test_device_guards():
  s = Scene()
  s.step()
  d = s.d
  assert available(d, d.now)
  assert not available(d, d.now + .4)
  d["carState"].standstill = True
  assert not available(d, d.now)
  d["carState"].standstill = False
  d["deviceState"].gpuUsagePercent = 90
  assert not available(d, d.now)
  d["deviceState"].gpuUsagePercent = 20
  d.model.frameDropPerc = 3
  assert not available(d, d.now)


@pytest.fixture
def scene(monkeypatch):
  monkeypatch.setattr(vehicle_cues, "time", SimpleNamespace(monotonic=lambda: 0.))
  s = Scene()
  s.d.settings.update(RearBrakeAI=True, RearTurnAI=True)
  s.d.valid["rearLampPredictions"] = s.d.alive["rearLampPredictions"] = True
  s.d["rearLampPredictions"] = log.Event.new_message().init("rearLampPredictions")
  return s


def send(scene, model="brake8", state=1, x=.5, stale=False, duplicate=False):
  d = scene.d
  msg = log.Event.new_message()
  pred = msg.init("rearLampPredictions")
  pred.model, pred.frameId = model, d.frame
  pred.captureMonoTime = int((d.now - (.7 if stale else .05)) * 1e9)
  box = {"x": x, "y": .54, "width": .12, "height": .15, "score": .95, "state": state}
  pred.boxes = [box, box] if duplicate else [box]
  with log.Event.from_bytes(msg.to_bytes()) as event:
    d["rearLampPredictions"] = event.as_builder().rearLampPredictions


def test_braking_requires_two_frames_and_both_red_lamps(scene):
  for _ in range(10):
    scene.step(lamps=Lamps.BRAKE)
  send(scene)
  for _ in range(4):
    assert not scene.step(lamps=Lamps.BRAKE)["EGO"].ai
  send(scene)
  assert scene.step(lamps=Lamps.BRAKE)["EGO"].ai == Lamps.BRAKE
  send(scene, state=0)
  assert not scene.step(lamps=Lamps.BRAKE)["EGO"].ai
  for _ in range(15):
    send(scene)
    assert not scene.step(lamps=Lamps.NONE)["EGO"].ai


@pytest.mark.parametrize("fault", ["wrong_model", "stale", "duplicate", "offset", "new_id", "expired"])
def test_no_false_match(scene, fault):
  for i in range(24):
    if i in (10, 14):
      send(scene, model="brake11" if fault == "wrong_model" else "brake8", x=.8 if fault == "offset" else .5,
           stale=fault == "stale", duplicate=fault == "duplicate")
    cue = scene.step(lamps=Lamps.BRAKE, track=8 if fault == "new_id" and i >= 13 else 7)["EGO"]
    if fault != "expired":
      assert not cue.ai
  assert not cue.ai


@pytest.mark.parametrize("side,state", [(Lamps.LEFT, 1), (Lamps.RIGHT, 0), (Lamps.HAZARDS, 0), (Lamps.LEFT, 0)])
def test_direction_and_hazard_suppression(scene, side, state):
  for i in range(22):
    if i in (14, 18):
      send(scene, "turn12", state)
    cue = scene.step(lamps=side if i < 6 or i >= 12 else Lamps.NONE)["EGO"]
  assert cue.ai == (side if (side == Lamps.LEFT and state == 1) or (side == Lamps.RIGHT and state == 0) else Lamps.NONE)


def test_single_pulse_cannot_be_promoted_to_turn(scene):
  for i in range(22):
    if i in (14, 18):
      send(scene, "turn12", 1)
    assert not scene.step(lamps=Lamps.LEFT if i >= 12 else Lamps.NONE)["EGO"].ai
