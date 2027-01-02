from opendbc.car import structs as car

from opendbc.car.hyundai.values import Buttons
from opendbc.car.hyundai    import hyundaican
from opendbc.car.hyundai.custom.cruisebuttonctrl import CruiseButtonCtrl, can_raise_set_speed
from opendbc.car.hyundai.custom.gas_set5 import GasSet5
import time

import opendbc.custom.loger as trace1


class CarControllerCustom:
  def __init__(self, CP):
    self.CP = CP
    self.NC = CruiseButtonCtrl( CP)
    self.resume_cnt = 0
    self.gas_set = GasSet5()

  def _gas_set_allowed(self, CC, CS, now_ns):
    custom = CS.customCS
    try:
      cp, cruise = custom.gas_set_cp, custom.gas_set_cp_cruise
      clu, scc11, scc12 = cp.vl['CLU11'], cruise.vl['SCC11'], cruise.vl['SCC12']
      checks = ((cp, 'CLU11', 'CF_Clu_Vanz'), (cp, 'CLU11', 'CF_Clu_SPEED_UNIT'),
                (cp, 'CLU11', 'CF_Clu_CruiseSwState'), (cp, 'CLU11', 'CF_Clu_CruiseSwMain'),
                (cp, 'E_EMS11', 'CR_Vcu_AccPedDep_Pos'), (cp, 'TCS13', 'DriverOverride'),
                (cruise, 'SCC11', 'VSetDis'), (cruise, 'SCC11', 'MainMode_ACC'), (cruise, 'SCC12', 'ACCMode'))
      timestamps = [p.ts_nanos[msg][sig] for p, msg, sig in checks]
      fresh = all(t > 0 and 0 <= now_ns - t <= GasSet5.SIGNAL_TIMEOUT_NS for t in timestamps)
      speed, vset = float(clu['CF_Clu_Vanz']), float(scc11['VSetDis'])
      eligible = (fresh and custom.gas_set_5 and custom.cruise_set_mode != 0 and CC.enabled and
                  can_raise_set_speed(CS) and speed < custom.driver_max_speed_kph and
                  not self.CP.openpilotLongitudinalControl and CS.out.cruiseState.available and
                  not CS.out.brakePressed and not CS.out.regenBraking and
                  not CC.cruiseControl.cancel and not CC.cruiseControl.resume and
                  custom.sm.all_checks(['pandaStates']) and custom.controlsAllowed and
                  clu['CF_Clu_SPEED_UNIT'] == 0 and clu['CF_Clu_CruiseSwState'] == 0 and
                  clu['CF_Clu_CruiseSwMain'] == 0 and scc11['MainMode_ACC'] == 1 and scc12['ACCMode'] in (1, 2))
      return bool(eligible), speed, vset, cruise.ts_nanos['SCC11']['VSetDis']
    except (AttributeError, KeyError, TypeError, ValueError, AssertionError):
      return False, 0.0, 0.0, 0


  def create_button_messages(self, packer, can_sends, CC: car.CarControl, CS: car.CarState, frame: int):
    #custom
    if not CC.enabled:
      self.NC.reset()
      self.gas_set.inhibit()
      return
    if CS.customCS.gas_set_5 or self.gas_set.prev_gas:
      now_ns = time.monotonic_ns()
      allowed, speed, vset, scc_time = self._gas_set_allowed(CC, CS, now_ns)
      request = self.gas_set.update(gas=CS.out.gasPressed, allowed=allowed, speed=speed, vset=vset,
                                    scc_timestamp=scc_time, now_ns=now_ns)
      if CS.out.gasPressed:
        self.NC.reset()
        if request:
          counter = (int(CS.clu11['CF_Clu_AliveCnt1']) + 1) % 16
          can_sends.append(hyundaican.create_clu11(packer, counter, CS.clu11, Buttons.SET_DECEL, self.CP))
        return
    btn_signal = self.NC.update(CC, CS, frame)
    CS.customCS.button_target_kph = getattr(self.NC, 'display_target_kph', None)
    CS.customCS.button_target_following = getattr(self.NC, '_target_from_following', False)
    CS.customCS.button_target_time_ns = time.monotonic_ns()
    if btn_signal is not None:
      if not CS.customCS.acc_active and btn_signal == Buttons.SET_DECEL:
        # A looped-back automatic SET must never look like a manual preset request.
        CS.customCS.clear_max_preset()
      if CS.customCS.acc_active and not CS.out.cruiseState.standstill:
        counter = (int(CS.clu11['CF_Clu_AliveCnt1']) + 1) % 16
        can_sends.append(hyundaican.create_clu11(packer, counter, CS.clu11, btn_signal, self.CP))
      else:
        can_sends.extend([hyundaican.create_clu11(packer, self.resume_cnt, CS.clu11, btn_signal, self.CP)] * 2)
        self.resume_cnt += 1
    else:
      self.resume_cnt = 0
