import math

import pytest

from openpilot.cereal import log
from openpilot.cereal.services import SERVICE_LIST
from openpilot.selfdrive.ui.custom import DisplayFade, OffroadTimer, display_settings, fill_ui_settings, updated_settings
from openpilot.selfdrive.ui.onroad.lead_tracking import Target, classify, track_leads


def test_legacy_settings():
  settings = display_settings({"kegmanGPU": "1", "kegmanCPU": "false", "ParamBrightness": "-12",
                               "ParamPowerOff": 15, "ParamAutoEngage": 60, "DUAL_CAMERA_VIEW": 1})
  assert settings["kegmanGPS"] and not settings["kegmanCPU"] and settings["DUAL_CAMERA_VIEW"]
  assert settings["ParamBrightness"] == -12
  assert settings["PowerOffSeconds"] == 15
  assert "ParamAutoEngage" not in settings
  assert not display_settings({"kegmanGPU": True, "kegmanGPS": False})["kegmanGPS"]


def test_invalid_settings():
  defaults = display_settings(None)
  assert display_settings(["wrong"]) == defaults
  assert display_settings({"PowerOffMinutes": 1.5}) == defaults
  for value in (True, -1, 3601, 0.5, "invalid", None):
    assert display_settings({"PowerOffSeconds": value, "PowerOffMinutes": 2}) == defaults
  assert display_settings({"ParamBrightness": math.inf, "ParamAutoScreenOff": -1, "PowerOffMinutes": 10000,
                           "ShowCarTracking": "invalid", "kegman": {}, "kegmanGPU": []}) == defaults


def test_shutdown_settings_migration():
  raw = {"PowerOffMinutes": "2", "ParamPowerOff": 15, "unrelated": 42, "kegmanGPU": 1, "ParamDebug": True}
  assert display_settings(raw)["PowerOffSeconds"] == 120
  assert display_settings({"PowerOffMinutes": 60})["PowerOffSeconds"] == 3600
  assert display_settings({"PowerOffMinutes": 61})["PowerOffSeconds"] == 0
  assert display_settings({"ParamPowerOff": 61})["PowerOffSeconds"] == 0
  assert display_settings({"ParamPowerOff": "15"})["PowerOffSeconds"] == 15
  assert display_settings({**raw, "PowerOffSeconds": 0})["PowerOffSeconds"] == 0
  saved = updated_settings(raw, "kegmanGPS", False)
  assert saved == {"PowerOffSeconds": 120, "unrelated": 42, "kegmanGPS": False, "ShowDebugMessage": True}
  assert updated_settings(saved, "PowerOffSeconds", 17) == {**saved, "PowerOffSeconds": 17}
  assert updated_settings(raw, "PowerOffSeconds", 0)["PowerOffSeconds"] == 0
  assert "PowerOffSeconds" not in raw


def test_ui_message():
  assert SERVICE_LIST["uICustom"].frequency == 1
  msg = log.Event.new_message(valid=True)
  settings = display_settings({"ShowCarTracking": True, "ParamBrightness": -20, "PowerOffSeconds": 32, "kegmanGPS": 1})
  fill_ui_settings(msg.init("uICustom").userInterface, settings)
  with log.Event.from_bytes(msg.to_bytes()) as event:
    assert event.which() == "uICustom"
    info = event.uICustom.userInterface
    assert info.showCarTracking == info.kegmanGPS == 1
    assert info.brightness == -20 and info.powerOffSeconds == 32
    assert not event.uICustom._has("reserved")


def test_fade_and_wake():
  fade = DisplayFade()
  assert fade.update(0, True, True, True) == 1.
  assert fade.update(30, False, False, True) == .5
  assert fade.update(60, False, False, True) == 0.
  assert fade.update(60.5, True, False, True) == .5
  assert fade.update(60.51, True, True, True) == 1.
  assert fade.update(121, False, False, False) == .1


