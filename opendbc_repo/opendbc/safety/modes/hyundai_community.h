#pragma once

#include "opendbc/safety/declarations.h"
#include "opendbc/safety/modes/hyundai_common.h"

#define HYUNDAI_COMMUNITY_LIMITS(steer, rate_up, rate_down) { \
  .max_torque = (steer), \
  .max_rate_up = (rate_up), \
  .max_rate_down = (rate_down), \
  .max_rt_delta = 112, \
  .driver_torque_allowance = 50, \
  .driver_torque_multiplier = 2, \
  .type = TorqueDriverLimited, \
   /* 조향각이 일정 한도를 오랫동안 넘으면 EPS에 오류가 발생하므로, */ \
   /* 요청 토크를 유지하면서 CF_Lkas_ActToi 비트를 두 프레임 연속 0으로 설정할 수 있다. */ \
  .min_valid_request_frames = 89, \
  .max_invalid_request_frames = 2, \
  .min_valid_request_rt_interval = 810000,  /* 810ms, 90프레임마다 요청을 끊을 때 약 10% 여유 */ \
  .has_steer_req_tolerance = true, \
}

extern const LongitudinalLimits HYUNDAI_COMMUNITY_LONG_LIMITS;
const LongitudinalLimits HYUNDAI_COMMUNITY_LONG_LIMITS = {
  .max_accel = 200,   // 1/100 m/s2
  .min_accel = -350,  // 1/100 m/s2
};

#define HYUNDAI_COMMUNITY_COMMON_TX_MSGS(scc_bus) \
  {0x340, 0,       8, .check_relay = true, .disable_static_blocking = true}, /* LKAS11 버스 0 */ \
  {0x4F1, scc_bus, 4, .check_relay = false},  /* CLU11 레이더 SCC는 버스 0, 카메라 SCC는 버스 2 */ \
  {0x485, 0,       4, .check_relay = true, .disable_static_blocking = true}, /* 순정 LFAHDA_MFC */ \
  {0x251, 2,       8, .check_relay = false},  // MDPS12, 버스 2

#define HYUNDAI_COMMUNITY_LONG_COMMON_TX_MSGS(scc_bus) \
  HYUNDAI_COMMUNITY_COMMON_TX_MSGS(scc_bus) \
  {0x420, 0,       8, .check_relay = true},   /* SCC11 버스 0       */ \
  {0x421, 0,       8, .check_relay = true},   /* SCC12 버스 0       */ \
  {0x50A, 0,       8, .check_relay = true},   /* SCC13 버스 0       */ \
  {0x389, 0,       8, .check_relay = true},   /* SCC14 버스 0       */ \
  {0x4A2, 0,       2, .check_relay = false},  /* FRT_RADAR11 버스 0 */ \

#define HYUNDAI_COMMUNITY_COMMON_RX_CHECKS(legacy)                                                                                                                                               \
  {.msg = {{0x260, 0, 8, 100U, .max_counter = 3U, .ignore_quality_flag = true},                                                                                           \
           {0x371, 0, 8, 100U, .ignore_checksum = true, .ignore_counter = true, .ignore_quality_flag = true}, { 0 }}},                                                    \
  {.msg = {{0x386, 0, 8, 100U, .ignore_checksum = (legacy), .ignore_counter = (legacy), .max_counter = (legacy) ? 0U : 15U, .ignore_quality_flag = true}, { 0 }, { 0 }}}, \
  {.msg = {{0x394, 0, 8, 100U, .ignore_checksum = (legacy), .ignore_counter = (legacy), .max_counter = (legacy) ? 0U : 7U, .ignore_quality_flag = true}, { 0 }, { 0 }}},  \
  {.msg = {{0x251, 0, 8, 50U, .ignore_checksum = true, .ignore_counter = true, .ignore_quality_flag = true}, { 0 }, { 0 }}},                                              \
  {.msg = {{0x4F1, 0, 4, 50U, .ignore_checksum = true, .max_counter = 15U, .ignore_quality_flag = true}, { 0 }, { 0 }}},                                                  \

