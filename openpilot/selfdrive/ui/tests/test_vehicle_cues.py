from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest

from openpilot.cereal import log
from openpilot.selfdrive.ui.custom import display_settings
from openpilot.selfdrive.ui.onroad import vehicle_cues
from openpilot.selfdrive.ui.onroad.lead_tracking import Target, track_leads
from openpilot.selfdrive.ui.onroad.rear_lamps import LampHistory, Lamps, Reading, RoadImage
from openpilot.selfdrive.ui.onroad.vehicle_cues import Cue, VehicleCues
from openpilot.selfdrive.ui.tests.test_departure import Drive


@pytest.fixture(autouse=True)
def stable_processing_time(monkeypatch):
  monkeypatch.setattr(vehicle_cues, "time", SimpleNamespace(monotonic=lambda: 0.))


class Scene:
  def __init__(self):
    self.d = d = Drive(ShowCarTracking=True, VehicleMotion=True, RearLamps=True)
    d["carState"].standstill = False
    d["carState"].vEgo = 20.
    d["deviceState"] = log.DeviceState.new_message(started=True)
    d.alive["deviceState"] = d.valid["deviceState"] = True
    d.model.modelExecutionTime = .03
    d.model.position.x = [0., 20., 60.]
    d.model.position.z = [0.] * 3
    d.model.laneLines = [{"x": [0., 60.], "y": [y, y]} for y in (-5.4, -1.8, 1.8, 5.4)]
    d.model.laneLineProbs = [.8] * 4
    self.cues = VehicleCues()

  def step(self, x=15., y=0., v=0., track=7, lamps=None, stale=None, image_age=0., camera_only=False):
    d = self.d
    d.advance(1, stale=stale)
    d.model.velocity.x = [d["carState"].vEgo]
    if camera_only:
      d.model.leadsV3 = [{"x": [x + 1.52], "y": [-y], "v": [v + d["carState"].vEgo], "prob": .9}]
      d["radarTracks"].points = []
    else:
      d["radarTracks"].points = [{"trackId": track, "dRel": x, "yRel": y, "vRel": v}]
    targets = track_leads(d.model, d["radarTracks"], d["radarState"])
    image = road_image(d.now - image_age, lamps) if lamps is not None else None
    return self.cues.update(d, targets, d.settings, d.now, 1., image)


