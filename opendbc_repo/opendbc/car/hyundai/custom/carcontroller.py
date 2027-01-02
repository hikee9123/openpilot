import time

from opendbc.car import structs
from opendbc.car.hyundai import hyundaican
from opendbc.car.hyundai.custom.cruisebuttonctrl import CruiseButtonCtrl


class CarControllerCustom:
  def __init__(self, CP):
    self.CP = CP
    self.NC = CruiseButtonCtrl(CP)
    self.resume_cnt = 0

  def create_button_messages(self, packer, can_sends, CC: structs.CarControl, CS, frame: int):
    if not CC.enabled or CC.cruiseControl.cancel or not CS.customCS.cruise_set_mode:
      self.NC.reset()
      self.resume_cnt = 0
      return
    btn_signal = self.NC.update(CC, CS, frame)
    CS.customCS.button_target_kph = self.NC.display_target_kph
    CS.customCS.button_target_following = self.NC.target_from_following
    CS.customCS.button_target_time_ns = time.monotonic_ns()
    if btn_signal is not None:
      can_sends.append(hyundaican.create_clu11(packer, self.resume_cnt, CS.clu11, btn_signal, self.CP))
      self.resume_cnt += 1
    else:
      self.resume_cnt = 0
