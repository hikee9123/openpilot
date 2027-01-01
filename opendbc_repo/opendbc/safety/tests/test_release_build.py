#!/usr/bin/env python3
import subprocess
import tempfile
import unittest
from pathlib import Path

from opendbc.safety.tests.libsafety.libsafety_py import _build_libsafety
from opendbc.safety.tests.test_globals import ROOT, SRC


class TestBuild(unittest.TestCase):
  def test_development_build(self):
    _build_libsafety(release=False)

  def test_release_build(self):
    _build_libsafety(release=True)

  def test_community_stock_hda_forwarding(self):
    source = SRC + """
#include <assert.h>
#include <string.h>
#include "opendbc/safety/modes/hyundai_community.h"

static uint32_t now = 1000U;
uint32_t microsecond_timer_get(void) { return now; }

static void divergent_transform(CANPacket_t *msg, int destination_bus) {
  (void)destination_bus;
  if (safety.acc_main_on) {
    msg->data[2] |= 0x10U;
  }
}

int main(void) {
  const uint16_t params[] = {0U, 1U, 2U, 8U, 10U};
  for (unsigned int i = 0U; i < sizeof(params) / sizeof(params[0]); i++) {
    assert(set_safety_hooks(24U, params[i]) == 0);
    assert(safety_a.setup.current_safety_mode == SAFETY_HYUNDAI_COMMUNITY);
    assert(safety_b.setup.current_safety_mode == SAFETY_HYUNDAI_COMMUNITY);
    assert(safety_a.setup.current_safety_param == params[i]);
    assert(safety_b.setup.current_safety_param == params[i]);
    assert(safety_a.setup.current_hooks == &hyundai_community_hooks);
    assert(safety_b.setup.current_hooks == &hyundai_community_hooks);
    assert(safety_a.setup.hyundai_ev_gas_signal == ((params[i] & 1U) != 0U));
    assert(safety_a.setup.hyundai_hybrid_gas_signal == ((params[i] & 3U) == 2U));
    assert(safety_a.setup.hyundai_camera_scc == ((params[i] & 8U) != 0U));
  }
  assert(set_safety_hooks(65535U, 0U) == -1);
  assert(set_safety_hooks(24U, 2U) == 0);
  assert(safety_setup.current_hooks == &hyundai_community_hooks);
  CANPacket_t scc_on = {.addr = 0x420U, .data_len_code = 8U, .data = {1U}};
  assert(safety_rx_hook(&scc_on));
  CANPacket_t main_button = {.addr = 0x4F1U, .data_len_code = 4U, .data = {8U, 0U, 0U, 0x10U}};
  assert(safety_rx_hook(&main_button));
  assert(safety.controls_allowed);
  CANPacket_t tx_set = {.addr = 0x4F1U, .data_len_code = 4U, .data = {2U}};
  assert(safety_tx_hook(&tx_set));
  CANPacket_t cancel = {.addr = 0x4F1U, .data_len_code = 4U, .data = {12U, 0U, 0U, 0x20U}};
  assert(safety_rx_hook(&cancel));
  assert(!safety.controls_allowed);
  assert(!safety_tx_hook(&tx_set));
  CANPacket_t scc_off = {.addr = 0x420U, .data_len_code = 8U};
  assert(safety_rx_hook(&scc_off));
  main_button.data[3] = 0x30U;
  assert(safety_rx_hook(&main_button));
  assert(!safety.controls_allowed);
  assert(safety_rx_hook(&scc_on));
  assert(!safety.controls_allowed);
  main_button.data[0] = 0U;
  main_button.data[3] = 0x40U;
  assert(safety_rx_hook(&main_button));
  main_button.data[0] = 8U;
  main_button.data[3] = 0x50U;
  assert(safety_rx_hook(&main_button));
  assert(safety.controls_allowed);
  assert(safety_tx_hook(&tx_set));
  CANPacket_t brake = {.addr = 0x394U, .data_len_code = 8U, .data = {0U, 0x20U, 0U, 0U, 0U, 0x40U, 0U, 0U}};
  brake.data[6] = hyundai_community_compute_checksum(&brake);
  assert(safety_rx_hook(&brake));
  assert(safety.brake_pressed && !safety.controls_allowed);
  assert(!safety_tx_hook(&tx_set));
  main_button.data[0] = 0U;
  main_button.data[3] = 0x60U;
  assert(safety_rx_hook(&main_button));
  main_button.data[0] = 8U;
  main_button.data[3] = 0x70U;
  assert(safety_rx_hook(&main_button));
  assert(!safety.controls_allowed);
  brake.data[1] = 0x40U;
  brake.data[5] = 0U;
  brake.data[6] = hyundai_community_compute_checksum(&brake);
  assert(safety_rx_hook(&brake));
  assert(safety_rx_hook(&scc_off));
  assert(safety_rx_hook(&scc_on));
  assert(!safety.controls_allowed && !safety_tx_hook(&tx_set));
  main_button.data[0] = 0U;
  main_button.data[3] = 0x80U;
  assert(safety_rx_hook(&main_button));
  main_button.data[0] = 8U;
  main_button.data[3] = 0x90U;
  assert(safety_rx_hook(&main_button));
  assert(safety.controls_allowed && safety_tx_hook(&tx_set));
  assert(set_safety_hooks(24U, 2U) == 0);

  CANPacket_t hda = {.addr = 0x485U, .bus = 2U, .data_len_code = 4U, .data = {0x12U, 0x34U, 0x46U, 0x78U}};
  const uint8_t original[4] = {0x12U, 0x34U, 0x46U, 0x78U};
  assert(safety_fwd_hook(2, hda.addr) == 0);
  assert(!safety_tx_hook(&hda));
  assert(safety_fwd_transform(&hda, 0));
  assert(memcmp(hda.data, original, sizeof(original)) == 0);

  CANPacket_t scc11 = {.addr = 0x420U, .data_len_code = 8U, .data = {1U}};
  assert(safety_rx_hook(&scc11));
  assert(safety_fwd_hook(2, hda.addr) == 0);
  assert(safety_fwd_transform(&hda, 0));
  assert(memcmp(hda.data, original, sizeof(original)) == 0);
  CANPacket_t scc12 = {.addr = 0x421U, .data_len_code = 8U, .data = {0U, 0x20U}};
  scc12.data[7] = 1U;
  scc12.data[7] |= hyundai_community_compute_checksum(&scc12) << 4;
  assert(safety_rx_hook(&scc12));
  safety_heartbeat(true);
  assert(safety_fwd_transform(&hda, 2));
  assert(memcmp(hda.data, original, sizeof(original)) == 0);
  hda.bus = 0U;
  assert(safety_fwd_transform(&hda, 0));
  assert(memcmp(hda.data, original, sizeof(original)) == 0);
  hda.bus = 2U;
  assert(safety_fwd_transform(&hda, 0));
  assert(hda.data[0] == original[0] && hda.data[1] == original[1]);
  assert(hda.data[2] == (original[2] | 0x10U) && hda.data[3] == original[3]);
  hda.data[2] = original[2];
  safety_heartbeat(false);
  assert(safety_fwd_transform(&hda, 0));
  assert(memcmp(hda.data, original, sizeof(original)) == 0);
  safety_heartbeat(true);
  now += 100000U;
  assert(safety_fwd_transform(&hda, 0));
  assert(memcmp(hda.data, original, sizeof(original)) == 0);
  hda.bus = 0U;
  assert(!safety_tx_hook(&hda));

  now += 1000000U;
  assert(safety_fwd_hook(2, hda.addr) == 0);
  safety_a.state.relay_malfunction = true;
  safety_b.state.relay_malfunction = true;
  assert(safety_fwd_hook(2, hda.addr) == -1);
  assert(memcmp(hda.data, original, sizeof(original)) == 0);

  safety_hooks divergent = hyundai_community_hooks;
  divergent.fwd_transform = divergent_transform;
  safety_a.setup.current_hooks = &divergent;
  safety_b.setup.current_hooks = &divergent;
  safety_a.state.acc_main_on = true;
  safety_b.state.acc_main_on = false;
  assert(!safety_fwd_transform(&hda, 0));
  assert(safety_redundancy_fault);
  return 0;
}
"""
    with tempfile.TemporaryDirectory() as tmp:
      binary = Path(tmp) / "community_hda"
      for debug in ([], ["-DALLOW_DEBUG"]):
        subprocess.run(["cc", "-std=gnu11", "-Wall", "-Wextra", "-Werror", *debug, "-I", ROOT,
                        "-x", "c", "-", "-o", binary], input=source, text=True, check=True)
        subprocess.run([binary], check=True)


if __name__ == "__main__":
  unittest.main()
