"""Read Hyundai display signals from a private CAN parser. No vehicle interface or command output."""
import time

from opendbc.can.parser import CANParser
from opendbc.car import Bus
from opendbc.car.hyundai.hyundaicanfd import CanBus
from opendbc.car.hyundai.values import CAR, DBC, HyundaiFlags

WHEELS = ("FL", "FR", "RL", "RR")
SIGNAL_TTL = 350_000_000
TPMS_TTL = 3_000_000_000


def pressure_psi(raw, unit):
  # UNIT 2 encodes tenths of a bar in the KisaPilot Hyundai mapping.
  scale = {0: 1., 1: .1450377377, 2: 1.450377377}.get(unit)
  if scale is None or not 0 < raw < 255 or raw != int(raw):
    return None
  psi = raw * scale
  return psi if 5 <= psi <= 100 else None


class HyundaiDisplay:
  @classmethod
  def for_car(cls, cp):
    if cp.brand != "hyundai" or cp.notCar or cp.carFingerprint not in DBC:
      return None
    return cls(cp)

  def __init__(self, cp):
    self.platform = cp.carFingerprint
    self.hybrid = bool(cp.flags & HyundaiFlags.HYBRID)
    self.electric = bool(cp.flags & HyundaiFlags.EV)
    self.can_fd = bool(cp.flags & HyundaiFlags.CANFD)
    self.stock_scc = not cp.openpilotLongitudinalControl
    self.dbc = DBC[self.platform][Bus.pt]
    self.azera_hev = self.platform == CAR.HYUNDAI_AZERA_HEV_6TH_GEN
    self._data = {}
    if self.can_fd:
      buses = CanBus(cp)
      pt = buses.ECAN
      scc = buses.CAM if cp.flags & HyundaiFlags.CANFD_CAMERA_SCC else pt
      self.accelerator = "ACCELERATOR" if self.electric else "ACCELERATOR_ALT"
      names = ["BRAKE", "TCS"]
      if not self.electric and not cp.flags & HyundaiFlags.CANFD_ALT_GEARS_2:
        names.append("GEAR_ALT" if cp.flags & HyundaiFlags.CANFD_ALT_GEARS else "GEAR")
      if self.electric or self.hybrid:
        names.append(self.accelerator)
      self.cruise_message = "SCC_CONTROL"
    else:
      pt = 0
      scc = 2 if cp.flags & HyundaiFlags.CAMERA_SCC else pt
      names = ["TCS13", "TPMS11"]
      if self.hybrid or self.electric:
        names.append("E_EMS11")
      if self.azera_hev:
        names.append("ELECT_GEAR")
      if not self.electric and not cp.flags & HyundaiFlags.FCEV:
        names += ["EMS11", "EMS12", "EMS_366", "EMS_DCT11", "TCU12"]
      self.cruise_message = "SCC11"

    messages = {pt: names}
    if self.stock_scc:
      messages.setdefault(scc, []).append(self.cruise_message)
    self.parsers = {bus: CANParser(self.dbc, [(name, 0) for name in group], bus) for bus, group in messages.items()}

  def update(self, event):
    if not event.valid:
      self._data.clear()
      return
    now = event.logMonoTime
    for frame in event.can:
      address = frame.address
      bus = frame.src
      parser = self.parsers.get(bus)
      if parser is None or address not in parser.addresses:
        continue
      msg = parser.dbc.addr_to_msg[address]
      raw = frame.dat
      if len(raw) != msg.size or address not in parser.update((now, [(address, raw, bus)])):
        self._data.pop(msg.name, None)
        continue
      values = parser.vl[address].copy()

      # Fork-only signals that disappeared from the generated DBC. Keep them private to the display.
      if msg.name == "ELECT_GEAR":
        values["Elect_Gear_Step"] = (raw[2] >> 4) & 7
      elif msg.name == "E_EMS11" and self.azera_hev:
        values["N"] = (int.from_bytes(raw[2:4], "little") >> 2) & 0x1fff
        values["Engine_Run"] = (raw[1] >> 6) & 1
      # KisaPilot 925e192, hyundai_canfd.dbc. Only interpret matching message layouts.
      elif msg.name == "TCS" and address == 373 and len(raw) == 24:
        values["BrakeLight"] = (raw[9] >> 2) & 1
      elif msg.name == "GEAR_ALT" and address == 64 and len(raw) == 32 and values.get("GEAR") == 5:
        values["step"] = raw[8] >> 4
      elif msg.name == "GEAR" and address == 69 and len(raw) == 24 and values.get("GEAR") == 5:
        values["step"] = (raw[18] >> 2) & 31
      self._data[msg.name] = (now, values)

  def _fresh(self, name, now, ttl=SIGNAL_TTL):
    if name in self._data:
      stamp, values = self._data[name]
      if 0 <= now - stamp < ttl:
        return values
    return {}

  def snapshot(self, now):
    result = {"platform": self.platform, "canFd": self.can_fd, "electric": self.electric, "stockScc": self.stock_scc}
    tpms = self._fresh("TPMS11", now, TPMS_TTL)
    if tpms:
      for wheel in WHEELS:
        psi = pressure_psi(tpms["PRESSURE_" + wheel], tpms["UNIT"])
        if psi is not None:
          result["pressure" + wheel] = psi

    tcs = self._fresh("TCS" if self.can_fd else "TCS13", now)
    if "BrakeLight" in tcs:
      result["brakeLight"] = int(tcs["BrakeLight"])
    ems = self._fresh("E_EMS11", now)
    if self.can_fd:
      brake = self._fresh("BRAKE", now).get("BRAKE_POSITION")
      if brake is not None and 0 <= brake <= 700:
        result["brakeLevel"] = brake / 700
      gas = self._fresh(self.accelerator, now).get("ACCELERATOR_PEDAL")
    else:
      brake = ems.get("Brake_Pedal_Pos")
      if brake is not None and 0 <= brake <= 127:
        result["brakeLevel"] = brake / 127
      gas = ems.get("CR_Vcu_AccPedDep_Pos" if self.hybrid else "Accel_Pedal_Pos")
      if gas is None and not self.hybrid and not self.electric:
        percent = self._fresh("EMS12", now).get("PV_AV_CAN")
        if percent is not None and 0 <= percent <= 100:
          result["gasLevel"] = percent / 100
    # Classic E_EMS11 uses 0..254. CAN-FD uses 8 bits on EVs, and
    # ACCELERATOR_ALT raw 0..1022 in quarter steps on hybrids.
    gas_max = (255. if self.electric else 1022 * .25) if self.can_fd else 254.
    if gas is not None and 0 <= gas <= gas_max:
      result["gasLevel"] = gas / gas_max

    for name in ("E_EMS11", "EMS11", "EMS_366", "EMS_DCT11"):
      rpm = self._fresh(name, now).get("N")
      if rpm is not None and 0 <= rpm < 8191:
        result["engineRpm"] = rpm
        break
    for name, signal in (("ELECT_GEAR", "Elect_Gear_Step"), ("TCU12", "CUR_GR"), ("GEAR_ALT", "step"), ("GEAR", "step")):
      gear = self._fresh(name, now).get(signal)
      if gear is not None and 1 <= gear <= 8:
        result["gearStep"] = int(gear)
        break

    cruise = self._fresh(self.cruise_message, now)
    if cruise:
      gap = int(cruise["DISTANCE_SETTING" if self.can_fd else "TauGapSet"])
      if 1 <= gap <= 4:
        result["gapSet"] = gap
      distance = cruise["ACC_ObjDist"]
      # SCC11 uses 150 m with no target on the Azera HEV. A detected object can precede ACC activation.
      present = cruise["ObjValid"] or cruise.get("ACC_ObjStatus") == 1
      if present and 0 < distance < 204.7 and not (self.azera_hev and distance == 150):
        result["leadDistance"] = distance

    def fields(source, names):
      return "   ".join(f"{label} {source[key]:g}" if key in source else f"{label} --" for label, key in names)

    result["trace1"] = f"{self.platform}  {'CAN-FD' if self.can_fd else 'CAN'}  {self.dbc}"
    result["trace2"] = fields(result, [("LAMP", "brakeLight"), ("RPM", "engineRpm"), ("GEAR", "gearStep"),
                                       ("SCC", "leadDistance"), ("GAP", "gapSet")])
    if ems:
      result["trace3"] = fields(ems, [("IG", "IG_Reactive_Stat"), ("SHIFT", "Gear_Change"), ("RUN", "Engine_Run"),
                                      ("LIMIT", "Cruise_Limit_Status"), ("/", "Cruise_Limit_Target")])
    else:
      result["trace3"] = fields(result, [("GAS", "gasLevel"), ("BRAKE", "brakeLevel"), ("STOCK SCC", "stockScc")])
    return result


