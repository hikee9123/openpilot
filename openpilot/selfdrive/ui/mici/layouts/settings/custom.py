import raylib_nb as rl

from openpilot.selfdrive.ui.layouts.settings.custom import CustomSettingsLayout
from openpilot.system.ui.widgets.nav_widget import NavWidget


class CustomSettingsMici(NavWidget):
  # 상단 가장자리에서만 뒤로 가기를 시작해 내부 스크롤과 충돌하지 않게 한다.
  BACK_TOUCH_AREA_PERCENTAGE = 0.08

  def __init__(self):
    super().__init__()
    self._settings = self._child(CustomSettingsLayout())

  def _render(self, rect):
    self._settings.render(rl.Rectangle(rect.x + 30, rect.y + 60, rect.width - 60, rect.height - 90))