def road_image(stamp, lamps):
  # Padded synthetic NV12 with three red patches and independent amber patches.
  y = np.full((368, 672), 42, dtype=np.uint8)
  uv = np.full((180, 672), 128, dtype=np.uint8)

  def patch(x, row, amber):
    y[row-4:row+4, x-6:x+6] = 172 if amber else 105
    uv[row//2-2:row//2+2, x-6:x+6:2] = 48 if amber else 94
    uv[row//2-2:row//2+2, x-5:x+6:2] = 174 if amber else 229

  for x, side in ((294, Lamps.LEFT), (346, Lamps.RIGHT)):
    if lamps & side:
      patch(x, 194, True)
    if lamps & Lamps.BRAKE:
      patch(x, 204, False)
  if lamps & Lamps.BRAKE:
    patch(320, 180, False)
  buf = SimpleNamespace(data=y.tobytes() + uv.tobytes(), uv_offset=y.size, stride=672, width=640, height=360, frame_id=1)
  return RoadImage(buf, 1, stamp, np.array([[320., 600., 0.], [180., 0., 600.], [1., 0., 0.]]), 1.4)


def test_defaults_and_disable():
  settings = display_settings(None)
  assert not any(settings[k] for k in ("VehicleMotion", "RearLamps", "ShowCarTracking"))
  s = Scene()
  assert s.step()
  s.d.settings["ShowCarTracking"] = False
  assert not s.step() and not s.cues.tracks


@pytest.mark.parametrize("decel,expected", [(0., Cue()), (2., Cue(True)), (4., Cue(True, True))])
def test_lead_deceleration(decel, expected):
  s = Scene()
  for i in range(14):
    t = i / 20
    result = s.step(x=20 - .5 * decel * t ** 2, v=-decel * t)
  assert result["EGO"] == expected
  assert s.step(x=20., track=8)["EGO"] == Cue()


def test_ego_acceleration_and_target_jump():
  s = Scene()
  for i in range(16):
    s.d["carState"].vEgo = 20. + .2 * i
    assert s.step(v=-.2 * i)["EGO"] == Cue()
  assert s.step(x=8., v=-9.)["EGO"] == Cue()


@pytest.mark.parametrize("side,lane", [(1, "LEFT"), (-1, "RIGHT")])
def test_approach_then_merge(side, lane):
  s = Scene()
  for i in range(13):
    result = s.step(y=side * (4. - .05 * i))
  assert result[lane].inward and not result[lane].merging
  for i in range(13, 25):
    result = s.step(y=side * (4. - .05 * i))
  assert result[lane].merging and not result[lane].lamps
  s.d["carState"].leftBlinker = True
  assert s.step(y=side * 2.75)[lane] == Cue()


@pytest.mark.parametrize("fault", ["line", "ego_change", "outward", "fixed", "changed_track"])
def test_suppress_spurious_approach(fault):
  s = Scene()
  if fault == "line":
    s.d.model.laneLineProbs = [.1] * 4
  if fault == "ego_change":
    s.d.model.meta.laneChangeState = "laneChangeStarting"
  for i in range(14):
    y = {"outward": 2.7 + .05 * i, "fixed": 3.6}.get(fault, 3.4 - .05 * i)
    result = s.step(y=y, track=i if fault == "changed_track" else 7)
    assert not result["LEFT"].inward


def test_unsound_inputs_and_alert_priority():
  s = Scene()
  assert not s.step(stale="radarTracks")
  assert not s.step(stale="modelV2")
  s.d["selfdriveState"].alertSize = "small"
  assert not s.step()
  s.d["selfdriveState"].alertSize = "none"
  s.d["radarTracks"].errors.canError = True
  assert not s.step()


@pytest.mark.parametrize("signal", [Lamps.LEFT, Lamps.RIGHT, Lamps.HAZARDS])
def test_camera_to_dashboard(signal):
  s = Scene()
  observed = []
  for i in range(36):
    phase = i % 14
    flags = signal if phase < 7 else Lamps.NONE
    if i >= 12:
      flags |= Lamps.BRAKE
    observed.append(s.step(lamps=flags)["EGO"].lamps)
  assert not any(observed[:12])
  assert signal | Lamps.BRAKE in observed
  assert not s.step()["EGO"].lamps


def test_static_light_single_flash_and_changed_side():
  for sequence in ([1] * 18, [1]*4 + [0]*14, [1]*4 + [0]*3 + [2]*4, [1, 0]*12):
    history = LampHistory()
    for i, value in enumerate(sequence):
      assert history.update(5. + i/10, Reading(200, 200, 200, Lamps(value*2)), True) == Lamps.NONE


def test_brake_evidence_and_gap():
  dark, two = Reading(0, 0, 0, Lamps.NONE), Reading(210, 210, 0, Lamps.NONE)
  for slowing in (True, False):
    history = LampHistory()
    for i in range(10):
      lamps = history.update(4. + i/10, dark if i < 5 else two, slowing)
    assert bool(lamps & Lamps.BRAKE) == slowing
    assert not history.update(5.4, two, slowing)


def test_reject_bad_projection_and_overwritten_frame():
  target = Target(15., 0., 0., "CAMERA")
  image = road_image(2., Lamps.LEFT)
  path = Scene().d.model.position
  assert image.measure(target, path).amber == Lamps.LEFT
  assert image.measure(replace(target, lateral=9.), path) is None
  assert replace(image, frame_id=2).measure(target, path) is None
  assert replace(image, camera_height=float("nan")).measure(target, path) is None
  image.frame.data = b""
  assert image.measure(target, path) is None


def test_overload_suppresses_only_lamps():
  s = Scene()
  s.d["deviceState"].thermalStatus = "overheated"
  for i in range(20):
    result = s.step(v=-.1 * i, lamps=Lamps.NONE if i < 10 else Lamps.BRAKE)
  assert result["EGO"] == Cue(slowing=True)


def test_camera_only_and_duplicate_frames():
  s = Scene()
  for i in range(13):
    result = s.step(camera_only=True, v=-.1 * i)
  assert result["EGO"].slowing
  d = s.d
  targets = track_leads(d.model)
  before = len(s.cues.tracks["EGO"].history)
  for _ in range(10):
    assert s.cues.update(d, targets, d.settings, d.now, 1., None) == result
  assert len(s.cues.tracks["EGO"].history) == before
  d.model.timestampEof = int((d.now - .35) * 1e9)
  assert not s.cues.update(d, targets, d.settings, d.now, 1., None)


@pytest.mark.parametrize("change", ["stale_image", "replacement", "disabled", "overload", "loss"])
def test_lamps_clear_immediately(change):
  s = Scene()
  for i in range(18):
    result = s.step(lamps=Lamps.NONE if i < 10 else Lamps.BRAKE)
  assert result["EGO"].lamps == Lamps.BRAKE
  if change == "disabled":
    s.d.settings["RearLamps"] = False
  if change == "overload":
    s.d.model.frameDropPerc = 4.
  after = s.step(track=8 if change == "replacement" else 7, image_age=.25 if change == "stale_image" else 0.,
                 lamps=None if change == "loss" else Lamps.BRAKE)
  assert not after["EGO"].lamps


def test_one_sided_red_cannot_trigger_braking():
  history = LampHistory()
  for i in range(15):
    sample = Reading(220, 0, 200, Lamps.NONE) if i >= 5 else Reading(0, 0, 0, Lamps.NONE)
    assert not history.update(4. + i/10, sample, True)


def test_processing_cooldown(monkeypatch):
  s = Scene()
  elapsed = iter((0., .005))
  monkeypatch.setattr(vehicle_cues.time, "monotonic", lambda: next(elapsed, .006))
  s.step(lamps=Lamps.NONE)
  assert s.cues.cooldown == s.d.now + 2.
  for _ in range(39):
    assert not s.step(lamps=Lamps.BRAKE)["EGO"].lamps
    assert s.cues.tracks["EGO"].lamp_time < 0
  s.step(lamps=Lamps.NONE)
  assert s.cues.tracks["EGO"].lamp_time == s.d.now