def test_shutdown_seconds_boundaries():
  for seconds in (1, 15, 59, 60, 61, 3600):
    timer = OffroadTimer()
    timer.update(0, seconds, ignition=True, driving=True, confirmed_offroad=False)
    parked = {"ignition": False, "driving": False, "confirmed_offroad": True}
    assert not timer.update(10, seconds, **parked)
    assert timer.duration == timer.remaining == seconds
    assert not timer.update(10 + seconds - .01, seconds, **parked)
    assert timer.remaining == 1
    assert timer.update(10 + seconds, seconds, **parked)
    assert not timer.update(11 + seconds, seconds, **parked)


def test_shutdown_only_after_drive_and_continuous_offroad():
  timer = OffroadTimer()

  def parked(now, confirmed=True):
    return timer.update(now, 120, ignition=False, driving=False, confirmed_offroad=confirmed)

  assert not parked(0) and not parked(120) and timer.remaining is None
  assert not timer.update(121, 120, ignition=True, driving=True, confirmed_offroad=False)
  assert not parked(122) and timer.remaining == 120
  assert not parked(241) and timer.remaining == 1
  assert not parked(242, False) and timer.remaining is None
  assert not parked(245) and timer.remaining == 120
  assert parked(365)
  assert not parked(500) and not timer.armed


def test_shutdown_cancellation():
  timer = OffroadTimer()
  timer.update(0, 1, ignition=True, driving=True, confirmed_offroad=False)
  timer.update(1, 1, ignition=False, driving=False, confirmed_offroad=True)
  assert not timer.update(62, 1, ignition=True, driving=False, confirmed_offroad=False)
  assert timer.remaining is None
  timer.disarm()
  assert not timer.update(200, 1, ignition=False, driving=False, confirmed_offroad=True)
  assert not timer.update(201, 0, ignition=True, driving=True, confirmed_offroad=False)
  assert not timer.armed


def make_model():
  model = log.Event.new_message().init("modelV2")
  model.velocity.x = [20.]
  model.leadsV3 = [{"x": [31.52], "y": [0.], "v": [17.], "prob": .8}]
  return model


def test_fusion_and_lane_sign():
  model = make_model()
  tracks = log.Event.new_message().init("radarTracks")
  tracks.points = [{"trackId": i, "dRel": d, "yRel": y, "vRel": -4.} for i, (d, y) in
                   enumerate([(30., 0.), (18., 3.4), (35., -3.), (16., 0.), (80., -7.)])]
  targets = track_leads(model, tracks)
  assert targets["LEFT"].track_id == 1 and targets["RIGHT"].track_id == 2
  assert targets["EGO"].source == "FUSED" and targets["EGO"].speed == -4.
  assert targets["EGO"].track_id == 0
  tracks.errors.radarFault = True
  targets = track_leads(model, tracks)
  assert list(targets) == ["EGO"]
  assert targets["EGO"].source == "CAMERA" and targets["EGO"].speed == -3.


def test_curved_lane_interpolation_and_path_fallback():
  model = make_model()
  model.laneLines = [{"x": [0., 60.], "y": [y, y + 8.]} for y in (-5., -1.7, 1.7, 5.)]
  model.laneLineProbs = [0., .8, .9, 0.]
  assert classify(model, Target(30, -4., 0, "RADAR")) == "EGO"
  assert classify(model, Target(30, 0., 0, "RADAR")) == "LEFT"
  assert classify(model, Target(30, -7., 0, "RADAR")) == "RIGHT"
  assert classify(model, Target(30, -11., 0, "RADAR")) is None
  model.laneLineProbs = []
  model.position.x, model.position.y = [0., 60.], [0., 8.]
  assert classify(model, Target(30, -4., 0, "RADAR")) == "EGO"


def test_reject_invalid_data_and_fallback_to_present_lead():
  model = make_model()
  model.leadsV3[0].x = [math.nan]
  tracks = log.Event.new_message().init("radarTracks")
  tracks.points = [{"dRel": math.inf}, {"dRel": 12., "vRel": math.nan}, {"dRel": -1.}]
  radar = log.Event.new_message().init("radarState")
  assert track_leads(model, tracks, radar) == {}
  radar.leadOne = {"dRel": 20., "present": True, "radar": True, "radarTrackId": 7}
  assert track_leads(model, tracks, radar)["EGO"].track_id == 7
  radar.leadOne.present = False
  assert not track_leads(model, tracks, radar)


