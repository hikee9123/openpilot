#pragma once

#include "opendbc/safety/modes/hyundai.h"

#define HYUNDAI_COMMUNITY_COMMON_TX_MSGS(scc_bus) \
  {0x340, 0, 8, .check_relay = true, .disable_static_blocking = true}, /* LKAS11 */ \
  {0x4F1, (scc_bus), 4, .check_relay = false},                         /* CLU11 */ \
  {0x485, 0, 4, .check_relay = true, .disable_static_blocking = true}, /* LFAHDA_MFC */ \
  {0x251, 2, 8, .check_relay = false},                                 /* MDPS12 */ \

#define HYUNDAI_COMMUNITY_LONG_TX_MSGS(scc_bus) \
  HYUNDAI_COMMUNITY_COMMON_TX_MSGS(scc_bus)      \
  {0x420, 0, 8, .check_relay = true},            /* SCC11 */ \
  {0x421, 0, 8, .check_relay = true},            /* SCC12 */ \
  {0x50A, 0, 8, .check_relay = true},            /* SCC13 */ \
  {0x389, 0, 8, .check_relay = true},            /* SCC14 */ \
  {0x4A2, 0, 2, .check_relay = false},           /* FRT_RADAR11 */ \

#define HYUNDAI_COMMUNITY_SCC11_ADDR_CHECK(scc_bus) \
  {.msg = {{0x420, (scc_bus), 8, 50U, .ignore_checksum = true, .ignore_counter = true, .ignore_quality_flag = true}, {0}, {0}}}, \

static bool hyundai_community_stock_passthrough(void) {
  if (safety_setup.hyundai_longitudinal) {
    return false;
  }

  // Use the validated RX timestamp from the current safety copy.
  const safety_config *cfg = &safety_setup.current_safety_config;
  bool scc11_fresh = false;
  for (int i = 0; i < cfg->rx_checks_len; i++) {
    const RxStatus *status = &safety.rx_status[i];
    if (status->msg_seen && (cfg->rx_checks[i].msg[status->index].addr == 0x420U)) {
      scc11_fresh = status->valid_checksum && status->valid_quality_flag && !status->lagging &&
                    (safety_get_ts_elapsed(safety_ts, status->last_timestamp) < 1000000U);
      break;
    }
  }
  return !safety.acc_main_on || !scc11_fresh;
}

static void hyundai_community_cancel(void) {
  safety.hyundai_last_button_interaction = HYUNDAI_PREV_BUTTON_SAMPLES;
  safety.cruise_button_prev = 0U;
  exit_controls();
}

static void hyundai_community_rx_hook(const CANPacket_t *msg) {
  const uint32_t scc_bus = safety_setup.hyundai_camera_scc ? 2U : 0U;
  const bool stock_scc = !safety_setup.hyundai_longitudinal;

  if (msg_matches(msg, 0x4F1U, 0U) &&
      (GET_BIT(msg, 3U) || ((msg->data[0] & 0x7U) == HYUNDAI_BTN_CANCEL))) {
    // MAIN and CANCEL cannot authorize a later SCC transition.
    hyundai_community_cancel();
  } else if (stock_scc && msg_matches(msg, 0x420U, scc_bus)) {
    safety.acc_main_on = GET_BIT(msg, 0U);
    if (!safety.acc_main_on) {
      hyundai_community_cancel();
      hyundai_common_cruise_state_check(false);
    }
  } else if (stock_scc && msg_matches(msg, 0x421U, scc_bus)) {
    const uint8_t mode = (msg->data[1] >> 5) & 0x3U;
    const bool active = (mode == 1U) || (mode == 2U);
    if (hyundai_community_stock_passthrough() || safety.brake_pressed || safety.regen_braking || (mode == 3U)) {
      hyundai_community_cancel();
      hyundai_common_cruise_state_check(false);
    } else {
      hyundai_common_cruise_state_check(active);
    }
  } else {
    hyundai_rx_hook(msg);
  }
}

static bool hyundai_community_tx_hook(const CANPacket_t *msg) {
  // The stock HDA frame is forwarded unchanged. Hosts cannot transmit a replacement.
  if ((msg->addr == 0x485U) || hyundai_community_stock_passthrough()) {
    return false;
  }
  if ((msg->addr == 0x4F1U) && GET_BIT(msg, 3U)) {
    return false;
  }
  if ((msg->addr == 0x251U) && (!safety.controls_allowed || safety.brake_pressed || safety.regen_braking)) {
    return false;
  }
  const bool allowed = hyundai_tx_hook(msg);
  if (allowed && (msg->addr == 0x4F1U) && ((msg->data[0] & 0x7U) == HYUNDAI_BTN_CANCEL)) {
    hyundai_community_cancel();
  }
  return allowed;
}

