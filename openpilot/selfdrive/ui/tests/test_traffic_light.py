import io
import json
from types import SimpleNamespace

import numpy as np
import pytest

from openpilot.cereal import log
from openpilot.selfdrive.modeld import dashboard_bundle, model_make, traffic_model
from openpilot.selfdrive.modeld.traffic_light import Detection, Light, SignalTracker, detect, prepare
from openpilot.selfdrive.modeld.trafficlightd import available
from openpilot.selfdrive.ui.custom import display_settings
from openpilot.selfdrive.ui.departure_alert import Departure
from openpilot.selfdrive.ui.tests.test_departure import Drive


def test_padded_nv12():
  data = bytearray(40)
  data[:4] = data[8:12] = bytes([80, 80, 90, 90])
  data[32:36] = bytes([128, 128, 255, 0])
  image = prepare(SimpleNamespace(data=data, width=4, height=2, stride=8, uv_offset=32))
  assert image.shape == (1, 3, 416, 416) and image.dtype == np.float32
  assert np.all(image[0, :, :208, :208] == 80)
  assert np.all(image[0, :, 208:] == 114)
  assert image[0, 0, 207, 415] == 255 and image[0, 2, 207, 415] == 0


def test_raw_yolox():
  raw = np.zeros((3549, 13), dtype=np.float32)
  i = 10 * 52 + 26
  raw[i, :6] = (0, 0, np.log(3), 0, .98, .95)

  def decode():
    return detect(raw, 1920, 1080, (.5, .55))

  assert decode().light == Light.RED and decode().x == .5
  assert detect(raw, 1920, 1080, (.37, .55)) is None
  assert detect(raw, 1920, 1080, (.5, .35)) is None
  raw[i+1] = raw[i]
  raw[i+1, 0] = -.95
  assert decode().light == Light.RED
  raw[i+1, 5:7] = (0, .88)
  assert decode() is None
  raw[i+1] = 0
  raw[i+5] = raw[i]
  assert decode() is None
  raw[i+5] = 0
  raw[i, 10] = .91
  assert decode().light == Light.LEFT
  raw[i, 6] = .9
  assert decode() is None
  raw[i, 5] = raw[i, 10] = 0
  assert decode().light == Light.GREEN
  raw[i, 6] = .74
  assert decode() is None
  raw[i, 6] = np.nan
  assert decode() is None


@pytest.mark.parametrize("scenario", ["normal", "left", "gap", "repeat", "jump", "loss", "yellow", "short"])
def test_continuity(scenario):
  tracker = SignalTracker()

  def sample(color, tick, x=.5):
    obs = Detection(color, .9, x, .3, .06, .03) if color else None
    return tracker.update(obs, 10. + tick / 5)

  for i in range(10 if scenario == "short" else 11):
    assert (sample(Light.RED, i) is not None) == (i >= 2)
  if scenario == "repeat":
    sample(Light.RED, 10)
  if scenario in ("loss", "yellow"):
    sample(Light.YELLOW if scenario == "yellow" else None, 11)
  start = {"gap": 14, "short": 10, "loss": 12, "yellow": 12}.get(scenario, 11)
  for i in range(10):
    sample(Light.LEFT if scenario == "left" else Light.GREEN, start + i, .56 if scenario == "jump" else .5)
    assert tracker.changed() == (scenario in ("normal", "left") and 5 <= i < 8)


def stopped_drive(**settings):
  d = Drive(SignalDetection=True, SignalAlerts=True, DeparturePrediction=True, **settings)
  d["trafficLight"] = log.Event.new_message().init("trafficLight")
  d.valid["trafficLight"] = d.alive["trafficLight"] = True
  d.advance(70)
  s = d["trafficLight"]
  s.light, s.score, s.changed = int(Light.GREEN), .91, True
  s.x, s.y, s.width, s.height = .5, .3, .06, .03
  s.redSince = 2_100_000_000
  return d, s


def pulse(d, **kwargs):
  d["trafficLight"].captureMonoTime = int((2 + (d.frame + 1) / 20) * 1e9)
  events = d.advance(1, **kwargs)
  return events[0] if events else Departure.NONE


def test_signal_once_per_stop_and_lead_priority():
  d, s = stopped_drive()
  assert pulse(d) == Departure.SIGNAL
  assert d.detector.visible == Departure.SIGNAL
  s.light = 0
  assert not pulse(d) and not d.detector.visible
  s.light = int(Light.GREEN)
  assert not pulse(d)
  d, _ = stopped_drive()
  assert not pulse(d, distance=10.)
  assert not pulse(d)
  d, _ = stopped_drive()
  d.advance(70, 8.)
  assert d.advance(60, 8., 2.) == [Departure.LEAD]


def test_no_prediction_fallback():
  d, _ = stopped_drive()
  d.plan(True)
  assert not d.advance(100)