#define HYUNDAI_COMMUNITY_SCC12_ADDR_CHECK(scc_bus)                                                                            \
  {.msg = {{0x421, (scc_bus), 8, 50U, .max_counter = 15U, .ignore_quality_flag = true}, { 0 }, { 0 }}}, \

#define HYUNDAI_COMMUNITY_SCC11_ADDR_CHECK(scc_bus) \
  {.msg = {{0x420, (scc_bus), 8, 50U, .ignore_checksum = true, .ignore_counter = true, .ignore_quality_flag = true}, { 0 }, { 0 }}}, \

#define HYUNDAI_COMMUNITY_FCEV_GAS_ADDR_CHECK \
  {.msg = {{0x91,  0, 8, 100U, .ignore_checksum = true, .ignore_counter = true, .ignore_quality_flag = true}, { 0 }, { 0 }}}, \

static const CanMsg HYUNDAI_COMMUNITY_TX_MSGS[] = {
  HYUNDAI_COMMUNITY_COMMON_TX_MSGS(0)
};

#define HYUNDAI_COMMUNITY_SCC11_TIMEOUT 1000000U
#define HYUNDAI_COMMUNITY_SCC12_TIMEOUT 100000U

// 공통 수신 검사기는 수신 시각을 현재 안전 상태 복사본에 저장한다.
static bool hyundai_community_stock_passthrough_at(uint32_t now) {
  const safety_config *config = &safety_setup.current_safety_config;
  bool scc11_fresh = false;
  for (int i = 0; i < config->rx_checks_len; i++) {
    const RxStatus *status = &safety.rx_status[i];
    if (status->msg_seen && (config->rx_checks[i].msg[status->index].addr == 0x420U)) {
      scc11_fresh = safety_get_ts_elapsed(now, status->last_timestamp) < HYUNDAI_COMMUNITY_SCC11_TIMEOUT;
      break;
    }
  }
  return !safety_setup.hyundai_longitudinal && (!safety.acc_main_on || !scc11_fresh);
}

static bool hyundai_community_stock_passthrough(void) {
  return hyundai_community_stock_passthrough_at(microsecond_timer_get());
}

static bool hyundai_community_is_generated_msg(const CANPacket_t *msg) {
  return (msg->addr == 0x340U) || (msg->addr == 0x4F1U) || (msg->addr == 0x485U) ||
         (msg->addr == 0x251U) || (msg->addr == 0x420U) || (msg->addr == 0x421U) ||
         (msg->addr == 0x50AU) || (msg->addr == 0x389U) || (msg->addr == 0x4A2U) ||
         (msg->addr == 0x38DU) || (msg->addr == 0x483U) || (msg->addr == 0x7D0U);
}



static uint8_t hyundai_community_get_counter(const CANPacket_t *msg) {

  uint8_t cnt = 0;
  if (msg->addr == 0x260U) {
    cnt = (msg->data[7] >> 4) & 0x3U;
  } else if (msg->addr == 0x386U) {
    cnt = ((msg->data[3] >> 6) << 2) | (msg->data[1] >> 6);
  } else if (msg->addr == 0x394U) {
    cnt = (msg->data[1] >> 5) & 0x7U;
  } else if (msg->addr == 0x421U) {
    cnt = msg->data[7] & 0xFU;
  } else if (msg->addr == 0x4F1U) {
    cnt = (msg->data[3] >> 4) & 0xFU;
  } else {
  }
  return cnt;
}

static uint32_t hyundai_community_get_checksum(const CANPacket_t *msg) {

  uint8_t chksum = 0;
  if (msg->addr == 0x260U) {
    chksum = msg->data[7] & 0xFU;
  } else if (msg->addr == 0x386U) {
    chksum = ((msg->data[7] >> 6) << 2) | (msg->data[5] >> 6);
  } else if (msg->addr == 0x394U) {
    chksum = msg->data[6] & 0xFU;
  } else if (msg->addr == 0x421U) {
    chksum = msg->data[7] >> 4;
  } else {
  }
  return chksum;
}