static safety_config hyundai_community_init(uint16_t param) {
  static const CanMsg stock_tx[] = {
    HYUNDAI_COMMUNITY_COMMON_TX_MSGS(0)
  };
  static const CanMsg camera_tx[] = {
    HYUNDAI_COMMUNITY_COMMON_TX_MSGS(2)
  };
  static const CanMsg long_tx[] = {
    HYUNDAI_COMMUNITY_LONG_TX_MSGS(0)
    {0x38D, 0, 8, .check_relay = false}, /* FCA11 */
    {0x483, 0, 8, .check_relay = false}, /* FCA12 */
    {0x7D0, 0, 8, .check_relay = false}, /* Radar UDS */
  };
  static const CanMsg camera_long_tx[] = {
    HYUNDAI_COMMUNITY_LONG_TX_MSGS(2)
  };
  static const RxCheck stock_rx[] = {
    HYUNDAI_COMMON_RX_CHECKS
    HYUNDAI_WHL_SPD_TCS_RX_CHECKS
    HYUNDAI_COMMUNITY_SCC11_ADDR_CHECK(0)
    HYUNDAI_SCC12_ADDR_CHECK(0)
  };
  static const RxCheck fcev_stock_rx[] = {
    HYUNDAI_COMMON_RX_CHECKS
    HYUNDAI_WHL_SPD_TCS_RX_CHECKS
    HYUNDAI_COMMUNITY_SCC11_ADDR_CHECK(0)
    HYUNDAI_SCC12_ADDR_CHECK(0)
    HYUNDAI_FCEV_GAS_ADDR_CHECK
  };
  static const RxCheck camera_rx[] = {
    HYUNDAI_COMMON_RX_CHECKS
    HYUNDAI_WHL_SPD_TCS_RX_CHECKS
    HYUNDAI_COMMUNITY_SCC11_ADDR_CHECK(2)
    HYUNDAI_SCC12_ADDR_CHECK(2)
  };
  static const RxCheck long_rx[] = {
    HYUNDAI_COMMON_RX_CHECKS
    HYUNDAI_WHL_SPD_TCS_RX_CHECKS
  };
  static const RxCheck fcev_long_rx[] = {
    HYUNDAI_COMMON_RX_CHECKS
    HYUNDAI_WHL_SPD_TCS_RX_CHECKS
    HYUNDAI_FCEV_GAS_ADDR_CHECK
  };

  hyundai_common_init(param);
  safety_setup.hyundai_legacy = false;
  safety.acc_main_on = false;

  safety_config ret = {0};
  if (safety_setup.hyundai_longitudinal) {
    if (safety_setup.hyundai_fcev_gas_signal) {
      SET_RX_CHECKS(fcev_long_rx, ret);
    } else {
      SET_RX_CHECKS(long_rx, ret);
    }
    if (safety_setup.hyundai_camera_scc) {
      SET_TX_MSGS(camera_long_tx, ret);
    } else {
      SET_TX_MSGS(long_tx, ret);
    }
  } else if (safety_setup.hyundai_camera_scc) {
    ret = BUILD_SAFETY_CFG(camera_rx, camera_tx);
  } else if (safety_setup.hyundai_fcev_gas_signal) {
    ret = BUILD_SAFETY_CFG(fcev_stock_rx, stock_tx);
  } else {
    ret = BUILD_SAFETY_CFG(stock_rx, stock_tx);
  }
  return ret;
}

static bool hyundai_community_fwd_hook(int bus_num, int addr) {
  if (hyundai_community_stock_passthrough()) {
    return false;
  }
  return ((bus_num == 0) && (addr == 0x251)) || ((bus_num == 2) && (addr == 0x340));
}

// This port is compiled by the compatibility test. It is not registered as a Panda mode.
static const safety_hooks hyundai_community_hooks = {
  .init = hyundai_community_init,
  .rx = hyundai_community_rx_hook,
  .tx = hyundai_community_tx_hook,
  .fwd = hyundai_community_fwd_hook,
  .get_counter = hyundai_get_counter,
  .get_checksum = hyundai_get_checksum,
  .compute_checksum = hyundai_compute_checksum,
};
