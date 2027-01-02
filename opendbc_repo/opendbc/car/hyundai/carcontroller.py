import numpy as np
from opendbc.can import CANPacker
from opendbc.car import Bus, DT_CTRL, make_tester_present_msg, structs
from opendbc.car.lateral import apply_driver_steer_torque_limits, common_fault_avoidance
from opendbc.car.common.conversions import Conversions as CV
from opendbc.car.hyundai import hyundaicanfd, hyundaican
from opendbc.car.hyundai.custom.cruisebuttonctrl import can_resume
from opendbc.car.hyundai.hyundaicanfd import CanBus
from opendbc.car.hyundai.values import HyundaiFlags, Buttons, CarControllerParams, CAR
from opendbc.car.interfaces import CarControllerBase

VisualAlert = structs.CarControl.HUDControl.VisualAlert
LongCtrlState = structs.CarControl.Actuators.LongControlState

# EPS faults if you apply torque while the steering angle is above 90 degrees for more than 1 second
# All slightly below EPS thresholds to avoid fault
MAX_ANGLE = 85
MAX_ANGLE_FRAMES = 89
MAX_ANGLE_CONSECUTIVE_FRAMES = 2

# On some HKG CAN and CAN FD non-CANFD_ALT_BUTTONS, the cancel button (CF_Clu_CruiseSwState / CRUISE_BUTTONS = 4) is
# a pause/resume toggle, not a dedicated cancel. Firing it mid-brake inadvertently can cause a re-enable attempt
# and triggers the "SCC Conditions Not Met" alert. Delaying the button send lets factory SCC disengage
# naturally on brake press. We send ~100 ms later if it fails to do so, or if we want to cancel for another reason.
CANCEL_BUTTON_DELAY_FRAMES = 10


def process_hud_alert(enabled, fingerprint, hud_control):
  sys_warning = (hud_control.visualAlert in (VisualAlert.steerRequired, VisualAlert.ldw))

  # initialize to no line visible
  # TODO: this is not accurate for all cars
  sys_state = 1
  if hud_control.leftLaneVisible and hud_control.rightLaneVisible or sys_warning:  # HUD alert only display when LKAS status is active
    sys_state = 3 if enabled or sys_warning else 4
  elif hud_control.leftLaneVisible:
    sys_state = 5
  elif hud_control.rightLaneVisible:
    sys_state = 6

  # initialize to no warnings
  left_lane_warning = 0
  right_lane_warning = 0
  if hud_control.leftLaneDepart:
    left_lane_warning = 1 if fingerprint in (CAR.GENESIS_G90, CAR.GENESIS_G80) else 2
  if hud_control.rightLaneDepart:
    right_lane_warning = 1 if fingerprint in (CAR.GENESIS_G90, CAR.GENESIS_G80) else 2

  return sys_warning, sys_state, left_lane_warning, right_lane_warning