def test_old_boolean_spellings_and_display_defaults():
  settings = display_settings({"kegman": "off", "ShowCarTracking": "ON", "kegmanGPU": "yes", "kegmanCPU": "no", "kegmanBattery": ""})
  assert settings["ShowCarTracking"] and settings["kegmanGPS"]
  assert not any(settings[key] for key in ("kegman", "kegmanCPU", "kegmanBattery"))
  assert settings["ParamBrightness"] == -12 and settings["ParamAutoScreenOff"] == 8
  assert not settings["PowerOffSeconds"]


def test_fallback_for_empty_lane_and_radar_faults():
  model = make_model()
  model.leadsV3 = []
  tracks = log.Event.new_message().init("radarTracks")
  radar = log.Event.new_message().init("radarState")
  radar.leadOne = {"dRel": 24., "vRel": -4., "present": True, "radar": True, "radarTrackId": 9}
  tracks.points = [{"dRel": 35., "yRel": 12., "trackId": 15}]
  assert track_leads(model, tracks, radar)["EGO"].track_id == 9
  tracks.points[0].yRel = 3.4
  assert set(track_leads(model, tracks, radar)) == {"EGO", "LEFT"}
  for key in ("canError", "radarFault", "wrongConfig", "radarUnavailableTemporary"):
    for errors in (tracks.errors, radar.radarErrors):
      setattr(errors, key, True)
      assert not track_leads(model, tracks, radar)
      assert track_leads(make_model(), tracks, radar)["EGO"].source == "CAMERA"
      setattr(errors, key, False)


def test_shutdown_waits_until_allowed():
  timer = OffroadTimer()
  timer.update(0, 1, ignition=True, driving=True, confirmed_offroad=False)
  timer.update(1, 1, ignition=False, driving=False, confirmed_offroad=True)
  assert not timer.update(61, 1, ignition=False, driving=False, confirmed_offroad=True, allow_shutdown=False)
  assert timer.armed and timer.remaining == 0
  assert timer.update(62, 1, ignition=False, driving=False, confirmed_offroad=True, allow_shutdown=True)
  assert not timer.armed


def test_road_frame_expires_even_when_client_is_connected():
  from unittest.mock import Mock
  from openpilot.selfdrive.ui.onroad.road_feed import RoadFeed

  feed = RoadFeed()
  client = Mock(frame_id=5, timestamp_sof=100, num_buffers=4)
  client.is_connected.return_value = True
  frame = object()
  client.recv.return_value = frame
  assert feed.poll(client, 1.) is frame
  assert feed.updated
  client.recv.return_value = None
  assert feed.poll(client, 1.1) is frame
  assert not feed.updated
  assert feed.poll(client, 1.26) is None
  client.recv.return_value = frame
  assert feed.poll(client, 1.5) is None
  assert not feed.updated
  client.frame_id += 1
  assert feed.poll(client, 1.6) is frame
  assert feed.updated
  client.is_connected.return_value = False
  client.connect.return_value = False
  assert feed.poll(client, 1.61) is None
  client.recv.assert_called_with(timeout_ms=0)


def test_gps_independent_altitude_and_accuracy():
  from openpilot.selfdrive.ui.custom import gps_values

  gps = log.Event.new_message().init("gpsLocation")
  gps.hasFix, gps.verticalAccuracy, gps.altitude = True, 2.3, 40.
  assert gps_values(gps) == (None, 40.)
  gps.horizontalAccuracy, gps.altitude = 1.5, math.nan
  assert gps_values(gps) == (1.5, None)
  gps.hasFix = False
  assert gps_values(gps) == (None, None)


