import unittest
from collections import defaultdict
from types import SimpleNamespace
from unittest.mock import Mock, patch

from opendbc.car import Bus, gen_empty_fingerprint, structs
from opendbc.car.structs import CarParams
from opendbc.car.fw_versions import build_fw_dict
from opendbc.car.hyundai.carcontroller import CarController
from opendbc.car.hyundai.interface import CarInterface
from opendbc.car.hyundai.hyundaicanfd import CanBus
from opendbc.car.hyundai.radar_interface import RADAR_START_ADDR
from opendbc.car.hyundai.values import CAR, DBC, DATE_FW_ECUS, CANFD_FUZZY_WHITELIST, \
                                         PLATFORM_CODE_ECUS, HYUNDAI_VERSION_REQUEST_LONG, \
                                         HyundaiFlags, get_platform_codes, HyundaiSafetyFlags, match_fw_to_car_fuzzy
from opendbc.car.hyundai.fingerprints import FW_VERSIONS
from opendbc.testing import fuzzy_test

Ecu = CarParams.Ecu

# Some platforms have date codes in a different format we don't yet parse (or are missing).
# For now, assert list of expected missing date cars
NO_DATES_PLATFORMS = {
  # CAN FD
  CAR.KIA_SPORTAGE_5TH_GEN,
  CAR.HYUNDAI_SANTA_CRUZ_1ST_GEN,
  CAR.HYUNDAI_TUCSON_4TH_GEN,
  # CAN
  CAR.HYUNDAI_ELANTRA,
  CAR.HYUNDAI_ELANTRA_GT_I30,
  CAR.KIA_CEED,
  CAR.KIA_CEED_PHEV,
  CAR.KIA_FORTE,
  CAR.KIA_OPTIMA_G4,
  CAR.KIA_OPTIMA_G4_FL,
  CAR.KIA_SORENTO,
  CAR.HYUNDAI_KONA,
  CAR.HYUNDAI_KONA_EV,
  CAR.HYUNDAI_KONA_EV_2022,
  CAR.HYUNDAI_KONA_HEV,
  CAR.HYUNDAI_SONATA_LF,
  CAR.HYUNDAI_VELOSTER,
  CAR.HYUNDAI_KONA_2022,
}

CANFD_EXPECTED_ECUS = {Ecu.fwdCamera, Ecu.fwdRadar}

# CAN-only feature flags that should not appear on CAN FD platforms
CAN_FEATURE_FLAGS = (HyundaiFlags.CLUSTER_GEARS | HyundaiFlags.TCU_GEARS | HyundaiFlags.CHECKSUM_CRC8 |
                     HyundaiFlags.CHECKSUM_6B | HyundaiFlags.LEGACY | HyundaiFlags.UNSUPPORTED_LONGITUDINAL |
                     HyundaiFlags.CAMERA_SCC)


def cars_with(flags):
  return {c for c in CAR if c.config.flags & flags}


