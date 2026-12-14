import pytest

from openpilot.cereal import log
from openpilot.tools.cam_sim.__main__ import options, preview_messages
from openpilot.tools.cam_sim.road_camerad import RoadFrameGenerator


@pytest.mark.parametrize("mode", ["road", "webcam"])
def test_pc_only(mode):
  env = {"CAM_SIM": mode}
  assert options(env, True) == (mode, 1928, 1208, 20)
  with pytest.raises(RuntimeError):
    options(env, False)


def test_preview_input_and_frames():
  for override in ({"CAM_SIM_FPS": "0"}, {"CAM_SIM_HEIGHT": "65"}, {"CAM_SIM": "invalid"}):
    with pytest.raises(ValueError):
      options({"CAM_SIM": "road", **override}, True)
  generator = RoadFrameGenerator(320, 180)
  frame = generator.frame(0)
  assert len(frame) == 320 * 180 * 3 // 2
  assert frame != generator.frame(1)


def test_local_ui_messages():
  def new_message(key, valid):
    event = log.Event.new_message(valid=valid)
    event.init(key)
    return event

  frames = preview_messages(new_message, 3, 2000)
  assert [m.which() for m in frames] == ["narrowRoadCameraState", "driverStateV2", "driverMonitoringState", "selfdriveState"]
  assert frames[0].narrowRoadCameraState.frameId == frames[1].driverStateV2.frameId == 3
  assert frames[0].narrowRoadCameraState.timestampSof == 2000
  assert frames[2].driverMonitoringState.visionPolicyState.faceDetected
  assert not frames[3].selfdriveState.enabled
