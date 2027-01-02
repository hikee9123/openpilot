import unittest
from types import SimpleNamespace
from unittest.mock import patch

from openpilot.selfdrive.ui.custom_params import parse_custom_settings
from openpilot.selfdrive.ui.onroad import custom_vehicle_info as panel
from openpilot.system.ui.lib.application import gui_app


class TestVehicleInfo(unittest.TestCase):
  def setUp(self):
    self.ui = self.enterContext(patch.object(panel, "ui_state"))
    self.ui.custom_settings = parse_custom_settings('{"ShowLeadDistance":1,"ShowCruiseGap":1,"tpms":1}')
    data = SimpleNamespace(supportedCars=["IG"], leadDistance=42., gapSet=3, breakPos=0.,
                           buttonTargetValid=True, buttonTargetKph=75., tpms=SimpleNamespace(fl=36., fr=37., rl=33., rr=34.))
    device = SimpleNamespace(cpuUsagePercent=[10, 30], memoryUsagePercent=55)
    self.ui.sm.__getitem__.side_effect = {"carState": SimpleNamespace(carSCustom=data), "deviceState": device}.__getitem__
    self.ui.sm.all_checks.return_value = True
    self.ui.received_since_started.return_value = True
    self.ui.engaged = self.ui.is_metric = True
    self.enterContext(patch.object(panel, "tr", lambda text: text))
    self.labels = self.enterContext(patch.object(panel, "gui_label"))
    self.draw = self.enterContext(patch.object(panel, "rl", Rectangle=panel.rl.Rectangle, Vector2=panel.rl.Vector2))
    self.enterContext(patch.object(gui_app, "texture", side_effect=lambda path, w, h: SimpleNamespace(width=w, height=h)))

  def test_distance_emphasis_and_wheel_positions(self):
    panel.CustomVehicleInfo()._render(panel.rl.Rectangle(30, 30, 2100, 1020))
    items = {c.args[1]: c.args for c in self.labels.call_args_list}
    self.assertIn("42", items)
    self.assertGreater(items["42"][2], items["m"][2])
    self.assertLess(items["36"][0].x, items["37"][0].x)
    self.assertLess(items["33"][0].x, items["34"][0].x)
    self.assertLess(items["36"][0].y, items["33"][0].y)
    self.assertLess(items["37"][0].y, items["34"][0].y)
    self.assertLess(items["Level 3"][0].y, items["36"][0].y)

  def test_car_icon_fits_between_tire_readings(self):
    for width, height in ((398, 184), (120, 60), (141, 42)):
      with self.subTest(width=width, height=height):
        self.labels.reset_mock()
        self.draw.reset_mock()
        area = panel.rl.Rectangle(17, 23, width, height)
        panel.CustomVehicleInfo._draw_tires(area, ("36", "37", "33", "34"))
        labels = {c.args[1]: c.args[0] for c in self.labels.call_args_list}
        self.draw.draw_texture_ex.assert_called_once()
        icon, pos, _, scale, _ = self.draw.draw_texture_ex.call_args.args
        self.assertAlmostEqual(pos.x + icon.width * scale / 2, area.x + width / 2, delta=0.5)
        self.assertGreater(pos.x, labels["36"].x + labels["36"].width)
        self.assertLess(pos.x + icon.width * scale, labels["37"].x)
        self.assertGreaterEqual(pos.y, labels["36"].y)
        self.assertLessEqual(pos.y + icon.height * scale, area.y + height)
        self.assertLess(pos.y, labels["36"].y + labels["36"].height / 2)
        self.assertGreater(pos.y + icon.height * scale, labels["33"].y + labels["33"].height / 2)

  def test_compact_panel_clears_status_dot_and_preview_hint(self):
    self.ui.custom_settings.update(ShowVehicleDiagnostics=1, ShowSystemInfo=1, ParamCruiseMode=1)
    for preview in (False, True):
      self.labels.reset_mock()
      panel.CustomVehicleInfo(preview=preview)._render(panel.rl.Rectangle(72, 0, 464, 240))
      rect = self.draw.draw_rectangle_rounded.call_args_list[-1].args[0]
      self.assertGreater(rect.x, 304)
      self.assertLessEqual(rect.x + rect.width, 536 - (8 if preview else 42))
      self.assertLessEqual(rect.y + rect.height, 211 if preview else 220)
      texts = [c.args[1] for c in self.labels.call_args_list]
      self.assertIn("CPU 20%  MEM 55%", texts)
      if preview:
        self.assertNotIn("42", texts)
        self.assertNotIn("36", texts)
        self.assertGreaterEqual(rect.y, 90)
      else:
        self.assertNotIn("75 km/h", texts)

  def test_button_target_is_hidden_while_distance_stays_visible(self):
    self.ui.custom_settings["ParamCruiseMode"] = 1
    panel_view = panel.CustomVehicleInfo()
    rect = panel.rl.Rectangle(72, 0, 464, 240)
    positions = []
    for enabled in (True, False):
      self.ui.engaged = enabled
      self.labels.reset_mock()
      panel_view._render(rect)
      labels = {c.args[1]: c.args[0] for c in self.labels.call_args_list}
      self.assertNotIn("75 km/h", labels)
      self.assertNotIn("Target", labels)
      positions.append((labels["Lead"].x, labels["Lead"].y))
    self.assertEqual(positions[0], positions[1])

  def test_stale_car_hides_panel(self):
    self.ui.sm.all_checks.return_value = False
    panel.CustomVehicleInfo()._render(panel.rl.Rectangle(72, 0, 464, 240))
    self.labels.assert_not_called()
    self.draw.draw_rectangle_rounded.assert_not_called()