def test_legacy_full_event_decode():
  # An update_11.1_test1 Event with both old struct pointers populated and UI fields numbered 1..17.
  payload = bytes.fromhex("""
    0000000011000000000000000200010000000000000000006c000000000000000000000000000300
    080000000300000018000000050000000c0000000200000008000000000000000000000000000000
    00000000000000000800000000000000000000000000000001000200030004000500060007000800
    09000a000b000c000d000e000f0010001100000000000000
  """)
  with log.Event.from_bytes(payload) as event:
    full = event.to_dict()["uICustom"]
    assert full["reserved"] == {}
    assert full["userInterface"]["cmdIdx"] == 1
    assert full["userInterface"]["kegmanGPULoad"] == 17


@pytest.mark.parametrize("harness", [log.PandaState.HarnessStatus.normal, log.PandaState.HarnessStatus.flipped,
                                     log.PandaState.HarnessStatus.notConnected])
def test_model_work_requires_current_panda_and_ignition_off(harness):
  from types import SimpleNamespace
  from openpilot.selfdrive.ui.custom import harness_connected, model_offroad

  class Messages(dict):
    alive = {"pandaStates": True, "deviceState": True}
    valid = alive.copy()
    recv_time = {"pandaStates": 9.95, "deviceState": 9.5}

  panda = SimpleNamespace(pandaType=log.PandaState.PandaType.tres, harnessStatus=harness, ignitionLine=False, ignitionCan=False)
  sm = Messages(deviceState=SimpleNamespace(started=False), pandaStates=[panda])
  assert model_offroad(sm, 10.)
  assert harness_connected(sm) == (harness != log.PandaState.HarnessStatus.notConnected)
  for signal in ("pandaStates", "deviceState"):
    for field in (sm.alive, sm.valid, sm.recv_time):
      prev = field[signal]
      field[signal] = False
      assert not model_offroad(sm, 10.)
      field[signal] = prev
    prev = sm.recv_time[signal]
    for stamp in (7., 10.1):
      sm.recv_time[signal] = stamp
      assert not model_offroad(sm, 10.)
    sm.recv_time[signal] = prev
  for key, value in (("ignitionLine", True), ("ignitionCan", True), ("pandaType", log.PandaState.PandaType.unknown)):
    prev = getattr(panda, key)
    setattr(panda, key, value)
    assert not model_offroad(sm, 10.)
    setattr(panda, key, prev)
  assert not model_offroad(sm, 11.1)
  sm["deviceState"].started = True
  assert not model_offroad(sm, 10.)
  sm["deviceState"].started = False
  sm["carState"] = SimpleNamespace(vEgo=4.)
  sm.alive["carState"] = sm.valid["carState"] = True
  assert not model_offroad(sm, 10.)
  sm["carState"].vEgo = 0.
  assert model_offroad(sm, 10.)
  sm["pandaStates"].append(SimpleNamespace(pandaType=panda.pandaType, ignitionCan=True, ignitionLine=False))
  assert not model_offroad(sm, 10.)
  sm["pandaStates"].clear()
  assert not model_offroad(sm, 10.)
  assert not harness_connected(sm)


def test_shutdown_guard():
  from types import SimpleNamespace
  from openpilot.selfdrive.ui.custom import shutdown_allowed

  values = {"IsOffroad": True}
  params = SimpleNamespace(get_bool=lambda k: bool(values.get(k)), get=values.get)
  assert not shutdown_allowed(params)
  values["DisableUpdates"] = True
  assert shutdown_allowed(params)
  for state in ("checking...", "downloading...", "finalizing update...", "unknown"):
    values["UpdaterState"] = state
    assert not shutdown_allowed(params)
  values["UpdaterState"] = "idle"
  assert shutdown_allowed(params)
  assert not shutdown_allowed(params, compiling=True)
  values["CustomModelCompileStatus"] = "running"  # a stale disk flag cannot inhibit shutdown
  assert shutdown_allowed(params)
  for key in ("IsEngaged", "DisablePowerDown"):
    values[key] = True
    assert not shutdown_allowed(params)
    values[key] = False
  values["IsOffroad"] = False
  assert not shutdown_allowed(params)


