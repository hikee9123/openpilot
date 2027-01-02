import unittest
from types import SimpleNamespace
from unittest.mock import patch

from openpilot.selfdrive.ui.mici.onroad import hud_renderer as mici
from openpilot.selfdrive.ui.onroad import hud_renderer as tici


class TestPreviewMax(unittest.TestCase):
  def setUp(self):
    # Skip GPU resources and the Mici shadow buffer, but exercise both HUD renderers.
    for module in (tici, mici):
      app = self.enterContext(patch.object(module, "gui_app"))
      app.target_fps = 60
      self.enterContext(patch.object(module, "ui_state"))
    self.enterContext(patch.object(mici, "TorqueBar"))
    self.enterContext(patch.object(mici, "glow_highlight_texture"))
    self.enterContext(patch.object(mici, "StatusFade")).return_value.weight.return_value = 0
    self.enterContext(patch.object(mici.rl, "get_time", return_value=10.0))
    self.enterContext(patch.object(tici, "measure_text_cached", return_value=SimpleNamespace(x=50)))
    self.enterContext(patch.object(tici.rl, "draw_rectangle_rounded"))
    self.enterContext(patch.object(tici.rl, "draw_rectangle_rounded_lines_ex"))
    self.tici_text = self.enterContext(patch.object(tici.rl, "draw_text_ex"))
    self.mici_text = self.enterContext(patch.object(mici, "_draw_text"))

  def test_preview_max_respects_units_without_setting_cruise(self):
    for module, draw in ((tici, self.tici_text), (mici, self.mici_text)):
      hud = module.HudRenderer(preview=True)
      for metric, expected in ((True, "100"), (False, "62")):
        with self.subTest(renderer=module.__name__, metric=metric):
          draw.reset_mock()
          module.ui_state.is_metric = metric
          hud._update_state()
          hud._draw_set_speed(module.rl.Rectangle(0, 0, 464, 240))
          self.assertIn(expected, [c.args[1] for c in draw.call_args_list])
          self.assertFalse(hud.is_cruise_set)
          self.assertEqual(hud.speed, 0)
          module.ui_state.sm.__getitem__.assert_not_called()

  def test_onroad_uses_cluster_speed(self):
    for module, draw in ((tici, self.tici_text), (mici, self.mici_text)):
      with self.subTest(renderer=module.__name__):
        module.ui_state.is_metric = True
        car = SimpleNamespace(vCruiseCluster=83, vEgoCluster=20, cruiseState=SimpleNamespace(available=True),
                              carSCustom=SimpleNamespace(supportedCars=["IG"], buttonTargetValid=True, buttonTargetKph=55))
        module.ui_state.sm.__getitem__.side_effect = {"carState": car, "selfdriveState": SimpleNamespace(personality="standard", enabled=True)}.__getitem__
        module.ui_state.sm.all_checks.return_value = True
        hud = module.HudRenderer()
        hud._update_state()
        with patch.object(module.rl, "get_time", return_value=20.0):
          hud._draw_set_speed(module.rl.Rectangle(0, 0, 464, 240))
        self.assertIn("83", [c.args[1] for c in draw.call_args_list])
        self.assertNotIn("55", [c.args[1] for c in draw.call_args_list])
        module.ui_state.sm.all_checks.return_value = False
        hud._update_state()
        self.assertFalse(hud.is_cruise_set)
        module.ui_state.sm.all_checks.return_value = True
        car.vCruiseCluster = 255
        hud._update_state()
        self.assertFalse(hud.is_cruise_set)
