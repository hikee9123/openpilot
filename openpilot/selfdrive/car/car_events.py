from openpilot.cereal import log
from opendbc.car.structs import car
from opendbc.car import DT_CTRL, structs
from opendbc.car.car_helpers import interfaces
from opendbc.car.hyundai.community import main_steering_enabled
from opendbc.car.hyundai.values import HyundaiSafetyFlags
from opendbc.car.interfaces import MAX_CTRL_SPEED
from opendbc.car.toyota.values import ToyotaFlags

from openpilot.selfdrive.selfdrived.events import Events

ButtonType = structs.CarState.ButtonEvent.Type
GearShifter = structs.CarState.GearShifter
EventName = log.OnroadEvent.EventName
NetworkLocation = structs.CarParams.NetworkLocation


class MainSteering:
  """One physical MAIN press followed by an OFF -> ON transition, independent of stock ACC."""
  def __init__(self, gap_resume: bool):
    self.cooldown = int(5 / DT_CTRL)
    self.pending = 0
    self.active = False
    self.gap_resume = gap_resume
    self.session = False
    self.gap_frames = 0

  def _gap_released(self, CS):
    # Count a single new press until release. Panda independently times the physical switch.
    if (CS.gasPressed or CS.standstill or CS.lowSpeedAlert or CS.steerFaultTemporary or CS.steerFaultPermanent or
        CS.espActive or CS.espDisabled or CS.stockAeb or CS.stockFcw or CS.cruiseState.nonAdaptive or
        any(b.type != ButtonType.gapAdjustCruise for b in CS.buttonEvents) or len(CS.buttonEvents) > 1):
      self.gap_frames = 0
    elif CS.buttonEvents:
      held = self.gap_frames
      self.gap_frames = 1 if CS.buttonEvents[0].pressed and not held else 0
      return not CS.buttonEvents[0].pressed and int(1 / DT_CTRL) <= held < int(3 / DT_CTRL)
    elif self.gap_frames:
      self.gap_frames = min(self.gap_frames + 1, int(3 / DT_CTRL))
    return False

  def update(self, CS, prev, enabled):
    if not CS.cruiseState.available:
      self.session = False
    elif self.active and enabled:
      self.session = True
    if (not CS.canValid or CS.parkingBrake or CS.doorOpen or CS.seatbeltUnlatched or CS.gearShifter != GearShifter.drive):
      self.cooldown = int(5 / DT_CTRL)
      self.session = False
    cancel = any(b.type == ButtonType.cancel and b.pressed for b in CS.buttonEvents)
    if (self.cooldown or cancel or CS.brakePressed or CS.regenBraking or CS.accFaulted or
        CS.cruiseState.enabled or prev.cruiseState.enabled or not prev.canValid):
      self.cooldown = max(0, self.cooldown - 1)
      self.active = False
      self.pending = 0
      self.gap_frames = 0
      return False

    if not prev.cruiseState.available and any(b.type == ButtonType.mainCruise and b.pressed for b in CS.buttonEvents):
      self.pending = int(0.16 / DT_CTRL)
    engage = CS.cruiseState.available and not prev.cruiseState.available and self.pending > 0 and not CS.blockPcmEnable
    self.pending = 0 if CS.cruiseState.available else max(0, self.pending - 1)
    if self.gap_resume and self.session and prev.cruiseState.available and not enabled and not self.active:
      engage = self._gap_released(CS)
    else:
      self.gap_frames = 0
    self.active = engage or (self.active and CS.cruiseState.available)
    return engage