def test_brightness_scale_and_fade_curve():
  from openpilot.selfdrive.ui.custom import adjusted_brightness, idle_brightness

  assert math.isclose(adjusted_brightness(100, -12), 40)
  assert math.isclose(adjusted_brightness(50, -12), 20)
  assert adjusted_brightness(100, -20) == 20
  assert adjusted_brightness(95, 5) == 100
  assert idle_brightness(50, 0, -1) == 50
  assert idle_brightness(50, 80, 3) == 50
  assert math.isclose(idle_brightness(50, 80, 2), 15)
  assert idle_brightness(50, 80, 0) == 5
  fade = DisplayFade()
  fade.update(0, True, False, True)
  assert fade.update(15, False, False, True) == .84375
  assert .84375 < fade.update(15.25, True, False, True) < 1.
  assert fade.update(16, True, False, True) == 1.


def test_missing_model_velocity_uses_current_car_speed():
  model = make_model()
  model.velocity.x = []
  assert not track_leads(model)
  assert track_leads(model, ego_speed=14.)["EGO"].speed == 3.


def test_home_cancel_lasts_until_next_trip():
  timer = OffroadTimer()
  timer.update(0, 1, ignition=True, driving=True, confirmed_offroad=False)
  timer.cancel()
  timer.update(1, 1, ignition=True, driving=True, confirmed_offroad=False)
  assert not timer.armed
  timer.update(2, 1, ignition=False, driving=False, confirmed_offroad=True)
  assert timer.remaining is None
  timer.update(3, 1, ignition=True, driving=True, confirmed_offroad=False)
  assert timer.armed


def test_order_and_identity_of_fallback_leads():
  model = make_model()
  model.leadsV3 = []
  tracks = log.Event.new_message().init("radarTracks")
  radar = log.Event.new_message().init("radarState")
  far = {"present": True, "radar": True, "dRel": 35., "radarTrackId": 5}
  near = {"present": True, "radar": True, "dRel": 8., "radarTrackId": 6}
  for first, second in ((far, near), (near, far)):
    radar.leadOne, radar.leadTwo = first, second
    assert track_leads(model, tracks, radar)["EGO"].distance == 8
  radar.leadOne, radar.leadTwo = near, far
  radar.leadTwo.modelProb = .8
  assert track_leads(model, tracks, radar)["EGO"].source == "FUSED"
  radar.leadTwo.yRel = 3.4
  radar.leadTwo.radarTrackId = 6
  assert list(track_leads(model, tracks, radar)) == ["LEFT"]
  tracks.points = [{"dRel": 8., "trackId": 6}]
  assert list(track_leads(model, tracks, radar)) == ["EGO"]
  radar.leadTwo.radarTrackId = 7
  assert set(track_leads(model, tracks, radar)) == {"EGO", "LEFT"}
  radar.leadOne = {"present": True, "radar": False, "dRel": 30., "radarTrackId": -1, "yRel": -3.4}
  radar.leadTwo.radar = False
  radar.leadTwo.radarTrackId = -1
  assert set(track_leads(model, tracks, radar)) == {"EGO", "LEFT", "RIGHT"}


def test_vehicle_display_age_and_session():
  from openpilot.selfdrive.ui.custom import display_is_current

  assert display_is_current(12., 10., 11.97, 11_950_000_000)
  assert not display_is_current(12., 10., 11.99, 7_000_000_000)
  assert not display_is_current(12., 11.95, 11.99, 11_900_000_000)
  assert not display_is_current(12., 10., 11.99, 12_010_000_000)
  assert not display_is_current(12., 10., 11.6, 11_590_000_000)
  assert not display_is_current(12., 10., 11.99, 11_650_000_000)


def test_dashboard_gear_and_scc_states():
  from opendbc.car.structs import car
  from openpilot.selfdrive.ui.custom import display_gear, scc_status

  state = car.CarState.new_message()
  assert display_gear(None, 3) == display_gear(state, 3) == "--"
  for gear, expected in (("park", "P"), ("reverse", "R"), ("neutral", "N"), ("drive", "G3"), ("sport", "G3")):
    state.gearShifter = gear
    assert display_gear(state, 3) == expected
  state.gearShifter = "drive"
  assert display_gear(state, -1) == "D"
  assert scc_status(None) is None
  assert scc_status(state) == "OFF"
  state.cruiseState.available = True
  assert scc_status(state) == "READY"
  state.cruiseState.enabled = True
  assert scc_status(state) == "ACTIVE"
  state.cruiseState.nonAdaptive = True
  assert scc_status(state) == "OFF"


