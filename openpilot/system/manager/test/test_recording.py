from unittest.mock import Mock, patch

from opendbc.car.structs import car
from openpilot.system.manager.helpers import save_bootlog
from openpilot.system.manager.process_config import managed_processes


def test_recording_switch():
  cp = car.CarParams.new_message()
  params = Mock()
  params.get_bool.side_effect = lambda key: key == "IsLiveStreaming"
  for enabled in (None, True, False):
    params.get.return_value = enabled
    for name in ("loggerd", "encoderd"):
      process = managed_processes[name]
      assert process.should_run(True, params, cp) == (enabled is not False)
      assert not process.should_run(False, params, cp)
    for name in ("stream_encoderd", "uploader", "logmessaged"):
      assert managed_processes[name].should_run(True, params, cp)
    assert managed_processes["camerad"].should_run(True, params, cp)
  params.get.return_value = True
  params.get_bool.side_effect = lambda key: key == "DisableLogging"
  cp.notCar = True
  assert not managed_processes["loggerd"].should_run(True, params, cp)
  assert managed_processes["encoderd"].should_run(True, params, cp)


def test_bootlog_skipped_before_copying_params():
  with patch("openpilot.system.manager.helpers.Params") as params:
    params.return_value.get.return_value = False
    save_bootlog()
    params.return_value.get.assert_called_once_with("EnableLogging")
    params.return_value.get_param_path.assert_not_called()
