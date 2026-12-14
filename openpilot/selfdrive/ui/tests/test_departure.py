import sys
from types import SimpleNamespace

import numpy as np
import pytest
from opendbc.car.structs import CarState, RadarData

from openpilot.cereal import log
from openpilot.selfdrive.ui.custom import display_settings, fill_ui_settings
from openpilot.selfdrive.ui.departure_alert import Departure, DepartureAlert, current_signal, predicted_motion
from openpilot.selfdrive.ui.departure_sound import DeparturePlayer, preview


class Drive(dict):
  """20 Hz scenario with real cereal fields and a controllable monotonic clock."""
  def __init__(self, **settings):
    super().__init__(carState=CarState.new_message(standstill=True, canValid=True, gearShifter="drive", brakePressed=True),
                     selfdriveState=log.SelfdriveState.new_message(), modelV2=log.ModelDataV2.new_message(),
                     narrowRoadCameraState=None, radarTracks=RadarData.new_message(), radarState=log.RadarState.new_message(),
                     uICustom=log.Event.new_message().init("uICustom"))
    self.valid = dict.fromkeys(self, True)
    self.updated = dict.fromkeys(self, True)
    self.alive = dict.fromkeys(self, True)
    self.frame = 0
    self.detector = DepartureAlert()
    self.settings = display_settings({"DepartureAlert": True, **settings})
    self.model = self["modelV2"]
    self.model.init("leadsV3", 3)
    self.model.position.t = [0., 1., 2., 3., 4.]
    self.model.position.y = [0.] * 5
    self.plan(False)
    self.advance(1)

  def plan(self, moving):
    self.model.position.x = [0., .5, 1.5, 3., 5.] if moving else [0.] * 5
    self.model.velocity.x = [0., 1., 1.4, 1.8, 2.] if moving else [0.] * 5
    self.model.action.shouldStop = not moving
    self.model.action.desiredAcceleration = .6 if moving else 0.

  def advance(self, frames, distance=None, speed=0., lateral=0., track=None, frozen=False, stale=None):
    events = []
    for i in range(frames):
      self.frame += 1
      self.now = 2 + self.frame / 20
      self.recv_time = dict.fromkeys(self, self.now)
      self.logMonoTime = dict.fromkeys(self, int(self.now * 1e9))
      if stale:
        self.logMonoTime[stale] -= 500_000_000
      if not frozen:
        self.model.frameId = self.frame
      lead = self.model.leadsV3[0]
      lead.prob = 0. if distance is None else .95
      if distance is not None:
        d = distance + i * speed / 20
        lead.x, lead.y, lead.v = [d + 1.52], [lateral], [speed]
        if track is not None:
          self["radarTracks"].points = [{"trackId": track, "dRel": d, "vRel": speed, "yRel": -lateral}]
      signal = current_signal(self, self.now, 1., self.settings) if "trafficLight" in self else None
      event = self.detector.update(self, self.now, 1., self.settings, signal)
      if event:
        events.append(event)
    return events


def test_defaults_and_wire_format():
  cfg = display_settings({"DepartureVolume": 150, "DepartureStopSeconds": 0})
  assert not cfg["DepartureAlert"] and not cfg["DeparturePrediction"]
  assert cfg["DepartureLead"] and cfg["DepartureMessage"] and cfg["DepartureSound"]
  assert cfg["DepartureStopSeconds"] == cfg["DepartureMessageSeconds"] == 3
  msg = log.Event.new_message()
  info = msg.init("uICustom").userInterface
  fill_ui_settings(info, cfg)
  assert info.departureVolume == 50 and info.departureChime == 0
  d = Drive(DepartureAlert=False)
  assert not d.advance(70, 8.) and not d.advance(60, 8., 2.)


def test_lead_once_until_driving_again():
  d = Drive(DepartureMessageSeconds=1)
  assert not d.advance(70, 8.)
  assert not d.advance(16, 8., 1.)  # speed alone is insufficient
  assert d.advance(20, 8.8, 1.) == [Departure.LEAD]
  assert d.detector.visible == Departure.LEAD
  assert not d.advance(25, 9.8)
  assert not d.detector.visible
  d.advance(12, 9.8, stale="carState")
  d["carState"].standstill, d["carState"].vEgo = False, .8
  d.advance(25)
  d["carState"].standstill, d["carState"].vEgo = True, 0.
  assert not d.advance(70, 8.) and not d.advance(40, 8., 2.)
  d["carState"].standstill, d["carState"].vEgo = False, 2.
  d.advance(25)
  d["carState"].standstill, d["carState"].vEgo = True, 0.
  d.advance(70, 8.)
  assert d.advance(40, 8., 2.) == [Departure.LEAD]


@pytest.mark.parametrize("key,value", [("gearShifter", "park"), ("gearShifter", "reverse"), ("gearShifter", "neutral"),
                                       ("parkingBrake", True), ("gasPressed", True), ("doorOpen", True), ("canValid", False),
                                       ("standstill", False), ("vEgo", .1)])
def test_vehicle_guards(key, value):
  d = Drive()
  d.advance(70, 8.)
  setattr(d["carState"], key, value)
  assert not d.advance(40, 8., 2.)