def test_projection_requires_current_camera_calibration():
  from openpilot.selfdrive.ui.onroad.road_feed import projection_ready

  c = log.Event.new_message().init("extrinsicsCalibration")
  c.rpyCalib = [0., 0., 0.]
  assert not projection_ready(c, False)
  c.calStatus = "calibrated"
  assert projection_ready(c, False)
  assert not projection_ready(c, True)
  c.wideFromDeviceEuler = [0., 0., 0.]
  assert projection_ready(c, True)
  c.wideFromDeviceEuler = [math.nan, 0., 0.]
  assert not projection_ready(c, True)
  assert projection_ready(c, False)
  c.rpyCalib = [math.inf, 0., 0.]
  assert not projection_ready(c, False)
  assert not projection_ready(None, False)


def test_shutdown_trip_boundaries():
  running = {"ignition": True, "driving": True, "confirmed_offroad": False}
  parked = {"ignition": False, "driving": False, "confirmed_offroad": True}
  timer = OffroadTimer()
  timer.update(0, 15, **running)
  timer.cancel()
  timer.update(1, 15, **{**parked, "confirmed_offroad": False})
  timer.update(2, 15, **running)
  assert not timer.armed
  timer.update(3, 15, **parked)
  timer.update(4, 15, **running)
  timer.update(5, 15, **parked)
  assert timer.remaining == 15
  timer.update(6, 15, **{**running, "driving": False})
  timer.update(7, 15, **parked)
  assert not timer.armed and timer.remaining is None
  assert not timer.update(22, 15, **parked)
  timer.update(23, 15, **running)
  timer.update(24, 15, **parked)
  timer.cancel()
  timer.update(25, 15, **running)
  assert timer.armed


def test_incompatible_observations_are_not_fused():
  model = make_model()
  model.laneLines = [{"x": [0., 80.], "y": [y, y]} for y in (-5.1, -1.7, 1.7, 5.1)]
  model.laneLineProbs = [.95] * 4
  tracks = log.Event.new_message().init("radarTracks")
  tracks.points = [{"dRel": 30., "yRel": 0., "vRel": -20., "trackId": 7}]
  assert track_leads(model, tracks)["EGO"].source == "CAMERA"
  model.leadsV3[0].y = [1.55]
  tracks.points[0].yRel = -2.8
  tracks.points[0].vRel = -3.
  result = track_leads(model, tracks)
  assert result["EGO"].source == "CAMERA" and result["RIGHT"].source == "RADAR"


def test_duplicate_after_clear_and_reconnect():
  from unittest.mock import Mock
  from openpilot.selfdrive.ui.onroad.road_feed import RoadFeed

  feed = RoadFeed()
  client = Mock(frame_id=10, timestamp_sof=100, num_buffers=4)
  assert feed.poll(client, 0.) is not None
  feed.clear()
  assert feed.poll(client, 1.) is None
  client.frame_id, client.timestamp_sof = 9, 90
  assert feed.poll(client, 1.1) is None
  client.frame_id, client.timestamp_sof = 0, 110
  assert feed.poll(client, 1.2) is not None


def test_camera_fallback_and_recovery():
  from openpilot.selfdrive.ui.onroad.road_feed import prefer_wide, select_wide

  frame = object()
  assert select_wide(None, frame, False)
  assert not select_wide(frame, None, True)
  assert not select_wide(frame, frame, False)
  assert select_wide(frame, frame, True)
  assert not select_wide(None, None, True)
  assert prefer_wide(True, 4., False)
  assert prefer_wide(True, 8., True)
  assert not prefer_wide(True, 8., False)
  assert not prefer_wide(True, 11., True)
  assert not prefer_wide(False, 4., True)


