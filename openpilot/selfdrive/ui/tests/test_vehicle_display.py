import pytest
from opendbc.can.packer import CANPacker
from opendbc.car.hyundai.hyundaicanfd import hkg_can_fd_checksum
from opendbc.car.hyundai.values import CAR, HyundaiFlags
from opendbc.car.structs import car
from openpilot.cereal import log
from openpilot.cereal.services import SERVICE_LIST
from openpilot.selfdrive.ui.custom import display_settings, fill_ui_settings
from openpilot.selfdrive.ui.vehicle_display import HyundaiDisplay, SIGNAL_TTL, TPMS_TTL, pressure_psi

NOW = 10_000_000_000


def params(platform=CAR.HYUNDAI_AZERA_HEV_6TH_GEN, flags=HyundaiFlags.HYBRID):
  cp = car.CarParams.new_message(brand="hyundai", carFingerprint=str(platform), flags=int(flags))
  cp.init("safetyConfigs", 1)
  return cp


def feed(decoder, *packets, valid=True, now=NOW):
  event = log.Event.new_message(valid=valid, logMonoTime=now)
  for frame, (address, dat, bus) in zip(event.init("can", len(packets)), packets, strict=True):
    frame.address, frame.dat, frame.src = address, bytes(dat), bus
  decoder.update(event)


def read(decoder, now=NOW):
  msg = log.Event.new_message(valid=True)
  msg.init("vehicleDisplay").from_dict(decoder.snapshot(now))
  return msg.vehicleDisplay


def test_legacy_display_settings():
  settings = display_settings({"tpms": "0", "ParamDebug": "1", "kegmanEngine": True})
  assert settings["ShowDebugMessage"] and settings["kegmanEngine"] and not settings["tpms"]
  assert settings["BrakeLights"] and settings["StockSccDisplay"]
  assert not display_settings({"ParamDebug": True, "ShowDebugMessage": False})["ShowDebugMessage"]
  msg = log.Event.new_message(valid=True)
  fill_ui_settings(msg.init("uICustom").userInterface, settings)
  with log.Event.from_bytes(msg.to_bytes()) as event:
    info = event.uICustom.userInterface
    assert info.showDebugMessage == info.debug == info.kegmanEngine == 1
    assert info.brakeLights and info.stockSccDisplay and not info.tpms


def test_startup_without_vehicle_frames():
  assert SERVICE_LIST["vehicleDisplay"].frequency == 10
  data = read(HyundaiDisplay.for_car(params()))
  assert data.engineRpm == data.gearStep == data.brakeLevel == data.brakeLight == data.gasLevel == -1
  assert data.gapSet == data.leadDistance == data.pressureFL == -1
  assert not data.electric


def test_platform_filter():
  cp = params()
  cp.notCar = True
  assert HyundaiDisplay.for_car(cp) is None
  cp.notCar = False
  cp.brand = "mock"
  assert HyundaiDisplay.for_car(cp) is None
  cp.brand, cp.carFingerprint = "hyundai", "unknown"
  assert HyundaiDisplay.for_car(cp) is None


def test_tpms_units_and_missing_values():
  assert pressure_psi(37, 0) == 37
  assert pressure_psi(240, 1) == pytest.approx(34.81, abs=.01)
  assert pressure_psi(2.5, 2) is None
  for raw, unit in ((0, 0), (255, 1), (37, 3), (200, 0)):
    assert pressure_psi(raw, unit) is None