class CarEvents:
  def __init__(self, CP: structs.CarParams):
    self.CP = CP
    self.main_steering = None
    if main_steering_enabled(CP):
      self.main_steering = MainSteering(bool(CP.safetyConfigs[0].safetyParam & HyundaiSafetyFlags.COMMUNITY_GAP_RESUME))

    self.steering_unpressed = 0
    self.low_speed_alert = False
    self.no_steer_warning = False
    self.silent_steer_warning = True

  def update(self, CS: car.CarState, CS_prev: car.CarState, CC: car.CarControl):
    if self.CP.brand in ('body', 'mock'):
      return Events()

    events = self.create_common_events(CS, CS_prev, CC.enabled)

    if self.CP.brand == 'chrysler':
      # Low speed steer alert hysteresis logic
      if self.CP.minSteerSpeed > 0. and CS.vEgo < (self.CP.minSteerSpeed + 0.5):
        self.low_speed_alert = True
      elif CS.vEgo > (self.CP.minSteerSpeed + 1.):
        self.low_speed_alert = False
      if self.low_speed_alert:
        events.add(EventName.belowSteerSpeed)

    elif self.CP.brand == 'honda':
      if self.CP.pcmCruise and CS.vEgo < self.CP.minEnableSpeed:
        events.add(EventName.belowEngageSpeed)

      if self.CP.pcmCruise:
        # we engage when pcm is active (rising edge)
        if CS.cruiseState.enabled and not CS_prev.cruiseState.enabled:
          events.add(EventName.pcmEnable)
        elif not CS.cruiseState.enabled and (CC.actuators.accel >= 0. or not self.CP.openpilotLongitudinalControl):
          # it can happen that car cruise disables while comma system is enabled: need to
          # keep braking if needed or if the speed is very low
          if CS.vEgo < self.CP.minEnableSpeed + 2.:
            # non loud alert if cruise disables below 25mph as expected (+ a little margin)
            events.add(EventName.speedTooLow)
          else:
            events.add(EventName.cruiseDisabled)
      if self.CP.minEnableSpeed > 0 and CS.vEgo < 0.001:
        events.add(EventName.manualRestart)

    elif self.CP.brand == 'toyota':
      # TODO: when we check for unexpected disengagement, check gear not S1, S2, S3
      if self.CP.openpilotLongitudinalControl:
        # Only can leave standstill when planner wants to move
        if CS.cruiseState.standstill and not CS.brakePressed and (CC.cruiseControl.resume or self.CP.flags & ToyotaFlags.HYBRID.value):
          events.add(EventName.resumeRequired)
        if CS.vEgo < self.CP.minEnableSpeed:
          events.add(EventName.belowEngageSpeed)
          if CC.actuators.accel > 0.3:
            # some margin on the actuator to not false trigger cancellation while stopping
            events.add(EventName.speedTooLow)
          if CS.vEgo < 0.001:
            # while in standstill, send a user alert
            events.add(EventName.manualRestart)

    elif self.CP.brand == 'gm':
      # Enabling at a standstill with brake is allowed
      # TODO: verify 17 Volt can enable for the first time at a stop and allow for all GMs
      if CS.vEgo < self.CP.minEnableSpeed and not (CS.standstill and CS.brakePressed and
                                                   self.CP.networkLocation == NetworkLocation.fwdCamera):
        events.add(EventName.belowEngageSpeed)
      if CS.cruiseState.standstill:
        events.add(EventName.resumeRequired)

    elif self.CP.brand == 'volkswagen':
      if self.CP.openpilotLongitudinalControl:
        if CS.vEgo < self.CP.minEnableSpeed + 0.5:
          events.add(EventName.belowEngageSpeed)
        if CC.enabled and CS.vEgo < self.CP.minEnableSpeed:
          events.add(EventName.speedTooLow)

      # TODO: this needs to be implemented generically in carState struct
      # if CC.eps_timer_soft_disable_alert:
      #   events.add(EventName.steerTimeLimit)

    return events

  def create_common_events(self, CS: structs.CarState, CS_prev: car.CarState, enabled: bool = False):
    events = Events()

    CI = interfaces[self.CP.carFingerprint]
    # TODO: cleanup the honda-specific logic
    pcm_enable = self.CP.pcmCruise and self.CP.brand != 'honda'
    # TODO: on some hyundai cars, the cancel button is also the pause/resume button,
    # so only use it for cancel when running openpilot longitudinal
    allow_button_cancel = self.CP.brand != 'hyundai'

    if CS.doorOpen:
      events.add(EventName.doorOpen)
    if CS.seatbeltUnlatched:
      events.add(EventName.seatbeltNotLatched)
    if CS.gearShifter != GearShifter.drive and CS.gearShifter not in CI.DRIVABLE_GEARS:
      events.add(EventName.wrongGear)
    if CS.gearShifter == GearShifter.reverse:
      events.add(EventName.reverseGear)
    if not CS.cruiseState.available:
      events.add(EventName.wrongCarMode)
    if CS.espDisabled:
      events.add(EventName.espDisabled)
    if CS.espActive:
      events.add(EventName.espActive)
    if CS.stockFcw:
      events.add(EventName.stockFcw)
    if CS.stockAeb:
      events.add(EventName.stockAeb)
    if CS.stockLkas:
      events.add(EventName.stockLkas)
    if CS.vEgo > MAX_CTRL_SPEED:
      events.add(EventName.speedTooHigh)
    if CS.cruiseState.nonAdaptive:
      events.add(EventName.wrongCruiseMode)
    if CS.brakeHoldActive and self.CP.openpilotLongitudinalControl:
      events.add(EventName.brakeHold)
    if CS.parkingBrake:
      events.add(EventName.parkBrake)
    if CS.accFaulted:
      events.add(EventName.accFaulted)
    if CS.carNotReady:
      events.add(EventName.carNotReady)
    if CS.steeringPressed:
      events.add(EventName.steerOverride)
    if CS.steeringDisengage and not CS_prev.steeringDisengage:
      events.add(EventName.steerDisengage)
    if CS.brakePressed and CS.standstill:
      events.add(EventName.preEnableStandstill)
    if CS.gasPressed:
      events.add(EventName.gasPressedOverride)
    if CS.vehicleSensorsInvalid:
      events.add(EventName.vehicleSensorsInvalid)
    if CS.invalidLkasSetting:
      events.add(EventName.invalidLkasSetting)
    if CS.lowSpeedAlert:
      events.add(EventName.belowSteerSpeed)
    if CS.buttonEnable:
      events.add(EventName.buttonEnable)

    # Handle cancel button presses
    for b in CS.buttonEvents:
      # Disable on rising and falling edge of cancel for both stock and OP long
      # TODO: only check the cancel button with openpilot longitudinal on all brands to match panda safety
      if b.type == ButtonType.cancel and (allow_button_cancel or not self.CP.pcmCruise):
        events.add(EventName.buttonCancel)

    # Handle permanent and temporary steering faults
    self.steering_unpressed = 0 if CS.steeringPressed else self.steering_unpressed + 1
    if CS.steerFaultTemporary:
      if CS.steeringPressed and (not CS_prev.steerFaultTemporary or self.no_steer_warning):
        self.no_steer_warning = True
      else:
        self.no_steer_warning = False

        # if the user overrode recently, show a less harsh alert
        if self.silent_steer_warning or CS.standstill or self.steering_unpressed < int(1.5 / DT_CTRL):
          self.silent_steer_warning = True
          events.add(EventName.steerTempUnavailableSilent)
        else:
          events.add(EventName.steerTempUnavailable)
    else:
      self.no_steer_warning = False
      self.silent_steer_warning = False
    if CS.steerFaultPermanent:
      events.add(EventName.steerUnavailable)

    # we engage when pcm is active (rising edge)
    # enabling can optionally be blocked by the car interface
    if pcm_enable:
      was_steering_only = self.main_steering is not None and self.main_steering.active
      if self.main_steering is not None and self.main_steering.update(CS, CS_prev, enabled):
        events.add(EventName.buttonEnable)
      elif CS.cruiseState.enabled and not CS_prev.cruiseState.enabled:
        if not CS.blockPcmEnable:
          events.add(EventName.pcmEnable)
        elif was_steering_only:
          events.add(EventName.pcmDisable)
      elif not CS.cruiseState.enabled and not (self.main_steering is not None and self.main_steering.active):
        events.add(EventName.pcmDisable)

    return events