static uint32_t hyundai_community_compute_checksum(const CANPacket_t *msg) {
  uint8_t chksum = 0;
  if (msg->addr == 0x386U) {
    // 비트 수를 센다.
    for (int i = 0; i < 8; i++) {
      uint8_t b = msg->data[i];
      for (int j = 0; j < 8; j++) {
        uint8_t bit = 0;
        // 체크섬과 카운터는 제외한다.
        if (((i != 1) || (j < 6)) && ((i != 3) || (j < 6)) && ((i != 5) || (j < 6)) && ((i != 7) || (j < 6))) {
          bit = (b >> (uint8_t)j) & 1U;
        }
        chksum += bit;
      }
    }
    chksum = (chksum ^ 9U) & 15U;
  } else {
    // 4비트 단위로 합산한다.
    for (int i = 0; i < 8; i++) {
      if ((msg->addr == 0x394U) && (i == 7)) {
        continue; // 이 바이트는 제외한다.
      }
      uint8_t b = msg->data[i];
      if (((msg->addr == 0x260U) && (i == 7)) || ((msg->addr == 0x394U) && (i == 6)) || ((msg->addr == 0x421U) && (i == 7))) {
        b &= (msg->addr == 0x421U) ? 0x0FU : 0xF0U; // 체크섬을 제외한다.
      }
      chksum += (b % 16U) + (b / 16U);
    }
    chksum = (16U - (chksum %  16U)) % 16U;
  }

  return chksum;
}

static void hyundai_community_rx_hook(const CANPacket_t *msg) {

  const bool scc11_bus = ((msg->bus == 0U) && !safety_setup.hyundai_camera_scc) || ((msg->bus == 2U) && safety_setup.hyundai_camera_scc);
  if ((msg->addr == 0x420U) && (GET_LEN(msg) == 8U) && scc11_bus && !safety_setup.hyundai_longitudinal) {
    safety.acc_main_on = (GET_BYTES_LE(msg, 0, 4) & 0x1U) != 0U;
  }

  if( safety_setup.hyundai_longitudinal )
  {
    // 카메라 SCC 차량의 SCC12는 버스 2, 나머지 차량은 버스 0에 있다.
    if (msg->addr == 0x421U) {
      if (((msg->bus == 0U) && !safety_setup.hyundai_camera_scc) || ((msg->bus == 2U) && safety_setup.hyundai_camera_scc)) {
        // 2비트, 13~14번
        int cruise_engaged = (GET_BYTES_LE(msg, 0, 4) >> 13) & 0x3U;
        hyundai_common_cruise_state_check(cruise_engaged);
      }
    }
  }
  else
  {
    if ( msg->addr == 0x420U ) //  MainMode_ACC
    {
      if( ((msg->bus == 0) && !safety_setup.hyundai_camera_scc) || ((msg->bus == 2) && safety_setup.hyundai_camera_scc)) {
        // 0번 비트
        int cruise_engaged = GET_BYTES_LE(msg, 0, 4) & 0x1U; // ACC 메인 켜짐 신호
        hyundai_common_cruise_state_check(cruise_engaged);
      }
    }
  }


  if (msg->bus == 0U) {
    if (msg->addr == 0x251U) {
      int torque_driver_new = (GET_BYTES_LE(msg, 0, 2) & 0x7ffU) - 1024U;
      // 샘플 배열을 갱신한다.
      update_sample(&safety.torque_driver, torque_driver_new);
    }

    // 스티어링 휠의 ACC 버튼
    if (msg->addr == 0x4F1U) {
      int cruise_button = msg->data[0] & 0x7U;
      bool main_button = GET_BIT(msg, 3U);
      bool main_pressed = main_button && !safety.hyundai_community_main_prev;
      hyundai_common_cruise_buttons_check(cruise_button, main_pressed);

      if (cruise_button == HYUNDAI_BTN_CANCEL) {
        // 취소 버튼은 항상 제어 허가를 해제하며 재진입 근거로 사용하지 않는다.
        exit_controls();
        safety.hyundai_last_button_interaction = HYUNDAI_PREV_BUTTON_SAMPLES;
        safety.hyundai_community_cancelled = true;
      } else if (main_pressed && !safety.brake_pressed && !safety.regen_braking) {
        // MAIN은 새로 눌렀을 때만 조향 제어를 요청한다.
        safety.hyundai_community_cancelled = false;
        enter_controls();
        safety.cruise_engaged_prev = true;
      }
      safety.hyundai_community_main_prev = main_button;
    }

    // 가속페달 입력은 전기차, 하이브리드, 내연기관 차량마다 다르다.
    if ((msg->addr == 0x371U) && safety_setup.hyundai_ev_gas_signal) {
      safety.gas_pressed = (((msg->data[4] & 0x7FU) << 1) | (msg->data[3] >> 7)) != 0U;
    } else if ((msg->addr == 0x371U) && safety_setup.hyundai_hybrid_gas_signal) {
      safety.gas_pressed = msg->data[7] != 0U;
    } else if ((msg->addr == 0x91U) && safety_setup.hyundai_fcev_gas_signal) {
      safety.gas_pressed = msg->data[6] != 0U;
    } else if ((msg->addr == 0x260U) && !safety_setup.hyundai_ev_gas_signal && !safety_setup.hyundai_hybrid_gas_signal) {
      safety.gas_pressed = (msg->data[7] >> 6) != 0U;
    } else {
    }

    // 대각선 방향 바퀴의 속도를 샘플링한다.
    if (msg->addr == 0x386U) {
      uint32_t front_left_speed = GET_BYTES_LE(msg, 0, 2) & 0x3FFFU;
      uint32_t rear_right_speed = GET_BYTES_LE(msg, 6, 2) & 0x3FFFU;
      safety.vehicle_moving = (front_left_speed > HYUNDAI_STANDSTILL_THRSLD) || (rear_right_speed > HYUNDAI_STANDSTILL_THRSLD);
    }

    if (msg->addr == 0x394U) {
      safety.brake_pressed = ((msg->data[5] >> 5U) & 0x3U) == 0x2U;
    }
  }
  // 정차 상태에서도 브레이크를 밟고 있는 동안 재진입하지 않는다.
  if (safety.brake_pressed || safety.regen_braking) {
    safety.hyundai_community_cancelled = true;
  }
  if (safety.hyundai_community_cancelled) {
    exit_controls();
  }
}

