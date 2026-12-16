#ifndef SAFETY_MODES_HYUNDAI_COMMUNITY_H
#define SAFETY_MODES_HYUNDAI_COMMUNITY_H

#include "opendbc/safety/modes/hyundai.h"

// Opt in explicitly. Loss of BCM_PO_11 must never select MAIN instead of LFA.
#define HYUNDAI_COMMUNITY_MAIN 0x1000U
#define HYUNDAI_COMMUNITY_LFA  0x2000U
#define HYUNDAI_COMMUNITY_STEERING (HYUNDAI_COMMUNITY_MAIN | HYUNDAI_COMMUNITY_LFA)
// The stock longitudinal button handler is disabled in this mode. Use a
// value outside the CLU11 button codes for a confirmed release.
#define HYUNDAI_COMMUNITY_RELEASED 0x80U

static bool hyundai_community_independent(void) {
  return (safety_setup.current_safety_param & HYUNDAI_COMMUNITY_STEERING) != 0U;
}

// Classic CAN with factory SCC. Keep the relay check for the camera's
// LFAHDA_MFC, but forward its original payload and reject host replacements.
#define HYUNDAI_COMMUNITY_TX(scc_bus) \
  {0x340, 0,         8, .check_relay = true, .disable_static_blocking = true}, \
  {0x4F1, (scc_bus), 4, .check_relay = false}, \
  {0x485, 0,         4, .check_relay = true, .disable_static_blocking = true},

// Keep SCC11 first: MAIN freshness uses its existing per-copy RX timestamp.
#define HYUNDAI_COMMUNITY_COMMON_RX(bus) \
  {.msg = {{0x420, (bus), 8, 50U, .ignore_checksum = true, .ignore_counter = true, .ignore_quality_flag = true}}}, \
  HYUNDAI_COMMON_RX_CHECKS

#define HYUNDAI_COMMUNITY_RX(bus) \
  HYUNDAI_COMMUNITY_COMMON_RX(bus) \
  HYUNDAI_WHL_SPD_TCS_RX_CHECKS \
  HYUNDAI_SCC12_ADDR_CHECK(bus)

// Independent profiles also check TCS13 and SCC12 quality. BCM_PO_11 is
// last so MAIN-only cars can omit it without changing SCC11's index.
#define HYUNDAI_COMMUNITY_STEERING_RX(bus, extra) \
  HYUNDAI_COMMUNITY_COMMON_RX(bus) \
  {.msg = {{0x386, 0, 8, 100U, .max_counter = 15U, .ignore_quality_flag = true}}}, \
  {.msg = {{0x394, 0, 8, 100U, .max_counter = 7U}}}, \
  {.msg = {{0x421, (bus), 8, 50U, .max_counter = 15U}}}, \
  extra \
  {.msg = {{0x391, 0, 8, 10U, .ignore_checksum = true, .ignore_counter = true, .ignore_quality_flag = true}}},

static bool hyundai_community_quality(const CANPacket_t *msg) {
  if (msg->addr == 0x394U) {
    return (msg->data[5] & 0x18U) == 0U;  // ACCEnable
  }
  // Reject SCC faults, takeover requests and active emergency braking.
  return (msg->addr == 0x421U) && ((msg->data[1] & 0x18U) == 0U) && ((msg->data[1] & 0x60U) != 0x60U) &&
         !GET_BIT(msg, 35U) && !GET_BIT(msg, 54U) && !GET_BIT(msg, 55U);
}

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
  const uint16_t profile = param & HYUNDAI_COMMUNITY_STEERING;
  const uint16_t supported = 1U | 2U | 8U | 256U | limits | HYUNDAI_COMMUNITY_STEERING;
  if ((profile == HYUNDAI_COMMUNITY_STEERING) || ((param & supported) != param) || ((param & limits) == limits) ||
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
  if (profile != 0U) {
    static const RxCheck radar[] = {HYUNDAI_COMMUNITY_STEERING_RX(0, )};
    static const RxCheck camera[] = {HYUNDAI_COMMUNITY_STEERING_RX(2, )};
    static const RxCheck radar_fcev[] = {HYUNDAI_COMMUNITY_STEERING_RX(0, HYUNDAI_FCEV_GAS_ADDR_CHECK)};
    static const RxCheck camera_fcev[] = {HYUNDAI_COMMUNITY_STEERING_RX(2, HYUNDAI_FCEV_GAS_ADDR_CHECK)};
    if (safety_setup.hyundai_fcev_gas_signal) {
      cfg.rx_checks = safety_setup.hyundai_camera_scc ? camera_fcev : radar_fcev;
      cfg.rx_checks_len = RX_CHECKS_LEN(radar_fcev);
    } else {
      cfg.rx_checks = safety_setup.hyundai_camera_scc ? camera : radar;
      cfg.rx_checks_len = RX_CHECKS_LEN(radar);
    }
    if (profile == HYUNDAI_COMMUNITY_MAIN) {
      cfg.rx_checks_len--;
    }
  }
  return cfg;
}

