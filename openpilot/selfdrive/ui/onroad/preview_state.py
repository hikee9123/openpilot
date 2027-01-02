import math
import time

from openpilot.common.constants import CV


def preview_max_text(is_metric: bool) -> str:
  """Display a sample set speed without changing the HUD's cruise state."""
  sample_kph = 100
  return str(sample_kph if is_metric else round(sample_kph * CV.KPH_TO_MPH))


class PreviewState:
  """Read-only data for one preview. Ignore messages from a previous drive."""
  def __init__(self):
    self.opened = math.inf
    self.is_rhd = False

  def start(self, is_rhd: bool):
    self.opened = time.monotonic()
    self.is_rhd = is_rhd

  def driver(self, sm):
    received = sm.recv_time["driverStateV2"]
    if received < self.opened or not 0 <= time.monotonic() - received < 0.5 or not sm.valid["driverStateV2"]:
      return None
    state = sm["driverStateV2"]
    if not 0.0 <= state.wheelOnRightProb <= 1.0:
      return None
    is_rhd = state.wheelOnRightProb > 0.5
    data = state.rightDriverData if is_rhd else state.leftDriverData
    if not 0.7 < data.faceProb <= 1.0 or len(data.faceOrientation) != 3 or len(data.facePosition) != 2:
      return None
    if not all(math.isfinite(v) for v in (*data.faceOrientation, *data.facePosition)):
      return None
    self.is_rhd = is_rhd
    return data

  def model_ready(self, sm) -> bool:
    # The preview does not start modeld. Only draw the model with a complete live input set.
    services = ["modelV2", "extrinsicsCalibration", "radarState", "carState", "carOutput", "selfdriveState", "longitudinalPlan"]
    return all(sm.recv_time[s] >= self.opened for s in services) and sm.all_checks(services)