class TestHyundaiFingerprint(unittest.TestCase):
  @patch("opendbc.car.hyundai.custom.interface.Params")
  def test_community_does_not_send_host_hda_replacement(self, params):
    params.return_value.get_bool.return_value = False
    fingerprint = gen_empty_fingerprint()
    fingerprint[0].update({0x420: 8, 0x421: 8})
    fingerprint[2][0x485] = 4
    cp = CarInterface.get_params(CAR.HYUNDAI_AZERA_HEV_6TH_GEN, fingerprint, [], False, False, False)
    cc = structs.CarControl()
    car_state = SimpleNamespace(lkas11={}, lkas11_counter=None, clu11={}, out=structs.CarState(), customCS=None)

    with patch("opendbc.car.hyundai.carcontroller.hyundaican.create_lkas11", return_value=(0x340, b"", 0)), \
         patch("opendbc.car.hyundai.carcontroller.hyundaican.create_lfahda_mfc", return_value=(0x485, b"", 0)) as hda:
      for model, expected in ((CarParams.SafetyModel.hyundaiCommunity, 0), (CarParams.SafetyModel.hyundai, 1)):
        cp.safetyConfigs[0].safetyModel = model
        controller = CarController(DBC[CAR.HYUNDAI_AZERA_HEV_6TH_GEN], cp)
        result = controller.create_can_msgs(False, 0, False, 0., 0., False, cc.hudControl, cc.actuators, car_state, cc)
        assert sum(msg[0] == 0x485 for msg in result) == expected
      assert hda.call_count == 1

  @patch("opendbc.car.hyundai.custom.interface.Params")
  def test_ig_community_safety_selection(self, params):
    params.return_value.get_bool.return_value = False
    fingerprint = gen_empty_fingerprint()
    fingerprint[0].update({0x420: 8, 0x421: 8})
    fingerprint[2][0x485] = 4

    cp = CarInterface.get_params(CAR.HYUNDAI_AZERA_HEV_6TH_GEN, fingerprint, [], False, False, False)
    assert cp.safetyConfigs[0].safetyModel == CarParams.SafetyModel.hyundaiCommunity
    assert cp.safetyConfigs[0].safetyParam == 2
    assert cp.pcmCruise and not cp.openpilotLongitudinalControl

    for bus, address in ((0, 0x420), (0, 0x421), (2, 0x485)):
      incomplete = gen_empty_fingerprint()
      incomplete[0].update(fingerprint[0])
      incomplete[2].update(fingerprint[2])
      incomplete[bus][address] = 0
      cp = CarInterface.get_params(CAR.HYUNDAI_AZERA_HEV_6TH_GEN, incomplete, [], False, False, False)
      assert cp.safetyConfigs[0].safetyModel == CarParams.SafetyModel.hyundai

    cp = CarInterface.get_params(CAR.HYUNDAI_SONATA, fingerprint, [], False, False, False)
    assert cp.safetyConfigs[0].safetyModel == CarParams.SafetyModel.hyundai

    params.return_value.get_bool.return_value = True
    cp = CarInterface.get_params(CAR.HYUNDAI_AZERA_HEV_6TH_GEN, fingerprint, [], False, False, False)
    assert cp.safetyConfigs[0].safetyModel == CarParams.SafetyModel.hyundai
    assert cp.safetyConfigs[0].safetyParam == 2

  @patch("opendbc.car.hyundai.custom.interface.Params")
  def test_community_custom_button_priority(self, params):
    params.return_value.get_bool.return_value = False
    fingerprint = gen_empty_fingerprint()
    fingerprint[0].update({0x420: 8, 0x421: 8})
    fingerprint[2][0x485] = 4
    cp = CarInterface.get_params(CAR.HYUNDAI_AZERA_HEV_6TH_GEN, fingerprint, [], False, False, False)
    controller = CarController(DBC[CAR.HYUNDAI_AZERA_HEV_6TH_GEN], cp)
    controller.customCC = SimpleNamespace(NC=SimpleNamespace(reset=Mock()), gas_set=SimpleNamespace(inhibit=Mock()),
                                          create_button_messages=Mock())
    cc = structs.CarControl()
    cc.enabled = True
    out = structs.CarState()
    out.canValid = True
    out.cruiseState.available = True
    custom = SimpleNamespace(cruise_set_mode=1, driver_max_speed_kph=90, plan_accel_allowed=False, VSetDis=80,
                             clu_Main=False, clu_Vanz=0, controlsAllowed=True, cruise_settings_valid=True, scc_button_failed=False,
                             standstill_resume_sent=False, pending_speed_press=None, pending_res=None, acc_active=True,
                             monitor=SimpleNamespace(buttons_ready=True, returned_counter=None, handover_counter=None,
                                                     inhibit_control=False, release_pending=False))
    car_state = SimpleNamespace(lkas11={}, lkas11_counter=None, clu11={}, out=out, customCS=custom, cruise_buttons=[0])

    with patch("opendbc.car.hyundai.carcontroller.hyundaican.create_lkas11", return_value=(0x340, b"", 0)):
      for brake, regen, cancel, resume in ((False, False, False, False), (True, False, False, False),
                                          (False, True, False, False), (False, False, True, False),
                                          (False, False, False, True)):
        with self.subTest(brake=brake, regen=regen, cancel=cancel, resume=resume):
          out.brakePressed, out.regenBraking = brake, regen
          cc.cruiseControl.cancel, cc.cruiseControl.resume = cancel, resume
          controller.customCC.create_button_messages.reset_mock()
          controller.customCC.NC.reset.reset_mock()
          controller.create_can_msgs(False, 0, False, 0., 0., False, cc.hudControl, cc.actuators, car_state, cc)
          assert controller.customCC.create_button_messages.call_count == int(not (brake or regen or cancel or resume))
          assert controller.customCC.NC.reset.call_count == int(brake or regen or cancel)

      # Button response errors permit MAX correction, a vehicle ACC fault does not.
      cc.cruiseControl.resume = False
      custom.scc_button_failed, custom.VSetDis, custom.driver_max_speed_kph = True, 50, 30
      out.accFaulted = True
      controller.customCC.create_button_messages.reset_mock()
      controller.create_can_msgs(False, 0, False, 0., 0., False, cc.hudControl, cc.actuators, car_state, cc)
      controller.customCC.create_button_messages.assert_not_called()
      out.accFaulted = False
      custom.scc_button_failed, custom.driver_max_speed_kph = False, 90

      # The regular standstill resume path must respect the same limits as custom buttons.
      cc.cruiseControl.resume = True
      controller.frame = 100
      out.cruiseState.standstill = True
      with patch("opendbc.car.hyundai.carcontroller.hyundaican.create_clu11", return_value=(0x4F1, b"", 0)):
        for allowed, vset, expect_resume in ((False, 80, False), (True, 95, False), (True, 90, False), (True, 89, True), (True, 89, False)):
          controller.frame += 20
          car_state.customCS.plan_accel_allowed = allowed
          car_state.customCS.VSetDis = vset
          msgs = controller.create_can_msgs(False, 0, False, 0., 0., False, cc.hudControl, cc.actuators, car_state, cc)
          assert sum(addr == 0x4F1 for addr, _, _ in msgs) == int(expect_resume)
        custom.standstill_resume_sent = False
        for mode, fresh, failed in ((0, False, False), (1, True, True)):
          controller.frame += 20
          custom.cruise_set_mode, custom.cruise_settings_valid, custom.scc_button_failed = mode, fresh, failed
          msgs = controller.create_can_msgs(False, 0, False, 0., 0., False, cc.hudControl, cc.actuators, car_state, cc)
          assert not any(addr == 0x4F1 for addr, _, _ in msgs)
        custom.cruise_set_mode, custom.scc_button_failed = 0, False
        for ready, expected in ((False, 0), (True, 1), (True, 0)):
          controller.frame += 20
          custom.monitor.buttons_ready = ready
          msgs = controller.create_can_msgs(False, 0, False, 0., 0., False, cc.hudControl, cc.actuators, car_state, cc)
          assert sum(addr == 0x4F1 for addr, _, _ in msgs) == expected

  @patch("opendbc.car.hyundai.custom.interface.Params")
  def test_community_custom_state_brake_priority(self, params):
    params.return_value.get_bool.return_value = False
    fingerprint = gen_empty_fingerprint()
    fingerprint[0].update({0x420: 8, 0x421: 8})
    fingerprint[2][0x485] = 4
    cp = CarInterface.get_params(CAR.HYUNDAI_AZERA_HEV_6TH_GEN, fingerprint, [], False, False, False)

    def enable_cruise(ret, *_args):
      ret.cruiseState.enabled = True

    fake_state = SimpleNamespace(update=Mock(side_effect=enable_cruise), monitor=SimpleNamespace(inhibit_control=False))
    define = SimpleNamespace(dv={"ELECT_GEAR": {"Elect_Gear_Shifter": {}}})
    with patch("opendbc.car.hyundai.carstate.CANDefine", return_value=define), \
         patch("opendbc.car.hyundai.custom.carstate.CarStateCustom", return_value=fake_state):
      state = CarInterface.CarState(cp)
    values = defaultdict(lambda: defaultdict(float))
    values["TCS13"]["DriverOverride"] = 2
    values_all = {"CLU11": {"CF_Clu_CruiseSwState": [0], "CF_Clu_CruiseSwMain": [0]},
                  "LKAS11": {"CF_Lkas_MsgCount": [14, 15]}}
    parser = SimpleNamespace(vl=values, vl_all=values_all)
    ret = state.update({Bus.pt: parser, Bus.cam: parser})
    assert ret.brakePressed
    assert not ret.cruiseState.enabled
    fake_state.update.assert_called_once()
    assert state.lkas11_counter == 15

    values["TCS13"]["DriverOverride"] = 0
    values["SCC11"]["MainMode_ACC"] = 1
    values_all["CLU11"]["CF_Clu_CruiseSwMain"] = [1]
    values_all["LKAS11"]["CF_Lkas_MsgCount"] = []
    with patch.object(state, "parse_gear_shifter", return_value=structs.CarState.GearShifter.park):
      ret = state.update({Bus.pt: parser, Bus.cam: parser})
    assert state.lkas11_counter is None
    assert ret.cruiseState.available and not ret.cruiseState.enabled and ret.blockPcmEnable

  @patch("opendbc.car.hyundai.custom.interface.Params")
  def test_community_lkas11_handover(self, params):
    params.return_value.get_bool.return_value = False
    fingerprint = gen_empty_fingerprint()
    fingerprint[0].update({0x420: 8, 0x421: 8})
    fingerprint[2][0x485] = 4
    cp = CarInterface.get_params(CAR.HYUNDAI_AZERA_HEV_6TH_GEN, fingerprint, [], False, False, False)
    controller = CarController(DBC[CAR.HYUNDAI_AZERA_HEV_6TH_GEN], cp)
    cc = structs.CarControl()
    cs = SimpleNamespace(lkas11=defaultdict(int), out=structs.CarState(), customCS=None)
    for main, camera, expected in [(False, None, None), (False, 13, None), (False, 14, None),
                                   (True, 15, 0), (True, None, 1), (True, 2, 2), (True, 2, 3),
                                   (False, 8, None), (True, 9, 10)]:
      cs.out.cruiseState.available = main
      cs.lkas11_counter = camera
      msgs = controller.create_can_msgs(False, 0, False, 0., 0., False, cc.hudControl, cc.actuators, cs, cc)
      lkas = [data for addr, data, bus in msgs if addr == 0x340 and bus == 0]
      if expected is None:
        assert not lkas
      else:
        assert len(lkas) == 1 and lkas[0][4] >> 4 == expected
        assert lkas[0][7] & 7 == 1  # MAIN ON, 제어 해제 시 흰색 표시
      controller.frame += 1

    # MAIN OFF에서 추적한 카메라 순번을 이어가며 지연된 송신 확인으로 되감지 않는다.
    cs.customCS = SimpleNamespace(monitor=SimpleNamespace(returned_counter=15, buttons_ready=False, inhibit_control=False,
                                                         release_pending=False))
    for main, camera, expected in ((False, 13, None), (True, 1, 15), (True, 2, 0)):
      cs.out.cruiseState.available = main
      cs.lkas11_counter = camera
      msgs = controller.create_can_msgs(False, 0, False, 0., 0., False, cc.hudControl, cc.actuators, cs, cc)
      self.assertEqual([d[4] >> 4 for a, d, _ in msgs if a == 0x340], [] if expected is None else [expected])

  @patch("opendbc.car.hyundai.custom.interface.Params")
  def test_ig_main_off_stock_lkas_display(self, params):
    params.return_value.get_bool.return_value = False
    fingerprint = gen_empty_fingerprint()
    fingerprint[0].update({0x420: 8, 0x421: 8})
    fingerprint[2][0x485] = 4
    cp = CarInterface.get_params(CAR.HYUNDAI_AZERA_HEV_6TH_GEN, fingerprint, [], False, False, False)
    cc = structs.CarControl()
    cs = SimpleNamespace(lkas11=defaultdict(int), lkas11_counter=7, out=structs.CarState(), customCS=None)
    cs.out.cruiseState.available = False
    for model in (CarParams.SafetyModel.hyundaiCommunity, CarParams.SafetyModel.hyundai):
      cp.safetyConfigs[0].safetyModel = model
      controller = CarController(DBC[CAR.HYUNDAI_AZERA_HEV_6TH_GEN], cp)
      # 순정 대기, 소등, 경고 모두 동일한 경로로 전달한다. 일반 현대 모드는 기존 송신을 유지한다.
      for icon, warning in ((1, 0), (0, 0), (4, 4)):
        cs.lkas11.update(CF_Lkas_FcwOpt_USM=icon, CF_Lkas_SysWarning=warning)
        msgs = controller.create_can_msgs(False, 0, False, 0., 0., False, cc.hudControl, cc.actuators, cs, cc)
        self.assertEqual(sum(addr == 0x340 for addr, _, _ in msgs), int(model == CarParams.SafetyModel.hyundai))
        self.assertEqual(cs.lkas11["CF_Lkas_FcwOpt_USM"], icon)
        self.assertEqual(cs.lkas11["CF_Lkas_SysWarning"], warning)

  def test_feature_detection(self):
    # LKA steering
    for lka_steering in (True, False):
      fingerprint = gen_empty_fingerprint()
      if lka_steering:
        cam_can = CanBus(None, fingerprint).CAM
        fingerprint[cam_can] = [0x50, 0x110]  # LKA steering messages
      CP = CarInterface.get_params(CAR.KIA_EV6, fingerprint, [], False, False, False)
      assert bool(CP.flags & HyundaiFlags.CANFD_LKA_STEER_MSG) == lka_steering

    # radar available
    for radar in (True, False):
      fingerprint = gen_empty_fingerprint()
      if radar:
        fingerprint[1][RADAR_START_ADDR] = 8
      CP = CarInterface.get_params(CAR.HYUNDAI_SONATA, fingerprint, [], False, False, False)
      assert CP.radarUnavailable != radar

  def test_alternate_limits(self):
    # Alternate lateral control limits, for high torque cars, verify Panda safety mode flag is set
    fingerprint = gen_empty_fingerprint()
    for car_model in CAR:
      CP = CarInterface.get_params(car_model, fingerprint, [], False, False, False)
      assert bool(CP.flags & HyundaiFlags.ALT_LIMITS) == bool(CP.safetyConfigs[-1].safetyParam & HyundaiSafetyFlags.ALT_LIMITS)

  def test_can_features(self):
    for car_model in CAR:
      flags = car_model.config.flags
      # Test no EV/HEV with cluster/TCU gears (should all use ELECT_GEAR)
      if flags & (HyundaiFlags.HYBRID | HyundaiFlags.EV):
        assert not (flags & (HyundaiFlags.CLUSTER_GEARS | HyundaiFlags.TCU_GEARS))

      # Test CAN FD car not in CAN feature lists
      if flags & HyundaiFlags.CANFD:
        assert not (flags & CAN_FEATURE_FLAGS), "CAN FD car unexpectedly has a CAN feature flag"

  def test_hybrid_ev_flags(self):
    for car_model in CAR:
      flags = car_model.config.flags
      assert not (flags & HyundaiFlags.HYBRID and flags & HyundaiFlags.EV), "Shared cars between hybrid and EV"
      assert not (flags & HyundaiFlags.CANFD and flags & HyundaiFlags.HYBRID), \
        "Hard coding CAN FD cars as hybrid is no longer supported"

  def test_canfd_ecu_whitelist(self):
    # Asserts only expected Ecus can exist in database for CAN-FD cars
    for car_model in CAR:
      if not (car_model.config.flags & HyundaiFlags.CANFD):
        continue
      ecus = {fw[0] for fw in FW_VERSIONS[car_model].keys()}
      ecus_not_in_whitelist = ecus - CANFD_EXPECTED_ECUS
      ecu_strings = ", ".join([f"Ecu.{ecu}" for ecu in ecus_not_in_whitelist])
      assert len(ecus_not_in_whitelist) == 0, \
                       f"{car_model}: Car model has unexpected ECUs: {ecu_strings}"

  def test_blacklisted_parts(self):
    # Asserts no ECUs known to be shared across platforms exist in the database.
    # Tucson having Santa Cruz camera and EPS for example
    for car_model, ecus in FW_VERSIONS.items():
      with self.subTest(car_model=car_model.value):
        if car_model == CAR.HYUNDAI_SANTA_CRUZ_1ST_GEN:
          raise unittest.SkipTest("Skip checking Santa Cruz for its parts")

        for code, _ in get_platform_codes(ecus[(Ecu.fwdCamera, 0x7c4, None)]):
          if b"-" not in code:
            continue
          part = code.split(b"-")[1]
          assert not part.startswith(b'CW'), "Car has bad part number"

  def test_correct_ecu_response_database(self):
    """
    Assert standard responses for certain ECUs, since they can
    respond to multiple queries with different data
    """
    expected_fw_prefix = HYUNDAI_VERSION_REQUEST_LONG[1:]
    for car_model, ecus in FW_VERSIONS.items():
      with self.subTest(car_model=car_model.value):
        for ecu, fws in ecus.items():
          assert all(fw.startswith(expected_fw_prefix) for fw in fws), \
                          f"FW from unexpected request in database: {(ecu, fws)}"

  @fuzzy_test(max_examples=100)
  def test_platform_codes_fuzzy_fw(self, fuzzy):
    """Ensure function doesn't raise an exception"""
    get_platform_codes(fuzzy.list(fuzzy.binary))

  def test_expected_platform_codes(self):
    # Ensures we don't accidentally add multiple platform codes for a car unless it is intentional
    for car_model, ecus in FW_VERSIONS.items():
      with self.subTest(car_model=car_model.value):
        for ecu, fws in ecus.items():
          if ecu[0] not in PLATFORM_CODE_ECUS:
            continue

          # Third and fourth character are usually EV/hybrid identifiers
          codes = {code.split(b"-")[0][:2] for code, _ in get_platform_codes(fws)}
          if car_model == CAR.HYUNDAI_PALISADE:
            assert codes == {b"LX", b"ON"}, f"Car has unexpected platform codes: {car_model} {codes}"
          elif car_model == CAR.HYUNDAI_KONA_EV and ecu[0] == Ecu.fwdCamera:
            assert codes == {b"OE", b"OS"}, f"Car has unexpected platform codes: {car_model} {codes}"
          else:
            assert len(codes) == 1, f"Car has multiple platform codes: {car_model} {codes}"

  # Tests for platform codes, part numbers, and FW dates which Hyundai will use to fuzzy
  # fingerprint in the absence of full FW matches:
  def test_platform_code_ecus_available(self):
    # TODO: add queries for these non-CAN FD cars to get EPS
    no_eps_platforms = cars_with(HyundaiFlags.CANFD) | {CAR.KIA_SORENTO, CAR.KIA_OPTIMA_G4, CAR.KIA_OPTIMA_G4_FL, CAR.KIA_OPTIMA_H, CAR.KIA_K7_2017,
                                    CAR.KIA_OPTIMA_H_G4_FL, CAR.HYUNDAI_SONATA_LF, CAR.HYUNDAI_TUCSON, CAR.GENESIS_G90, CAR.GENESIS_G80, CAR.HYUNDAI_ELANTRA}

    # Asserts ECU keys essential for fuzzy fingerprinting are available on all platforms
    for car_model, ecus in FW_VERSIONS.items():
      with self.subTest(car_model=car_model.value):
        for platform_code_ecu in PLATFORM_CODE_ECUS:
          if platform_code_ecu in (Ecu.fwdRadar, Ecu.eps) and car_model == CAR.HYUNDAI_GENESIS:
            continue
          if platform_code_ecu == Ecu.eps and car_model in no_eps_platforms:
            continue
          assert platform_code_ecu in [e[0] for e in ecus]

  def test_fw_format(self):
    # Asserts:
    # - every supported ECU FW version returns one platform code
    # - every supported ECU FW version has a part number
    # - expected parsing of ECU FW dates

    for car_model, ecus in FW_VERSIONS.items():
      with self.subTest(car_model=car_model.value):
        for ecu, fws in ecus.items():
          if ecu[0] not in PLATFORM_CODE_ECUS:
            continue

          codes = set()
          for fw in fws:
            result = get_platform_codes([fw])
            assert 1 == len(result), f"Unable to parse FW: {fw}"
            codes |= result

          if ecu[0] not in DATE_FW_ECUS or car_model in NO_DATES_PLATFORMS:
            assert all(date is None for _, date in codes)
          else:
            assert all(date is not None for _, date in codes)

          if car_model == CAR.HYUNDAI_GENESIS:
            raise unittest.SkipTest("No part numbers for car model")

          # Hyundai places the ECU part number in their FW versions, assert all parsable
          # Some examples of valid formats: b"56310-L0010", b"56310L0010", b"56310/M6300"
          assert all(b"-" in code for code, _ in codes), \
                          f"FW does not have part number: {fw}"

  def test_platform_codes_spot_check(self):
    # Asserts basic platform code parsing behavior for a few cases
    results = get_platform_codes([b"\xf1\x00DH LKAS 1.1 -150210"])
    assert results == {(b"DH", b"150210")}

    # Some cameras and all radars do not have dates
    results = get_platform_codes([b"\xf1\x00AEhe SCC H-CUP      1.01 1.01 96400-G2000         "])
    assert results == {(b"AEhe-G2000", None)}

    results = get_platform_codes([b"\xf1\x00CV1_ RDR -----      1.00 1.01 99110-CV000         "])
    assert results == {(b"CV1-CV000", None)}

    results = get_platform_codes([
      b"\xf1\x00DH LKAS 1.1 -150210",
      b"\xf1\x00AEhe SCC H-CUP      1.01 1.01 96400-G2000         ",
      b"\xf1\x00CV1_ RDR -----      1.00 1.01 99110-CV000         ",
    ])
    assert results == {(b"DH", b"150210"), (b"AEhe-G2000", None), (b"CV1-CV000", None)}

    results = get_platform_codes([
      b"\xf1\x00LX2 MFC  AT USA LHD 1.00 1.07 99211-S8100 220222",
      b"\xf1\x00LX2 MFC  AT USA LHD 1.00 1.08 99211-S8100 211103",
      b"\xf1\x00ON  MFC  AT USA LHD 1.00 1.01 99211-S9100 190405",
      b"\xf1\x00ON  MFC  AT USA LHD 1.00 1.03 99211-S9100 190720",
    ])
    assert results == {(b"LX2-S8100", b"220222"), (b"LX2-S8100", b"211103"),
                               (b"ON-S9100", b"190405"), (b"ON-S9100", b"190720")}

  def test_fuzzy_excluded_platforms(self):
    # Asserts a list of platforms that will not fuzzy fingerprint with platform codes due to them being shared.
    # This list can be shrunk as we combine platforms and detect features
    excluded_platforms = {
      CAR.GENESIS_G70,            # shared platform code, part number, and date
      CAR.GENESIS_G70_2020,
    }
    excluded_platforms |= cars_with(HyundaiFlags.CANFD) - cars_with(HyundaiFlags.EV) - CANFD_FUZZY_WHITELIST  # shared platform codes
    excluded_platforms |= NO_DATES_PLATFORMS  # date codes are required to match

    platforms_with_shared_codes = set()
    for platform, fw_by_addr in FW_VERSIONS.items():
      car_fw = []
      for ecu, fw_versions in fw_by_addr.items():
        ecu_name, addr, sub_addr = ecu
        for fw in fw_versions:
          car_fw.append(CarParams.CarFw(ecu=ecu_name, fwVersion=fw, address=addr,
                                        subAddress=0 if sub_addr is None else sub_addr))

      CP = CarParams(carFw=car_fw)
      matches = match_fw_to_car_fuzzy(build_fw_dict(CP.carFw), CP.carVin, FW_VERSIONS)
      if len(matches) == 1:
        assert list(matches)[0] == platform
      else:
        platforms_with_shared_codes.add(platform)

    assert platforms_with_shared_codes == excluded_platforms