def publish_display(get_session):
  """Keep a single CAN subscriber across drives. The UI starts this on a non-realtime thread."""
  from opendbc.car.structs import car
  from openpilot.cereal import messaging
  from openpilot.common.params import Params
  from openpilot.common.swaglog import cloudlog

  params = Params()
  pm = messaging.PubMaster(["vehicleDisplay"])
  sock = None
  session = decoder = raw_params = None
  next_check = 0.
  while True:
    current = get_session()
    if current is None:
      session = decoder = raw_params = None
      time.sleep(.25)
      continue

    try:
      now = time.monotonic()
      if current != session or now >= next_check:
        # CarParams is cleared on every onroad transition. Never use the previous car's persistent cache.
        raw = params.get("CarParams")
        if current != session or raw != raw_params:
          decoder = HyundaiDisplay.for_car(messaging.log_from_bytes(raw, car.CarParams)) if raw else None
          session, raw_params = current, raw
          if decoder is not None:
            if sock is None:
              sock = messaging.sub_sock("can")
            messaging.drain_sock_raw(sock)
        next_check = now + (1. if raw else .25)

      if decoder is None or sock is None:
        time.sleep(.25)
        continue
      events = messaging.drain_sock(sock)
      boot_time = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
      for event in events:
        if 0 <= boot_time - event.logMonoTime < SIGNAL_TTL:
          decoder.update(event)

      valid = bool(events and events[-1].valid and 0 <= boot_time - events[-1].logMonoTime < SIGNAL_TTL)
      msg = messaging.new_message("vehicleDisplay", valid=valid)
      msg.vehicleDisplay.from_dict(decoder.snapshot(boot_time))
      if get_session() == session:
        pm.send("vehicleDisplay", msg)
      time.sleep(max(.001, .1 - (time.monotonic() - now)))
    except Exception:
      cloudlog.exception("Vehicle display data unavailable")
      session = decoder = raw_params = None
      time.sleep(2.)