static bool hyundai_community_tx_hook(const CANPacket_t *msg) {
  const TorqueSteeringLimits HYUNDAI_COMMUNITY_STEERING_LIMITS = HYUNDAI_COMMUNITY_LIMITS(384, 3, 7);
  const TorqueSteeringLimits HYUNDAI_COMMUNITY_STEERING_LIMITS_ALT = HYUNDAI_COMMUNITY_LIMITS(270, 2, 3);
  const TorqueSteeringLimits HYUNDAI_COMMUNITY_STEERING_LIMITS_ALT_2 = HYUNDAI_COMMUNITY_LIMITS(170, 2, 3);

  bool tx = true;

  // LFAHDA_MFC는 차량에서 생성되어 카메라 버스에서 전달된다.
  // 호스트가 생성한 대체 메시지는 송신하지 않는다.
  if (msg->addr == 0x485U) {
    return false;
  }

  if (hyundai_community_stock_passthrough() && hyundai_community_is_generated_msg(msg)) {
    return false;
  }

  // FCA11 작동을 유발할 수 있는 요청을 차단한다.
  if (msg->addr == 0x38DU) {
    int CR_VSM_DecCmd = msg->data[1];
    bool FCA_CmdAct = GET_BIT(msg, 20U);
    bool CF_VSM_DecCmdAct = GET_BIT(msg, 31U);

    if ((CR_VSM_DecCmd != 0) || FCA_CmdAct || CF_VSM_DecCmdAct) {
      tx = false;
    }
  }

  // 가속 명령 안전 검사
  if (msg->addr == 0x421U) {
    int desired_accel_raw = (((msg->data[4] & 0x7U) << 8) | msg->data[3]) - 1023U;
    int desired_accel_val = ((msg->data[5] << 3) | (msg->data[4] >> 5)) - 1023U;

    int aeb_decel_cmd = msg->data[2];
    bool aeb_req = GET_BIT(msg, 54U);

    bool violation = false;

    violation |= longitudinal_accel_checks(desired_accel_raw, HYUNDAI_COMMUNITY_LONG_LIMITS);
    violation |= longitudinal_accel_checks(desired_accel_val, HYUNDAI_COMMUNITY_LONG_LIMITS);
    violation |= (aeb_decel_cmd != 0);
    violation |= aeb_req;

    if (violation) {
      tx = false;
    }
  }

  // LKA 조향 명령 안전 검사
  if (msg->addr == 0x340U) {
    int desired_torque = ((GET_BYTES_LE(msg, 0, 4) >> 16) & 0x7ffU) - 1024U;
    bool steer_req = GET_BIT(msg, 27U);

    const TorqueSteeringLimits limits = safety_setup.hyundai_alt_limits_2 ? HYUNDAI_COMMUNITY_STEERING_LIMITS_ALT_2 :
                                        safety_setup.hyundai_alt_limits ? HYUNDAI_COMMUNITY_STEERING_LIMITS_ALT : HYUNDAI_COMMUNITY_STEERING_LIMITS;

    if (steer_torque_cmd_checks(desired_torque, steer_req, limits)) {
      tx = false;
    }
  }

  // UDS 진단 주소에는 tester present ("\x02\x3E\x80\x00\x00\x00\x00\x00")만 허용한다.
  if (msg->addr == 0x7D0U) {
    if ((GET_BYTES_LE(msg, 0, 4) != 0x00803E02U) || (GET_BYTES_LE(msg, 4, 4) != 0x0U)) {
      tx = false;
    }
  }

  // 버튼은 RES 반복 송신과 크루즈 취소에 사용한다.
  if ((msg->addr == 0x4F1U) && !safety_setup.hyundai_longitudinal) {
    int button = msg->data[0] & 0x7U;

    bool allowed_resume = (button == 1) && safety.controls_allowed && !safety.hyundai_community_cancelled;
    bool allowed_set = (button == 2) && safety.cruise_engaged_prev && !safety.hyundai_community_cancelled;
    bool allowed_cancel = (button == 4) && safety.cruise_engaged_prev;

    if (!(allowed_resume || allowed_set||  allowed_cancel)) {
      tx = false;
    }
  }

  return tx;
}