static bool hyundai_community_ready(void) {
  bool ready = !safety.safety_rx_checks_invalid && !safety.relay_malfunction && !safety.brake_pressed &&
               !safety.regen_braking && !safety.steering_disengage;
  for (int i = 0; i < safety_setup.current_safety_config.rx_checks_len; i++) {
    const RxStatus *rx = &safety.rx_status[i];
    if (!rx->msg_seen || !rx->valid_checksum || !rx->valid_quality_flag || (rx->wrong_counters != 0) ||
        (safety_get_ts_elapsed(safety_ts, rx->last_timestamp) >= 250000U)) {
      ready = false;
    }
  }
  return ready;
}

// Expire the previous grant before a late SCC11 can overwrite its timestamp.
static void hyundai_community_expire_main(void) {
  if (safety.acc_main_on && (safety_get_ts_elapsed(safety_ts, safety.rx_status[0].last_timestamp) >= 1000000U)) {
    safety.acc_main_on = false;
    safety.hyundai_last_button_interaction = HYUNDAI_PREV_BUTTON_SAMPLES;
    exit_controls();
  }
  if (hyundai_community_independent() && !hyundai_community_ready()) {
    // Only a subsequent valid CLU11 can clear a held CANCEL.
    if (safety.cruise_button_prev == HYUNDAI_COMMUNITY_RELEASED) {
      safety.cruise_button_prev = 0U;
    }
    safety.hyundai_last_button_interaction = HYUNDAI_PREV_BUTTON_SAMPLES;
    exit_controls();
  }
}

// In independent mode only the selected button can grant lateral control.
// Zero at boot or after a fault requires a released sample before a press.
static void hyundai_common_engagement_check(const CANPacket_t *msg, bool main_prev) {
  const bool lfa = GET_FLAG(safety_setup.current_safety_param, HYUNDAI_COMMUNITY_LFA);
  const bool clu = msg_matches(msg, 0x4F1U, 0U);
  const bool button = lfa ? msg_matches(msg, 0x391U, 0U) : clu;
  const bool pressed = button && GET_BIT(msg, lfa ? 4U : 3U);
  const bool rising = pressed && (safety.cruise_button_prev == HYUNDAI_COMMUNITY_RELEASED);
  if (msg->addr == 0x421U) {
    safety.cruise_engaged_prev = (msg->data[1] & 0x60U) != 0U;
  } else if (!clu) {
    hyundai_rx_hook(msg);
  }
  if (clu) {
    safety.hyundai_last_button_interaction = safety_min_uint8(safety.hyundai_last_button_interaction + 1U, HYUNDAI_PREV_BUTTON_SAMPLES);
    if ((msg->data[0] & 7U) == HYUNDAI_BTN_CANCEL) {
      safety.cruise_button_prev = HYUNDAI_BTN_CANCEL;
    } else if (safety.cruise_button_prev == HYUNDAI_BTN_CANCEL) {
      safety.cruise_button_prev = 0U;
    }
  }
  if (!hyundai_community_ready() || (safety.cruise_button_prev == HYUNDAI_BTN_CANCEL)) {
    safety.hyundai_last_button_interaction = HYUNDAI_PREV_BUTTON_SAMPLES;
    exit_controls();
    return;
  }
  if (button) {
    safety.cruise_button_prev = pressed ? 0U : HYUNDAI_COMMUNITY_RELEASED;
  }
  if (!safety.acc_main_on) {
    exit_controls();
    if (!lfa && rising && ((msg->data[0] & 7U) == 0U)) {
      safety.hyundai_last_button_interaction = 0U;
    }
  } else if (lfa && rising) {
    if (safety.controls_allowed) {
      exit_controls();
    } else {
      enter_controls();
    }
  } else if (!lfa && !main_prev && (safety.hyundai_last_button_interaction < HYUNDAI_PREV_BUTTON_SAMPLES)) {
    safety.hyundai_last_button_interaction = HYUNDAI_PREV_BUTTON_SAMPLES;
    enter_controls();
  }
}

static void hyundai_community_rx_hook(const CANPacket_t *msg) {
  const bool main_prev = safety.acc_main_on;
  if (msg_matches(msg, 0x420U, safety_setup.hyundai_camera_scc ? 2U : 0U)) {
    safety.acc_main_on = GET_BIT(msg, 0U);
  }
  if (hyundai_community_independent()) {
    hyundai_common_engagement_check(msg, main_prev);
    return;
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
  if (hyundai_community_independent()) {
    if (msg->addr == 0x4F1U) {
      // Only adjust an already active factory SCC. A lateral grant alone
      // cannot start cruise, and SET must not carry either MAIN switch.
      if ((msg->data[0] & 7U) == HYUNDAI_BTN_SET) {
        return ((msg->data[0] & 0x1FU) == HYUNDAI_BTN_SET) && safety.acc_main_on &&
               safety.cruise_engaged_prev && safety.controls_allowed && safety.heartbeat_engaged &&
               !safety.brake_pressed && !safety.regen_braking && (safety.cruise_button_prev != HYUNDAI_BTN_CANCEL) &&
               hyundai_community_ready();
      }
      return safety.acc_main_on && ((msg->data[0] & 0xFU) == HYUNDAI_BTN_CANCEL) && hyundai_tx_hook(msg);
    }
    if (!safety.heartbeat_engaged) {
      return false;
    }
  }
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
  .get_quality_flag_valid = hyundai_community_quality,
};

#endif  // SAFETY_MODES_HYUNDAI_COMMUNITY_H