@pytest.mark.parametrize("service", ["modelV2", "narrowRoadCameraState", "selfdriveState", "radarTracks", "radarState", "carState"])
def test_stale_publication(service):
  d = Drive()
  d.advance(70, 8.)
  assert not d.advance(40, 8., 2., stale=service)


def test_unreliable_observations_and_short_stop():
  for args in ({"lateral": 3.3}, {"frozen": True}, {"distance": 13.}, {"track": 7}):
    d = Drive()
    d.advance(70, 8., lateral=args.get("lateral", 0.), track=6 if "track" in args else None)
    assert not d.advance(40, speed=2., **{"distance": 8., **args})
  d = Drive()
  d.advance(20, 8.)
  assert not d.advance(25, 8., 2.)
  d["radarTracks"].errors.radarFault = True
  assert not d.advance(40, 10.5, 2.)


def test_fused_lead_and_alert_preemption():
  d = Drive()
  d.advance(70, 8., track=6)
  assert d.advance(24, 8., 2., track=6) == [Departure.LEAD]
  d["selfdriveState"].alertSize = "small"
  assert not d.advance(1) and not d.detector.visible
  d["selfdriveState"].alertSize = "none"
  assert not d.advance(70, 8.) and not d.advance(40, 8., 2.)


@pytest.mark.parametrize("lead_enabled", [True, False])
def test_lost_lead_does_not_become_prediction(lead_enabled):
  d = Drive(DeparturePrediction=True, DepartureLead=lead_enabled)
  d.advance(70, 8.)
  assert not d.advance(80)
  d.plan(True)
  assert not d.advance(50)


@pytest.mark.parametrize("enabled", [False, True])
def test_prediction_requires_stop_and_sustained_motion(enabled):
  d = Drive(DeparturePrediction=enabled)
  d.plan(True)
  assert not d.advance(90)
  d.plan(False)
  assert not d.advance(70)
  d.plan(True)
  assert not d.advance(25)
  d.plan(False)
  assert not d.advance(10)
  d.plan(True)
  assert not d.advance(25)
  assert d.advance(30) == ([Departure.CHECK] if enabled else [])
  d.model.position.t = [0., 1., 1., 3., 4.]
  assert predicted_motion(d.model) is None
  d.model.position.t = [0., 1., 2., 3., 4.]
  d.model.velocity.x = [0., 1., 1., float("nan"), 2.]
  assert predicted_motion(d.model) is None


@pytest.mark.parametrize("interruption", ["lead", "stop"])
def test_withdraw_prediction_when_scene_changes(interruption):
  d = Drive(DeparturePrediction=True)
  d.advance(70)
  d.plan(True)
  assert d.advance(35) == [Departure.CHECK]
  assert d.detector.visible == Departure.CHECK
  if interruption == "stop":
    d.plan(False)
  d.advance(1, 8. if interruption == "lead" else None)
  assert not d.detector.visible
  d.plan(True)
  assert not d.advance(40)


def test_chime_play_once_and_preempt():
  d = Drive()
  player = DeparturePlayer(48000)
  info = d["uICustom"].userInterface
  info.departureChime, info.departureVolume = int(Departure.LEAD), 50
  player.update(d, d.now, False)
  samples = np.zeros(48000, dtype=np.float32)
  player.render(samples)
  lead = player.tones[Departure.LEAD]
  np.testing.assert_allclose(samples[:len(lead)], lead * .5)
  assert len(lead) == 2 * len(player.tones[Departure.CHECK])
  assert not np.any(samples[len(lead):])
  player.update(d, d.now, False)
  assert player.clip is None
  d.advance(1)
  player.update(d, d.now, False)
  assert player.clip is not None
  player.update(d, d.now, True)
  assert player.clip is None
  for key in ("carState", "selfdriveState", "uICustom"):
    d.advance(1, stale=key)
    player.update(d, d.now, False)
    assert player.clip is None
  d.advance(1)
  d["selfdriveState"].alertSound = "engage"
  player.update(d, d.now, False)
  assert player.clip is None
  d["selfdriveState"].alertSound = "none"
  d["carState"].gasPressed = True
  d.advance(1)
  player.update(d, d.now, False)
  assert player.clip is None


def test_preview_offroad_only(monkeypatch):
  flags = {"IsOffroad": False, "IsEngaged": False, "IsDriverViewEnabled": False}
  chunks = []

  class Stream:
    def __enter__(self):
      return self

    def __exit__(self, *args):
      pass

    def write(self, data):
      chunks.append(data)
      flags["IsOffroad"] = False

    def abort(self):
      chunks.append("abort")

  monkeypatch.setitem(sys.modules, "sounddevice", SimpleNamespace(OutputStream=lambda **kwargs: Stream()))
  monkeypatch.setitem(sys.modules, "openpilot.common.params", SimpleNamespace(Params=lambda: SimpleNamespace(get_bool=flags.get)))
  preview(50)
  assert not chunks
  flags["IsOffroad"] = True
  preview(50)
  assert len(chunks) == 2 and np.any(chunks[0]) and chunks[1] == "abort"