static safety_config hyundai_community_init(uint16_t param) {
  static const CanMsg HYUNDAI_COMMUNITY_LONG_TX_MSGS[] = {
    HYUNDAI_COMMUNITY_LONG_COMMON_TX_MSGS(0)
    {0x38D, 0, 8, .check_relay = false}, // FCA11 버스 0
    {0x483, 0, 8, .check_relay = false}, // FCA12 버스 0
    {0x7D0, 0, 8, .check_relay = false}, // 레이더 비활성화용 UDS 송신 주소, 버스 0
  };

  static const CanMsg HYUNDAI_COMMUNITY_CAMERA_SCC_TX_MSGS[] = {
    HYUNDAI_COMMUNITY_COMMON_TX_MSGS(2)
  };

  static const CanMsg HYUNDAI_COMMUNITY_CAMERA_SCC_LONG_TX_MSGS[] = {
    HYUNDAI_COMMUNITY_LONG_COMMON_TX_MSGS(2)
  };

  hyundai_common_init(param);
  safety.acc_main_on = false;


  safety_config ret;
  if (safety_setup.hyundai_longitudinal) {
    // SCC 크루즈 상태 대신 CLU11 버튼으로 제어 허가를 관리한다.
    static RxCheck hyundai_community_long_rx_checks[] = {
      HYUNDAI_COMMUNITY_COMMON_RX_CHECKS(false)
    };

    static RxCheck hyundai_community_fcev_long_rx_checks[] = {
      HYUNDAI_COMMUNITY_COMMON_RX_CHECKS(false)
      HYUNDAI_COMMUNITY_FCEV_GAS_ADDR_CHECK
    };

    if (safety_setup.hyundai_fcev_gas_signal) {
      SET_RX_CHECKS(hyundai_community_fcev_long_rx_checks, ret);
    } else {
      SET_RX_CHECKS(hyundai_community_long_rx_checks, ret);
    }
    if (safety_setup.hyundai_camera_scc) {
      SET_TX_MSGS(HYUNDAI_COMMUNITY_CAMERA_SCC_LONG_TX_MSGS, ret);
    } else {
      SET_TX_MSGS(HYUNDAI_COMMUNITY_LONG_TX_MSGS, ret);
    }

  } else if (safety_setup.hyundai_camera_scc) {
    static RxCheck hyundai_community_cam_scc_rx_checks[] = {
      HYUNDAI_COMMUNITY_COMMON_RX_CHECKS(false)
      HYUNDAI_COMMUNITY_SCC11_ADDR_CHECK(2)
      HYUNDAI_COMMUNITY_SCC12_ADDR_CHECK(2)
    };

    ret = BUILD_SAFETY_CFG(hyundai_community_cam_scc_rx_checks, HYUNDAI_COMMUNITY_CAMERA_SCC_TX_MSGS);
  } else {
    static RxCheck hyundai_community_rx_checks[] = {
       HYUNDAI_COMMUNITY_COMMON_RX_CHECKS(false)
       HYUNDAI_COMMUNITY_SCC11_ADDR_CHECK(0)
       HYUNDAI_COMMUNITY_SCC12_ADDR_CHECK(0)
    };

    static RxCheck hyundai_community_fcev_rx_checks[] = {
      HYUNDAI_COMMUNITY_COMMON_RX_CHECKS(false)
      HYUNDAI_COMMUNITY_SCC11_ADDR_CHECK(0)
      HYUNDAI_COMMUNITY_SCC12_ADDR_CHECK(0)
      HYUNDAI_COMMUNITY_FCEV_GAS_ADDR_CHECK
    };

    SET_TX_MSGS(HYUNDAI_COMMUNITY_TX_MSGS, ret);
    if (safety_setup.hyundai_fcev_gas_signal) {
      SET_RX_CHECKS(hyundai_community_fcev_rx_checks, ret);
    } else {
      SET_RX_CHECKS(hyundai_community_rx_checks, ret);
    }
  }
  return ret;
}