class CarController(CarControllerBase):
  def __init__(self, dbc_names, CP):
    super().__init__(dbc_names, CP)
    self.CAN = CanBus(CP)
    self.params = CarControllerParams(CP)
    self.packer = CANPacker(dbc_names[Bus.pt])
    self.angle_limit_counter = 0

    self.accel_last = 0
    self.apply_torque_last = 0
    self.car_fingerprint = CP.carFingerprint
    self.last_button_frame = 0
    self.cancel_counter = 0
    self.lkas11_counter: int | None = None
    self.stock_lkas_prev = True
    self.customCC = None
    if (CP.carFingerprint == CAR.HYUNDAI_AZERA_HEV_6TH_GEN and
        any(config.safetyModel == structs.CarParams.SafetyModel.hyundaiCommunity for config in CP.safetyConfigs)):
      from opendbc.car.hyundai.custom.carcontroller import CarControllerCustom
      self.customCC = CarControllerCustom(CP)

  def update(self, CC, CS, now_nanos):
    actuators = CC.actuators
    hud_control = CC.hudControl

    # steering torque
    new_torque = int(round(actuators.torque * self.params.STEER_MAX))
    apply_torque = apply_driver_steer_torque_limits(new_torque, self.apply_torque_last, CS.out.steeringTorque, self.params)

    # >90 degree steering fault prevention
    lat_active = CC.latActive
    if self.customCC is not None and not self.CP.openpilotLongitudinalControl:
      # 상위 제어기의 해제 명령이 한 주기 늦어도 새 조향 요청을 내보내지 않는다.
      lat_active = (lat_active and CS.customCS is not None and not CS.customCS.monitor.inhibit_control and
                    CS.out.canValid and CS.out.cruiseState.available and
                    not CS.out.steerFaultTemporary and not CS.out.steerFaultPermanent)
    self.angle_limit_counter, apply_steer_req = common_fault_avoidance(abs(CS.out.steeringAngleDeg) >= MAX_ANGLE, lat_active,
                                                                       self.angle_limit_counter, MAX_ANGLE_FRAMES,
                                                                       MAX_ANGLE_CONSECUTIVE_FRAMES)

    if not lat_active:
      apply_torque = 0

    self.apply_torque_last = apply_torque

    # accel + longitudinal
    accel = float(np.clip(actuators.accel, CarControllerParams.ACCEL_MIN, CarControllerParams.ACCEL_MAX))
    stopping = actuators.longControlState == LongCtrlState.stopping
    set_speed_in_units = hud_control.setSpeed * (CV.MS_TO_KPH if CS.is_metric else CV.MS_TO_MPH)

    can_sends = []

    # *** common hyundai stuff ***

    # tester present - w/ no response (keeps relevant ECU disabled)
    if self.frame % 100 == 0 and not (self.CP.flags & HyundaiFlags.CANFD_CAMERA_SCC) and self.CP.openpilotLongitudinalControl:
      # for longitudinal control, either radar or ADAS driving ECU
      addr, bus = 0x7d0, self.CAN.ECAN if self.CP.flags & HyundaiFlags.CANFD else 0
      if self.CP.flags & HyundaiFlags.CANFD_LKA_STEER_MSG.value:
        addr, bus = 0x730, self.CAN.ECAN
      can_sends.append(make_tester_present_msg(addr, bus, suppress_response=True))

      # for blinkers
      if self.CP.flags & HyundaiFlags.CANFD_ENABLE_BLINKERS:
        can_sends.append(make_tester_present_msg(0x7b1, self.CAN.ECAN, suppress_response=True))

    # Delay the cancel button send so the brake can disengage factory SCC first.
    # Reset whenever openpilot is no longer requesting cancel.
    self.cancel_counter = self.cancel_counter + 1 if CC.cruiseControl.cancel else 0

    # *** CAN/CAN FD specific ***
    if self.CP.flags & HyundaiFlags.CANFD:
      can_sends.extend(self.create_canfd_msgs(apply_steer_req, apply_torque, set_speed_in_units, accel,
                                              stopping, hud_control, CS, CC))
    else:
      # Hold torque with induced temporary fault when cutting the actuation bit
      # FIXME: we don't use this with CAN FD?
      torque_fault = lat_active and not apply_steer_req

      can_sends.extend(self.create_can_msgs(apply_steer_req, apply_torque, torque_fault, set_speed_in_units, accel,
                                            stopping, hud_control, actuators, CS, CC))

    new_actuators = actuators.as_builder()
    new_actuators.torque = apply_torque / self.params.STEER_MAX
    new_actuators.torqueOutputCan = apply_torque
    new_actuators.accel = accel

    self.frame += 1
    return new_actuators, can_sends

  def create_can_msgs(self, apply_steer_req, apply_torque, torque_fault, set_speed_in_units, accel, stopping, hud_control, actuators, CS, CC):
    can_sends = []

    counter = self.frame
    community_scc = self.customCC is not None and not self.CP.openpilotLongitudinalControl
    stock_lkas = community_scc and not CS.out.cruiseState.available
    custom = CS.customCS if community_scc else None
    monitor = custom.monitor if custom is not None else None
    releasing = community_scc and (monitor is None or monitor.inhibit_control)
    if community_scc:
      # MAIN ON 첫 송신은 실제 차량 방향 마지막 송신을 기준으로 한다.
      # 이후에는 지연·중복된 송신 확인 메시지가 카운터를 되돌리지 않게 한다.
      if stock_lkas:
        self.lkas11_counter = None
      else:
        if self.stock_lkas_prev and monitor is not None:
          self.lkas11_counter = monitor.returned_counter if monitor.returned_counter is not None else monitor.handover_counter
        elif (monitor is not None and monitor.release_pending and monitor.returned_counter is not None and
              monitor.rejected_counter == self.lkas11_counter == CS.lkas11_counter == (monitor.returned_counter + 1) % 16):
          # 직전 송신 거절과 카메라 순번이 일치할 때만 송신 완료 기준으로 복귀한다.
          # 이전 명령은 재전송하지 않고 조향 요청이 없는 새 프레임을 만든다.
          self.lkas11_counter = monitor.returned_counter
        if self.lkas11_counter is None:
          self.lkas11_counter = CS.lkas11_counter
        if self.lkas11_counter is not None:
          counter = (self.lkas11_counter + 1) % 16
        self.lkas11_counter = counter % 16
      self.stock_lkas_prev = stock_lkas

    # IG HEV Community의 MAIN OFF에서는 Panda가 카메라 LKAS11을 그대로 전달한다.
    # 흰색 대기 표시와 소등·경고를 순정에 맡기고 호스트 대체 프레임을 만들지 않는다.
    if not stock_lkas:
      if releasing:
        apply_steer_req, apply_torque, torque_fault = False, 0, False
      enabled = CC.enabled and not releasing and not (community_scc and (CS.out.steerFaultTemporary or CS.out.steerFaultPermanent))
      sys_warning, sys_state, left_lane_warning, right_lane_warning = process_hud_alert(enabled, self.car_fingerprint, hud_control)
      can_sends.append(hyundaican.create_lkas11(self.packer, counter, self.CP, apply_torque, apply_steer_req,
                                               torque_fault, CS.lkas11, sys_warning, sys_state, enabled,
                                               hud_control.leftLaneVisible, hud_control.rightLaneVisible,
                                               left_lane_warning, right_lane_warning))

    # Button messages
    if not self.CP.openpilotLongitudinalControl:
      # A target is valid only when this control cycle actually selects one.
      if custom is not None:
        custom.button_target_kph = None
      inhibit = community_scc and (custom is None or not custom.monitor.buttons_ready or not custom.controlsAllowed or not CS.out.canValid or
                                   not CS.out.cruiseState.available or CS.out.accFaulted or not CC.enabled or CC.cruiseControl.cancel or
                                   CS.out.brakePressed or CS.out.regenBraking or CS.out.steerFaultTemporary or CS.out.steerFaultPermanent)
      if community_scc and (inhibit or CC.cruiseControl.resume):
        self.customCC.gas_set.inhibit()
      if inhibit:
        self.customCC.NC.reset()
      if self.cancel_counter > CANCEL_BUTTON_DELAY_FRAMES:
        can_sends.append(hyundaican.create_clu11(self.packer, self.frame, CS.clu11, Buttons.CANCEL, self.CP))
      elif inhibit:
        return can_sends
      elif CC.cruiseControl.resume:
        # IG HEV는 설정 모드와 무관하게 정차당 한 번만 RES를 요청한다.
        resume_ok = custom is None or (
          custom.cruise_settings_valid and not custom.scc_button_failed and
          custom.acc_active and CS.out.cruiseState.standstill and not custom.standstill_resume_sent and not CS.out.gasPressed and
          not custom.clu_Main and CS.cruise_buttons[-1] == Buttons.NONE and
          (not custom.cruise_set_mode or can_resume(CS)))
        # send resume at a max freq of 10Hz
        if resume_ok and (self.frame - self.last_button_frame) * DT_CTRL > 0.1:
          msg = hyundaican.create_clu11(self.packer, self.frame, CS.clu11, Buttons.RES_ACCEL, self.CP)
          if custom is not None:
            can_sends.append(msg)
            custom.standstill_resume_sent = True
            self.last_button_frame = self.frame
          else:
            can_sends.extend([msg] * 25)
            if (self.frame - self.last_button_frame) * DT_CTRL >= 0.15:
              self.last_button_frame = self.frame
      elif custom is not None:
        self.customCC.create_button_messages(self.packer, can_sends, CC, CS, self.frame)

    if self.frame % 2 == 0 and self.CP.openpilotLongitudinalControl:
      # TODO: unclear if this is needed
      jerk = 3.0 if actuators.longControlState == LongCtrlState.pid else 1.0
      use_fca = self.CP.flags & HyundaiFlags.USE_FCA.value
      can_sends.extend(hyundaican.create_acc_commands(self.packer, CC.enabled, accel, jerk, int(self.frame / 2),
                                                      hud_control, set_speed_in_units, stopping,
                                                      CC.cruiseControl.override, use_fca, self.CP))

    # 20 Hz LFA MFA message
    if (self.frame % 5 == 0 and self.CP.flags & HyundaiFlags.SEND_LFA.value and
        not any(cfg.safetyModel == structs.CarParams.SafetyModel.hyundaiCommunity for cfg in self.CP.safetyConfigs)):
      can_sends.append(hyundaican.create_lfahda_mfc(self.packer, CC.enabled))

    # 5 Hz ACC options
    if self.frame % 20 == 0 and self.CP.openpilotLongitudinalControl:
      can_sends.extend(hyundaican.create_acc_opt(self.packer, self.CP))

    # 2 Hz front radar options
    if self.frame % 50 == 0 and self.CP.openpilotLongitudinalControl:
      can_sends.append(hyundaican.create_frt_radar_opt(self.packer))

    return can_sends

  def create_canfd_msgs(self, apply_steer_req, apply_torque, set_speed_in_units, accel, stopping, hud_control, CS, CC):
    can_sends = []

    lka_steering = self.CP.flags & HyundaiFlags.CANFD_LKA_STEER_MSG
    lka_steering_long = lka_steering and self.CP.openpilotLongitudinalControl

    # steering control
    can_sends.extend(hyundaicanfd.create_steering_messages(self.packer, self.CP, self.CAN, CC.enabled, apply_steer_req, apply_torque))

    # prevent LFA from activating on LKA steering cars by sending "no lane lines detected" to ADAS ECU
    if self.frame % 5 == 0 and lka_steering:
      can_sends.append(hyundaicanfd.create_suppress_lfa(self.packer, self.CAN, CS.lfa_block_msg,
                                                        self.CP.flags & HyundaiFlags.CANFD_LKA_STEER_MSG_ALT))

    # LFA and HDA icons
    if self.frame % 5 == 0 and (not lka_steering or lka_steering_long):
      can_sends.append(hyundaicanfd.create_lfahda_cluster(self.packer, self.CAN, CC.enabled))

    # blinkers
    if lka_steering and self.CP.flags & HyundaiFlags.CANFD_ENABLE_BLINKERS:
      can_sends.extend(hyundaicanfd.create_spas_messages(self.packer, self.CAN, CC.leftBlinker, CC.rightBlinker))

    if self.CP.openpilotLongitudinalControl:
      if lka_steering:
        can_sends.extend(hyundaicanfd.create_adrv_messages(self.packer, self.CAN, self.frame))
      else:
        can_sends.extend(hyundaicanfd.create_fca_warning_light(self.packer, self.CAN, self.frame))
      if self.frame % 2 == 0:
        can_sends.append(hyundaicanfd.create_acc_control(self.packer, self.CAN, CC.enabled, self.accel_last, accel, stopping, CC.cruiseControl.override,
                                                         set_speed_in_units, hud_control))
        self.accel_last = accel
    else:
      # button presses
      if (self.frame - self.last_button_frame) * DT_CTRL > 0.25:
        # cruise cancel
        if CC.cruiseControl.cancel:
          # Here we send ACC message to cancel, not buttons. Don't delay
          if self.CP.flags & HyundaiFlags.CANFD_ALT_BUTTONS:
            can_sends.append(hyundaicanfd.create_acc_cancel(self.packer, self.CP, self.CAN, CS.cruise_info))
            self.last_button_frame = self.frame
          elif self.cancel_counter > CANCEL_BUTTON_DELAY_FRAMES:
            for _ in range(20):
              can_sends.append(hyundaicanfd.create_buttons(self.packer, self.CP, self.CAN, CS.buttons_counter + 1, Buttons.CANCEL))
            self.last_button_frame = self.frame

        # cruise standstill resume
        elif CC.cruiseControl.resume:
          if self.CP.flags & HyundaiFlags.CANFD_ALT_BUTTONS:
            # TODO: resume for alt button cars
            pass
          else:
            for _ in range(20):
              can_sends.append(hyundaicanfd.create_buttons(self.packer, self.CP, self.CAN, CS.buttons_counter + 1, Buttons.RES_ACCEL))
            self.last_button_frame = self.frame

    return can_sends
