#ifndef SAFETY_MODES_HYUNDAI_COMMUNITY_H
#define SAFETY_MODES_HYUNDAI_COMMUNITY_H

#include "opendbc/safety/modes/hyundai.h"

// Classic CAN with factory SCC. Keep the relay check for the camera's
// LFAHDA_MFC, but forward its original payload and reject host replacements.
#define HYUNDAI_COMMUNITY_TX(scc_bus) \
  {0x340, 0,         8, .check_relay = true, .disable_static_blocking = true}, \
  {0x4F1, (scc_bus), 4, .check_relay = false}, \
  {0x485, 0,         4, .check_relay = true, .disable_static_blocking = true},

// Keep SCC11 first: MAIN freshness uses its existing per-copy RX timestamp.
#define HYUNDAI_COMMUNITY_RX(bus) \
  {.msg = {{0x420, (bus), 8, 50U, .ignore_checksum = true, .ignore_counter = true, .ignore_quality_flag = true}}}, \
  HYUNDAI_COMMON_RX_CHECKS \
  HYUNDAI_WHL_SPD_TCS_RX_CHECKS \
  HYUNDAI_SCC12_ADDR_CHECK(bus)

static safety_config hyundai_community_init(uint16_t param) {
  static const CanMsg radar_tx[] = {HYUNDAI_COMMUNITY_TX(0)};
  static const CanMsg camera_tx[] = {HYUNDAI_COMMUNITY_TX(2)};
  static const RxCheck radar_rx[] = {HYUNDAI_COMMUNITY_RX(0)};
  static const RxCheck camera_rx[] = {HYUNDAI_COMMUNITY_RX(2)};
  static const RxCheck radar_fcev_rx[] = {HYUNDAI_COMMUNITY_RX(0) HYUNDAI_FCEV_GAS_ADDR_CHECK};
  static const RxCheck camera_fcev_rx[] = {HYUNDAI_COMMUNITY_RX(2) HYUNDAI_FCEV_GAS_ADDR_CHECK};

  // Unsupported configurations allow stock forwarding only, with no host TX.
  const uint16_t gas = param & (1U | 2U | 256U);
  const uint16_t limits = 64U | 512U;
  const uint16_t supported = 1U | 2U | 8U | 256U | limits;
  if (((param & supported) != param) || ((param & limits) == limits) ||
      ((gas != 0U) && (gas != 1U) && (gas != 2U) && (gas != 256U))) {
    return (safety_config){0};
  }

  hyundai_common_init(param);
  safety_setup.hyundai_legacy = false;
  safety_config cfg;
  if (safety_setup.hyundai_camera_scc) {
    cfg = BUILD_SAFETY_CFG(camera_rx, camera_tx);
    if (safety_setup.hyundai_fcev_gas_signal) {
      SET_RX_CHECKS(camera_fcev_rx, cfg);
    }
  } else {
    cfg = BUILD_SAFETY_CFG(radar_rx, radar_tx);
    if (safety_setup.hyundai_fcev_gas_signal) {
      SET_RX_CHECKS(radar_fcev_rx, cfg);
    }
  }
  return cfg;
}

// Expire the previous grant before a late SCC11 can overwrite its timestamp.
static void hyundai_community_expire_main(void) {
  if (safety.acc_main_on && (safety_get_ts_elapsed(safety_ts, safety.rx_status[0].last_timestamp) >= 1000000U)) {
    safety.acc_main_on = false;
    safety.hyundai_last_button_interaction = HYUNDAI_PREV_BUTTON_SAMPLES;
    exit_controls();
  }
}

static void hyundai_community_rx_hook(const CANPacket_t *msg) {
  if (msg_matches(msg, 0x420U, safety_setup.hyundai_camera_scc ? 2U : 0U)) {
    safety.acc_main_on = GET_BIT(msg, 0U);
  }
  hyundai_rx_hook(msg);
  const bool clu = msg_matches(msg, 0x4F1U, 0U);
  const bool cancel = clu && ((msg->data[0] & 7U) == HYUNDAI_BTN_CANCEL);
  // Only SET/RES can qualify the next SCC rising edge. generic_rx_checks()
  // handles disengagement on brake press after the mode's RX hook.
  if (!safety.acc_main_on || cancel || safety.brake_pressed || (clu && GET_BIT(msg, 3U))) {
    safety.hyundai_last_button_interaction = HYUNDAI_PREV_BUTTON_SAMPLES;
  }
  if (!safety.acc_main_on || cancel) {
    exit_controls();
  }
}

static bool hyundai_community_tx_hook(const CANPacket_t *msg) {
  hyundai_community_expire_main();
  return safety.acc_main_on && (msg->addr != 0x485U) && hyundai_tx_hook(msg);
}

static bool hyundai_community_fwd_hook(int bus_num, int addr) {
  hyundai_community_expire_main();
  return safety.acc_main_on && (bus_num == 2) && (addr == 0x340);
}

static const safety_hooks hyundai_community_hooks = {
  .init = hyundai_community_init,
  .rx = hyundai_community_rx_hook,
  .tx = hyundai_community_tx_hook,
  .fwd = hyundai_community_fwd_hook,
  .get_counter = hyundai_get_counter,
  .get_checksum = hyundai_get_checksum,
  .compute_checksum = hyundai_compute_checksum,
};

#endif  // SAFETY_MODES_HYUNDAI_COMMUNITY_H