def test_azera_hybrid_signals_and_expiration():
  d = HyundaiDisplay.for_car(params())
  pack = CANPacker(d.dbc).make_can_msg
  tires = pack("TPMS11", 0, {"PRESSURE_FL": 37, "PRESSURE_FR": 38, "PRESSURE_RL": 39, "PRESSURE_RR": 0})
  lamp = pack("TCS13", 0, {"BrakeLight": 1})
  ems = bytes([40, 64]) + (1234 << 2).to_bytes(2, "little") + bytes([0, 0, 0, 127])
  feed(d, tires, lamp, (881, ems, 0), (882, bytes([0, 0, 0x35, 0, 0, 0, 0, 0]), 0))
  data = read(d)
  assert (data.pressureFL, data.pressureFR, data.pressureRL, data.pressureRR) == (37, 38, 39, -1)
  assert (data.brakeLight, data.engineRpm, data.gearStep) == (1, 1234, 3)
  assert data.brakeLevel == pytest.approx(40 / 127) and data.gasLevel == .5
  assert data.platform in data.trace1 and "RPM 1234" in data.trace2 and "RUN 1" in data.trace3
  late = read(d, NOW + SIGNAL_TTL)
  assert late.engineRpm == late.brakeLevel == late.gasLevel == late.brakeLight == late.gearStep == -1
  assert late.pressureFL == 37 and read(d, NOW + TPMS_TTL).pressureFL == -1
  feed(d, valid=False)
  assert read(d).pressureFL == -1


def test_wrong_bus_echo_and_truncated_frame():
  d = HyundaiDisplay.for_car(params())
  address, dat, _ = CANPacker(d.dbc).make_can_msg("TCS13", 0, {"BrakeLight": 1})
  feed(d, (address, dat, 2), (address, dat, 128))
  assert read(d).brakeLight == -1
  feed(d, (address, dat, 0))
  assert read(d).brakeLight == 1
  feed(d, (address, dat[:-1], 0))
  assert read(d).brakeLight == -1


def test_stock_target_and_gap_have_independent_validity():
  cp = params()
  d = HyundaiDisplay.for_car(cp)
  pack = CANPacker(d.dbc).make_can_msg
  valid = pack("SCC11", 0, {"ACC_ObjStatus": 1, "ACC_ObjDist": 22.3, "TauGapSet": 4})
  feed(d, valid)
  assert read(d).leadDistance == pytest.approx(22.3) and read(d).gapSet == 4
  assert read(d, NOW + SIGNAL_TTL).leadDistance == -1
  for distance, present in ((150., 1), (15., 0), (204.7, 1)):
    feed(d, pack("SCC11", 0, {"ACC_ObjDist": distance, "ObjValid": present, "TauGapSet": 1}))
    assert read(d).leadDistance == -1 and read(d).gapSet == 1
  cp.openpilotLongitudinalControl = True
  d = HyundaiDisplay.for_car(cp)
  feed(d, valid)
  assert not read(d).stockScc and read(d).leadDistance == read(d).gapSet == -1


def test_classic_camera_scc_and_combustion_engine():
  d = HyundaiDisplay.for_car(params(CAR.HYUNDAI_KONA_2022, HyundaiFlags.CAMERA_SCC))
  pack = CANPacker(d.dbc).make_can_msg
  scc = {"ACC_ObjDist": 17, "ObjValid": 1, "TauGapSet": 2}
  feed(d, pack("SCC11", 0, scc), pack("EMS11", 0, {"N": 1450}), pack("EMS12", 0, {"PV_AV_CAN": 50}))
  data = read(d)
  assert data.engineRpm == 1450 and data.gasLevel == pytest.approx(.5, abs=.002)
  assert data.gapSet == data.leadDistance == -1
  feed(d, pack("SCC11", 2, scc))
  assert read(d).gapSet == 2 and read(d).leadDistance == 17


def test_canfd_camera_scc_and_ev_signals():
  d = HyundaiDisplay.for_car(params(CAR.HYUNDAI_IONIQ_5, HyundaiFlags.CANFD | HyundaiFlags.EV | HyundaiFlags.CANFD_CAMERA_SCC))
  pack = CANPacker(d.dbc).make_can_msg
  scc = {"DISTANCE_SETTING": 3, "ObjValid": 1, "ACC_ObjDist": 31.5}
  feed(d, pack("SCC_CONTROL", 0, scc))
  assert read(d).leadDistance == -1
  feed(d, pack("SCC_CONTROL", 2, scc), pack("BRAKE", 0, {"BRAKE_POSITION": 350}), pack("ACCELERATOR", 0, {"ACCELERATOR_PEDAL": 127}))
  data = read(d)
  assert data.canFd and data.electric and data.brakeLevel == .5 and data.gasLevel == pytest.approx(127 / 255)
  assert data.leadDistance == 31.5 and data.gapSet == 3
  assert data.engineRpm == data.pressureFL == data.brakeLight == -1