@pytest.mark.parametrize("scenario", ["wrong_model", "old_red", "weak", "stale", "right", "hazard", "left", "unconfirmed", "alert", "gas"])
def test_reject_signal(scenario):
  d, s = stopped_drive()
  car = d["carState"]
  s.tiny = scenario == "wrong_model"
  s.changed = scenario != "unconfirmed"
  if scenario == "weak":
    s.score = .7
  if scenario == "old_red":
    s.redSince = 100_000_000
  if scenario == "alert":
    d["selfdriveState"].alertSize = "small"
  car.leftBlinker = scenario in ("left", "hazard")
  car.rightBlinker = scenario in ("right", "hazard")
  car.gasPressed = scenario == "gas"
  assert not pulse(d, stale="trafficLight" if scenario == "stale" else None)


def test_left_requires_opt_in_and_blinker():
  d, s = stopped_drive()
  s.light = int(Light.LEFT)
  assert not pulse(d)
  d["carState"].leftBlinker = True
  assert not pulse(d)
  d.settings["SignalLeft"] = True
  assert pulse(d) == Departure.SIGNAL


def test_workload_limits():
  d = Drive()
  device = d["deviceState"] = log.DeviceState.new_message(started=True)
  d.alive["deviceState"] = d.valid["deviceState"] = True
  d.model.modelExecutionTime = .03
  d.advance(1)
  assert available(d, d.now)
  assert not available(d, d.now + .4)
  for obj, attr, value in [(device, "thermalStatus", "overheated"), (device, "gpuUsagePercent", 90),
                           (d.model, "modelExecutionTime", .050), (d.model, "frameDropPerc", 3.),
                           (d["carState"], "standstill", False), (d["carState"], "gearShifter", "park")]:
    old = getattr(obj, attr)
    setattr(obj, attr, value)
    assert not available(d, d.now)
    setattr(obj, attr, old)


def test_checksum_and_defaults(tmp_path, monkeypatch):
  settings = display_settings(None)
  assert traffic_model.selected(settings) == "nano" and settings["SignalDisplay"]
  assert not any(settings[k] for k in ("SignalDetection", "SignalAlerts", "SignalChime", "SignalLeft", "SignalLog"))
  monkeypatch.setattr(traffic_model, "CACHE", tmp_path)
  monkeypatch.setattr(traffic_model, "build_id", lambda _: "current")
  path = traffic_model.artifact("nano")
  path.write_bytes(b"compiled")
  path.with_suffix(".json").write_text(json.dumps(dict(traffic_model.fingerprint("nano"), sha256=traffic_model.digest(path))))
  assert traffic_model.verified_path("nano") == path
  path.write_bytes(b"bad")
  with pytest.raises(ValueError):
    traffic_model.verified_path("nano")
  with pytest.raises(ValueError):
    traffic_model.artifact("../model")
  compiler = traffic_model.SignalCompiler(lambda: False)
  compiler.start("nano")
  assert not compiler.busy and compiler.worker is None


def test_bad_download_rejected(tmp_path, monkeypatch):
  monkeypatch.setattr(traffic_model, "CACHE", tmp_path)
  monkeypatch.setattr(dashboard_bundle, "BUNDLE", tmp_path)
  monkeypatch.setattr(dashboard_bundle.urllib.request, "urlopen", lambda *a, **kw: io.BytesIO(b"corrupt"))
  with pytest.raises(ValueError, match="checksum"):
    traffic_model.fetch("tiny")
  assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("outcome", ["success", "cancel", "invalid"])
def test_compile_transaction(outcome, tmp_path, monkeypatch):
  monkeypatch.setattr(traffic_model, "CACHE", tmp_path)
  monkeypatch.setattr(traffic_model, "build_id", lambda _: "current")
  monkeypatch.setattr(model_make, "drop_priority", lambda: None)
  compiler = traffic_model.SignalCompiler(lambda: True)
  path = traffic_model.artifact("tiny")
  path.write_bytes(b"old")
  path.with_suffix(".failed").touch()
  stages = []

  class Process:
    def __init__(self, cmd, **kwargs):
      stages.append(cmd[-2])
      if cmd[-2] == "compile":
        path.with_suffix(".tmp").write_bytes(b"new")
        if outcome == "cancel":
          compiler.cancel.set()
      self.returncode = int(outcome == "invalid" and cmd[-2] == "validate")

    def __enter__(self):
      return self

    def poll(self):
      return self.returncode

    def __exit__(self, *args):
      pass

  monkeypatch.setattr(traffic_model.subprocess, "Popen", Process)
  compiler._run("tiny")
  assert stages == (["download", "compile"] if outcome == "cancel" else ["download", "compile", "validate"])
  assert not list(tmp_path.glob("*.tmp"))
  assert traffic_model.prepared("tiny") == (outcome == "success")
  if outcome == "success":
    assert compiler.status == "ready" and traffic_model.verified_path("tiny").read_bytes() == b"new"
  else:
    assert compiler.status == ("failed" if outcome == "invalid" else "cancelled")
    assert path.read_bytes() == b"old"