static bool hyundai_community_fwd_hook(int bus_num, int addr) {
  if (hyundai_community_stock_passthrough()) {
    return false;
  }

  // 카메라의 LFAHDA_MFC 데이터를 변경하지 않고 전달한다.
  if ((bus_num == 2) && (addr == 0x485)) {
    return false;
  }

  bool blocked = true;

  // LKAS 명령을 제외하고 카메라와 차체 CAN 사이에 전달한다.
  if (bus_num == 0) {
    if( addr != 0x251 ) { // LKAS 15 이벤트 비활성화.
        blocked = false;
    }
  }
  if ((bus_num == 2) && (addr != 0x340)) {
    blocked = false;
  }

  return blocked;
}

static void hyundai_community_fwd_transform(CANPacket_t *msg, int destination_bus) {
  // 순정 SCC12가 최근에 수신된 경우에만 조향 표시 비트를 설정한다.
  bool scc12_fresh = false;
  const safety_config *config = &safety_setup.current_safety_config;
  for (int i = 0; i < config->rx_checks_len; i++) {
    const RxStatus *status = &safety.rx_status[i];
    if (status->msg_seen && (config->rx_checks[i].msg[status->index].addr == 0x421U)) {
      scc12_fresh = status->valid_checksum && status->valid_quality_flag &&
                    (status->wrong_counters < 5) &&
                    (safety_get_ts_elapsed(safety_ts, status->last_timestamp) < HYUNDAI_COMMUNITY_SCC12_TIMEOUT);
      break;
    }
  }
  if (!hyundai_community_stock_passthrough_at(safety_ts) && !safety_setup.hyundai_longitudinal &&
      safety.heartbeat_engaged && scc12_fresh && (msg->bus == 2U) && (destination_bus == 0) &&
      (msg->addr == 0x485U) && (GET_LEN(msg) == 4U)) {
    msg->data[2] |= 0x10U;
  }
}

const safety_hooks hyundai_community_hooks = {
  .init = hyundai_community_init,
  .rx = hyundai_community_rx_hook,
  .tx = hyundai_community_tx_hook,
  .fwd = hyundai_community_fwd_hook,
  .fwd_transform = hyundai_community_fwd_transform,
  .get_counter = hyundai_community_get_counter,
  .get_checksum = hyundai_community_get_checksum,
  .compute_checksum = hyundai_community_compute_checksum,
};
