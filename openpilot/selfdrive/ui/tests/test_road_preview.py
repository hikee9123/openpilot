import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from openpilot.selfdrive.ui import custom_settings
from openpilot.selfdrive.ui.onroad import cameraview, road_preview as preview
from openpilot.selfdrive.ui.onroad.preview_state import PreviewState
from openpilot.system.ui.lib.application import MouseEvent, MousePos


class TestRoadPreview(unittest.TestCase):
  def setUp(self):
    self.ui = MagicMock(started=False, ignition=False)
    self.ui.params.get_bool.return_value = True
    for module in (custom_settings, cameraview, preview):
      self.enterContext(patch.object(module, "ui_state", self.ui))
    self.app = self.enterContext(patch.object(preview, "gui_app"))
    self.device = self.enterContext(patch.object(preview, "device"))
    self.enterContext(patch.object(cameraview, "VisionIpcClient"))
    self.enterContext(patch.object(preview.rl, "get_time", return_value=10.0))
    # Exercise input and lifecycle without loading onroad textures before a window exists.
    def init_camera(view, *, preview):
      cameraview.CameraView.__init__(view, "camerad", cameraview.VisionStreamType.VISION_STREAM_NARROW_ROAD)
      view._navigation = MagicMock()

    self.enterContext(patch.object(preview.AugmentedRoadView, "__init__", init_camera))
    self.view = preview.RoadPreview()
    self.app.get_active_widget.return_value = self.view
    self.view.set_rect(preview.rl.Rectangle(0, 0, 536, 240))
    self.view.show_event()
    self.view._switch_rect = preview.rl.Rectangle(408, 7, 120, 30)
    self.app.pop_widget.side_effect = self.view.hide_event

  def touch(self, x, y, t, *, press=False, release=False):
    self.view._handle_mouse_event(MouseEvent(MousePos(x, y), 0, press, release, not release, t))

  def test_tap_closes_and_releases_camera_request(self):
    self.ui.params.put_bool.assert_called_once_with("IsRoadPreviewEnabled", True, block=True)
    self.touch(30, 200, 1, press=True)
    self.touch(32, 200, 1.1, release=True)
    self.app.pop_widget.assert_called_once()
    self.ui.params.remove.assert_called_once_with("IsRoadPreviewEnabled")

  def test_switch_does_not_close(self):
    self.touch(460, 20, 1, press=True)
    self.touch(460, 20, 1.1, release=True)
    self.assertEqual(self.view._target_stream_type, preview.WIDE)
    self.view._complete_switch()
    self.touch(460, 20, 2, press=True)
    self.touch(460, 20, 2.1, release=True)
    self.assertEqual(self.view._target_stream_type, preview.NARROW)
    self.app.pop_widget.assert_not_called()

  def test_drag_and_long_press_are_not_taps(self):
    self.touch(80, 120, 1, press=True)
    self.touch(200, 120, 1.1)
    self.touch(80, 120, 1.2, release=True)
    self.touch(30, 30, 2, press=True)
    self.touch(30, 30, 3, release=True)
    self.app.pop_widget.assert_not_called()

  def test_ignition_closes_preview_and_prevents_reopening(self):
    self.ui.ignition = True
    self.view._render(self.view.rect)
    self.app.pop_widget.assert_called_once()
    self.ui.params.remove.assert_called_once_with("IsRoadPreviewEnabled")
    preview.show_preview()
    self.app.push_widget.assert_not_called()

  def test_timeout_never_closes_a_different_widget(self):
    timeout = self.device.add_interactive_timeout_callback.call_args.args[0]
    self.app.get_active_widget.return_value = None
    timeout()
    self.app.pop_widget.assert_not_called()
    self.app.get_active_widget.return_value = self.view
    timeout()
    self.app.pop_widget.assert_called_once()


class TestPreviewState(unittest.TestCase):
  def setUp(self):
    self.clock = self.enterContext(patch("openpilot.selfdrive.ui.onroad.preview_state.time.monotonic", return_value=10.))
    self.session = PreviewState()
    self.session.start(False)
    self.face = SimpleNamespace(faceProb=0.95, faceOrientation=[0., 0.2, 0.], facePosition=[0., 0.])
    self.sample = SimpleNamespace(wheelOnRightProb=0.1, leftDriverData=self.face, rightDriverData=SimpleNamespace(faceProb=0.))
    self.sm = MagicMock()
    self.sm.__getitem__.return_value = self.sample
    self.sm.recv_time = {"driverStateV2": 10.}
    self.sm.valid = {"driverStateV2": True}

  def test_driver_requires_fresh_data_from_this_preview(self):
    self.assertIs(self.session.driver(self.sm), self.face)
    self.clock.return_value = 10.5
    self.assertIsNone(self.session.driver(self.sm))
    self.sm.recv_time["driverStateV2"] = 10.45
    self.session.start(False)
    self.assertIsNone(self.session.driver(self.sm))
    self.sm.recv_time["driverStateV2"] = 10.5
    self.sm.valid["driverStateV2"] = False
    self.assertIsNone(self.session.driver(self.sm))

  def test_right_hand_drive_and_invalid_pose(self):
    self.sample.wheelOnRightProb = 0.9
    self.assertIsNone(self.session.driver(self.sm))
    self.assertFalse(self.session.is_rhd)
    self.sample.rightDriverData = self.face
    self.assertIs(self.session.driver(self.sm), self.face)
    self.assertTrue(self.session.is_rhd)
    self.face.faceOrientation = []
    self.assertIsNone(self.session.driver(self.sm))
    self.face.faceOrientation = [0., float("nan"), 0.]
    self.assertIsNone(self.session.driver(self.sm))

  def test_model_excludes_old_drive_and_invalid_streams(self):
    self.sm.recv_time = dict.fromkeys(["modelV2", "extrinsicsCalibration", "radarState", "carState", "carOutput",
                                      "selfdriveState", "longitudinalPlan"], 10.)
    self.sm.all_checks.return_value = True
    self.assertTrue(self.session.model_ready(self.sm))
    self.sm.recv_time["modelV2"] = 9.9
    self.assertFalse(self.session.model_ready(self.sm))
    self.sm.recv_time["modelV2"] = 10.
    self.sm.all_checks.return_value = False
    self.assertFalse(self.session.model_ready(self.sm))
