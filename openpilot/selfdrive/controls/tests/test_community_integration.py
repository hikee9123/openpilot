"""Exercise the moving SCC button path against the compiled Panda safety hooks."""
from collections import defaultdict

import pytest

from opendbc.car import structs
from opendbc.car.hyundai.community import configure_community
from opendbc.car.hyundai.interface import CarInterface
from opendbc.car.hyundai.values import Buttons, CAR
from opendbc.safety.tests import test_hyundai
from opendbc.safety.tests.libsafety import libsafety_py
from openpilot.selfdrive.controls.lib.community_scc import CurveLimit, community_target
from openpilot.selfdrive.controls.tests.test_community_scc import Messages
from openpilot.cereal import log


@pytest.mark.parametrize("gap", [0, 4])
@pytest.mark.parametrize("resume", ["off", "cancel", "brake", "main_off", "interrupted", "short"])
def test_main_only_can_to_steering(gap, resume):
  from openpilot.selfdrive.car.car_events import CarEvents
  from openpilot.selfdrive.selfdrived.state import StateMachine

  hooks = test_hyundai.TestHyundaiCommunityHybrid()
  hooks.setUp()
  cp = CarInterface.get_non_essential_params(CAR.HYUNDAI_AZERA_HEV_6TH_GEN)
  ci = CarInterface(cp)
  assert configure_community(cp, gap, main_steering=True, gap_resume=resume != "off")
  hooks.safety.set_safety_hooks(hooks.SAFETY_MODEL, cp.safetyConfigs[0].safetyParam)
  events, machine = CarEvents(cp), StateMachine()
  prev, cc = ci.update([]), structs.CarControl()
  release = 651 if resume == "short" else 711
  for tick in range(1, 740):
    now = tick * 10_000_000
    hooks.safety.set_timer(now // 1000)
    frames = []
    if tick % 2 == 1:
      button = Buttons.GAP_DIST if 591 <= tick < release else Buttons.NONE
      if (tick == 571 and resume != "brake") or (tick == 731 and resume == "cancel"):
        button = Buttons.CANCEL
      brake = (tick in (571, 731) and resume == "brake") or (tick == 637 and resume == "interrupted")
      main_off = tick >= 731 and resume == "main_off"
      values = {
        "ELECT_GEAR": {"Elect_Gear_Shifter": 5},
        "CGW1": {"CF_Gway_DrvSeatBeltSw": 1},
        "WHL_SPD11": {"WHL_SPD_" + wheel: 80 for wheel in ("FL", "FR", "RL", "RR")},
        "MDPS12": {"CR_Mdps_StrColTq": 0},
        "TCS13": {"DriverOverride": 2 if brake else 0},
        "CLU11": {"CF_Clu_CruiseSwMain": int(531 <= tick <= 537), "CF_Clu_CruiseSwState": button},
        "SCC11": {"MainMode_ACC": int(tick >= 533 and not main_off), "AliveCounterACC": ((tick + 1) // 2) % 16},
        "SCC12": {"ACCMode": 0},
      }
      for parser in ci.can_parsers.values():
        for addr, state in parser.message_states.items():
          frame = ci.CC.packer.make_can_msg(addr, parser.bus, values.get(state.name, {}))
          frames.append(frame)
          if not parser.bus and state.name in ("E_EMS11", "MDPS12", "WHL_SPD11", "TCS13", "CLU11", "SCC11", "SCC12"):
            assert hooks._rx(libsafety_py.make_CANPacket(addr, parser.bus, frame[1]))
    cs = ci.update([(now, frames)])
    cc.enabled, cc.latActive = machine.update(events.update(cs, prev, cc))
    prev = cs
    assert not cs.cruiseState.enabled
    active = 533 <= tick < 571 or (resume in ("cancel", "brake", "main_off") and release <= tick < 731)
    assert cc.latActive == active, (tick, cs.gearShifter, cs.canValid, cs.buttonEvents)
    assert hooks.safety.get_controls_allowed() == active
    cc.actuators.torque = 0.1
    cc.cruiseControl.resume = active  # even a stale request cannot start stock ACC
    _, msgs = ci.apply(cc.as_reader(), now)
    assert all(addr not in (0x4F1, 0x420, 0x421) for addr, _, _ in msgs)
    steer = next(data for addr, data, _ in msgs if addr == 0x340)
    assert bool(steer[3] & 8) == active
    assert hooks._tx(libsafety_py.make_CANPacket(0x340, 0, steer))
  hooks.tearDown()


@pytest.mark.parametrize("scenario", ["normal", "no_ack", "unexpected", "curve", "delay", "lost"])
def test_button_feedback(scenario):
  hooks = test_hyundai.TestHyundaiCommunity()
  hooks.setUp()
  cp = CarInterface.get_non_essential_params(CAR.HYUNDAI_SONATA)
  ci = CarInterface(cp)
  assert configure_community(cp, 4)
  assert cp.safetyConfigs[0].safetyParam == hooks.SAFETY_PARAM
  cs = ci.CS
  cs.is_metric = cs.community_moving = True
  cs.community_gap, cs.community_acc_mode, cs.community_display = 4, 1, 0
  cs.lkas11, cs.clu11 = defaultdict(int), defaultdict(int)
  sm = Messages({name: log.Event.new_message().init(name) for name in
                 ("selfdriveState", "carState", "driverMonitoringState", "modelV2", "longitudinalPlan")})
  sm["selfdriveState"].active = True
  cs.out = sm["carState"]
  cs.out.canValid = cs.out.cruiseState.enabled = cs.out.cruiseState.available = True
  cs.out.gearShifter = "drive"
  curve = CurveLimit(70)
  plan = sm["longitudinalPlan"]
  plan.speeds = [22.] * 16 + [20.]
  buttons = []
  for tick in range(2, 440):
    now = tick * 10_000_000
    speed = 80 if tick < 130 else 79
    plan.hasLead = tick < 130
    if scenario == "lost":
      speed = 80 if tick < 280 else 79
      cs.community_display = 3 if 122 <= tick < 150 else 0
      plan.hasLead = tick < 280
      if tick >= 340:
        speed = 80
    elif scenario == "curve":
      speed = 71 if tick < 130 else 70
      sm["modelV2"].action.desiredCurvature = .01
      plan.hasLead = False
    elif (scenario == "normal" and tick >= 190) or (scenario == "delay" and tick >= 280):
      speed = 80
    elif scenario == "unexpected" and tick >= 190:
      speed = 84
    if tick % 2 == 0:
      hooks._feed(tick//2, tick//2 + 1, speed, display=cs.community_display)
    hooks.safety.set_timer(now//1000)
    cs.community_rx_time = now
    cs.out.vEgo = cs.out.cruiseState.speed = speed/3.6
    plan.modelMonoTime = now - (250_000_000 if scenario == "delay" and tick == 146 else 0)
    cc = structs.CarControl(enabled=True)
    cc.cruiseControl.communityTargetKph = community_target(sm, 17, curve)
    cc.cruiseControl.communityPlanMonoTime = plan.modelMonoTime
    _, msgs = ci.apply(cc.as_reader(), now)
    for addr, data, bus in msgs:
      if addr == 0x4F1:
        assert not cs.community_display
        assert hooks._tx(libsafety_py.make_CANPacket(addr, bus, data))
        buttons.append(data[0] & 7)
  assert buttons == ([Buttons.SET_DECEL] if scenario == "curve" else [Buttons.SET_DECEL, Buttons.RES_ACCEL])
  expected_state = {"no_ack": "timeout", "unexpected": "unexpected"}.get(scenario, "holding")
  assert ci.CC.community.state == expected_state
  assert ci.CC.community.driver == (71 if scenario == "curve" else 80)


@pytest.mark.parametrize("confirm", [False, True])
def test_hybrid_set_after_acceleration(confirm):
  hooks = test_hyundai.TestHyundaiCommunityHybrid()
  hooks.setUp()
  cp = CarInterface.get_non_essential_params(CAR.HYUNDAI_AZERA_HEV_6TH_GEN)
  ci = CarInterface(cp)
  assert configure_community(cp, 4)
  assert cp.safetyConfigs[0].safetyParam == hooks.SAFETY_PARAM
  ci.update([])  # subscribe to signals
  sent = []
  speed = 80
  for tick in range(1, 330):
    now = tick * 20_000_000
    hooks.safety.set_timer(now // 1000)
    gas = 85 <= tick < 105
    cluster = 88 if tick >= 100 else 80
    button = Buttons.SET_DECEL if tick == 1 or (confirm and 120 <= tick < 124) else Buttons.NONE
    if confirm and tick == 125:
      speed = 88
    values = {
      "ELECT_GEAR": {"Elect_Gear_Shifter": 5},
      "E_EMS11": {"CR_Vcu_AccPedDep_Pos": int(gas)},
      "WHL_SPD11": {"WHL_SPD_" + wheel: cluster for wheel in ("FL", "FR", "RL", "RR")},
      "CLU11": {"CF_Clu_Vanz": cluster, "CF_Clu_CruiseSwState": button},
      "CLU15": {"CF_Clu_VehicleSpeed": cluster},
      "SCC11": {"MainMode_ACC": 1, "VSetDis": speed, "TauGapSet": 4, "AliveCounterACC": tick % 16},
      "SCC12": {"ACCMode": 2 if gas else 1},
    }
    frames = []
    for parser in ci.can_parsers.values():
      for addr, state in parser.message_states.items():
        frame = ci.CC.packer.make_can_msg(addr, parser.bus, values.get(state.name, {}))
        frames.append(frame)
        if not parser.bus and state.name in ("E_EMS11", "MDPS12", "WHL_SPD11", "TCS13", "CLU11", "SCC11", "SCC12"):
          assert hooks._rx(libsafety_py.make_CANPacket(addr, parser.bus, frame[1]))
    cs = ci.update([(now, frames)])
    assert cs.canValid and cs.cruiseState.enabled
    cc = structs.CarControl(enabled=True, cruiseControl={"communityTargetKph": speed + 1, "communityPlanMonoTime": now})
    _, msgs = ci.apply(cc.as_reader(), now)
    if tick == 110:
      assert ci.CC.community.suggested == 85
    for addr, data, bus in msgs:
      if addr == 0x4F1:
        assert tick > 125 and confirm
        assert hooks._tx(libsafety_py.make_CANPacket(addr, bus, data))
        sent.append(data[0] & 7)
        speed -= 1
  assert sent == ([Buttons.SET_DECEL] * 3 if confirm else [])
  assert ci.CC.community.driver == speed == (85 if confirm else 80)