@pytest.mark.parametrize(("unit", "raw", "expected"), [(0, 37, 37), (0, 255, -1), (1, 240, 34.81), (1, 255, -1),
                                                    (2, 2, -1), (2, 3, -1), (2, 25, 36.26), (2, 255, -1), (3, 37, -1)])
def test_tpms_wire_units(unit, raw, expected):
  d = HyundaiDisplay.for_car(params())
  pack = CANPacker(d.dbc).make_can_msg
  feed(d, pack("TPMS11", 0, {"UNIT": unit, "PRESSURE_FL": raw}))
  assert read(d).pressureFL == pytest.approx(expected, abs=.01)


def test_unknown_gear_bits_are_not_decoded_on_other_cars():
  d = HyundaiDisplay.for_car(params(CAR.HYUNDAI_KONA_EV, HyundaiFlags.EV))
  feed(d, (882, bytes([0, 0, 0x35, 0, 0, 0, 0, 0]), 0))
  assert read(d).gearStep == -1


def test_classic_rpm_and_gear_fallbacks():
  d = HyundaiDisplay.for_car(params(CAR.HYUNDAI_KONA_2022, HyundaiFlags.CAMERA_SCC))
  pack = CANPacker(d.dbc).make_can_msg
  for name in ("EMS_366", "EMS_DCT11"):
    feed(d, pack(name, 0, {"N": 1650}), pack("TCU12", 0, {"CUR_GR": 6}))
    assert read(d).engineRpm == 1650 and read(d).gearStep == 6
    feed(d, pack("TCU12", 0, {"CUR_GR": 14}))
    assert read(d).gearStep == -1
    feed(d, valid=False)


@pytest.mark.parametrize("alt", [False, True])
def test_canfd_tcs_lamp_and_forward_gear(alt):
  flags = HyundaiFlags.CANFD | (HyundaiFlags.CANFD_ALT_GEARS if alt else 0)
  d = HyundaiDisplay.for_car(params(CAR.HYUNDAI_TUCSON_4TH_GEN, flags))
  pack = CANPacker(d.dbc).make_can_msg
  address, raw, bus = pack("GEAR_ALT" if alt else "GEAR", 0, {"GEAR": 5})
  data = bytearray(raw)
  data[8 if alt else 18] = 4 << (4 if alt else 2)
  data[:2] = hkg_can_fd_checksum(address, None, data).to_bytes(2, "little")
  feed(d, (address, data, bus), pack("TCS", 0, {"NEW_SIGNAL_2": 1, "DriverBraking": 0}))
  assert read(d).gearStep == 4 and read(d).brakeLight == 1
  feed(d, pack("TCS", 0, {"NEW_SIGNAL_2": 0, "DriverBraking": 1}))
  assert read(d).brakeLight == 0
  assert read(d, NOW + SIGNAL_TTL).brakeLight == read(d, NOW + SIGNAL_TTL).gearStep == -1


@pytest.mark.parametrize(("platform", "flags", "msg", "maximum"), [
  (CAR.HYUNDAI_IONIQ_5, HyundaiFlags.EV, "ACCELERATOR", 255.),
  (CAR.HYUNDAI_TUCSON_4TH_GEN, HyundaiFlags.HYBRID, "ACCELERATOR_ALT", 255.5),
])
def test_canfd_pedal_range(platform, flags, msg, maximum):
  d = HyundaiDisplay.for_car(params(platform, HyundaiFlags.CANFD | flags))
  pack = CANPacker(d.dbc).make_can_msg
  for value in (0., 127., 254., maximum):
    feed(d, pack(msg, 0, {"ACCELERATOR_PEDAL": value}))
    assert read(d).gasLevel == pytest.approx(value / maximum)
  if flags == HyundaiFlags.HYBRID:
    feed(d, pack(msg, 0, {"ACCELERATOR_PEDAL": 255.75}))
    assert read(d).gasLevel == -1