def test_hold_adjustment_and_distance_origin():
  from openpilot.selfdrive.ui.custom import shutdown_step
  from openpilot.selfdrive.ui.onroad.lead_tracking import model_distance

  assert [shutdown_step(s) for s in (0, .99, 1, 2.99, 3, 4.99, 5, 10)] == [1, 1, 5, 5, 10, 10, 60, 60]
  model = make_model()
  estimate = model_distance(model.leadsV3[0].x[0])
  assert math.isclose(estimate, 30., abs_tol=.001) and estimate == track_leads(model)["EGO"].distance


def test_qcom_dilution_is_not_distance():
  from openpilot.selfdrive.ui.custom import gps_values, gps_vdop

  gps = log.Event.new_message().init("gpsLocation")
  gps.hasFix, gps.source, gps.verticalAccuracy, gps.altitude = True, "qcomdiag", 1.5, 25.
  assert gps_vdop(gps) == 1.5 and gps_values(gps) == (None, 25.)
  gps.source = "ublox"
  assert gps_vdop(gps) is None
  gps.source = "qcomdiag"
  for invalid in (0, 500, math.nan):
    gps.verticalAccuracy = invalid
    assert gps_vdop(gps) is None


def test_audio_indicator_needs_current_recorders():
  from openpilot.selfdrive.ui.custom import recording_active

  class FakeSM(dict):
    valid = {"managerState": True}
    alive = {"managerState": True}
    recv_frame = {"managerState": 4}

  manager = log.Event.new_message().init("managerState")
  sm = FakeSM(managerState=manager)
  manager.processes = [{"name": name, "running": True, "shouldBeRunning": True} for name in ("loggerd", "micd")]
  assert recording_active(sm, 3)
  assert not recording_active(sm, 4)
  manager.processes[0].running = False
  assert not recording_active(sm, 3)
  manager.processes[0].running = True
  manager.processes[1].shouldBeRunning = False
  assert not recording_active(sm, 3)


def test_community_hud():
  from opendbc.car.structs import car
  from openpilot.selfdrive.ui.onroad.community import community_lines
  out = car.CarOutput()
  status = out.community
  assert not community_lines(status, str)
  status.selectedGap = 3
  status.state = "unsupported"
  assert len(community_lines(status, str)) == 1
  status.state = "reducing"
  status.actualGap = 3
  status.driverKph, status.actualKph, status.targetKph, status.pendingKph = 90, 85, 78, 84
  status.source = "curve"
  lines = community_lines(status, str)
  assert len(lines) == 3
  assert all(str(n) in " ".join(lines) for n in (90, 85, 78, 84))
  assert "3/3" in lines[0]
  status.state = "timeout"
  assert community_lines(status, str)[0] != lines[0]


def test_last_vehicle_support():
  from opendbc.car.hyundai.interface import CarInterface
  from opendbc.car.hyundai.values import CAR
  from openpilot.selfdrive.ui.onroad.community import last_vehicle_supported
  assert last_vehicle_supported(None) is None
  cp = CarInterface.get_non_essential_params(CAR.HYUNDAI_SONATA)
  before = cp.safetyConfigs[0].safetyModel
  assert last_vehicle_supported(cp.as_reader())
  assert cp.safetyConfigs[0].safetyModel == before
  assert not last_vehicle_supported(CarInterface.get_non_essential_params(CAR.HYUNDAI_IONIQ_5).as_reader())


def test_scc_set_proposal_hud():
  from opendbc.car.structs import car
  from openpilot.selfdrive.ui.onroad.community import community_lines
  status = car.CarOutput().community
  status.selectedGap = status.actualGap = 4
  status.driverKph = status.actualKph = 80
  status.suggestedKph = 85
  status.state = "holding"
  prompt = community_lines(status, str)
  assert "SET" in prompt[-1] and "85" in prompt[-1] and "80" in prompt[1]
  status.state = "confirming"
  waiting = community_lines(status, str)
  assert "85" in waiting[-1] and waiting != prompt
  status.suggestedKph = 0
  status.state = "holding"
  assert "85" not in " ".join(community_lines(status, str))
