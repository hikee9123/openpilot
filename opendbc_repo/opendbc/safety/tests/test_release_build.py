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

  def test_community_forwarding(self):
    source = SRC + """
#include <assert.h>
#include <string.h>
#include "opendbc/safety/modes/hyundai_community.h"

static uint32_t now = 1000U;
uint32_t microsecond_timer_get(void) { return now; }

static void check_main_transition(uint8_t scc_bus) {
  CANPacket_t scc11 = {.addr = 0x420U, .bus = scc_bus, .data_len_code = 8U};
  CANPacket_t main = {.addr = 0x4F1U, .data_len_code = 4U, .data = {8U, 0U, 0U, 0x10U}};
  CANPacket_t resume = {.addr = 0x4F1U, .bus = scc_bus, .data_len_code = 4U, .data = {1U}};
  CANPacket_t mdps = {.addr = 0x251U, .bus = 2U, .data_len_code = 8U};
  CANPacket_t lkas = {.addr = 0x340U, .data_len_code = 8U, .data = {0U, 0U, 0U, 4U}};

  // Before SCC11 and on timeout only the camera supplies LKAS11.
  assert(safety_fwd_hook(2, 0x340) == 0);
  assert(!safety_tx_hook(&lkas));
  assert(safety_fwd_hook(0, 0x251) == 2);
  assert(safety_rx_hook(&scc11));
  assert(safety_fwd_hook(2, 0x340) == -1);
  assert(safety_tx_hook(&lkas));

  assert(safety_rx_hook(&main));
  assert(!safety.controls_allowed);
  scc11.data[0] = 1U;
  assert(safety_rx_hook(&scc11));
  assert(safety.controls_allowed);
  assert(safety_fwd_hook(2, 0x340) == -1);
  assert(safety_fwd_hook(0, 0x251) == 2);
  assert(!safety_tx_hook(&mdps));
  lkas.data[2] = 1U;
  lkas.data[3] = 12U;
  assert(safety_tx_hook(&lkas));

  scc11.data[0] = 0U;
  assert(safety_rx_hook(&scc11));
  assert(!safety.controls_allowed);
  assert(safety_fwd_hook(0, 0x251) == 2);
  assert(!safety_tx_hook(&mdps));
  assert(safety_fwd_hook(2, 0x340) == -1);
  assert(!safety_tx_hook(&resume));
  assert(!safety_tx_hook(&lkas));
  lkas.data[3] = 4U;
  assert(!safety_tx_hook(&lkas));  // torque without request
  lkas.data[2] = 0U;
  lkas.data[3] = 12U;
  assert(!safety_tx_hook(&lkas));  // zero torque with request set
  lkas.data[3] = 20U;
  assert(!safety_tx_hook(&lkas));  // fault bit set
  lkas.data[3] = 4U;
  assert(safety_tx_hook(&lkas));

  scc11.data[0] = 1U;
  assert(safety_rx_hook(&scc11));
  now += 999999U;
  assert(safety_fwd_hook(2, 0x340) == -1);
  assert(safety_tx_hook(&lkas));
  now++;
  assert(safety_fwd_hook(2, 0x340) == 0);
  assert(!safety_tx_hook(&lkas));
  assert(safety_fwd_hook(0, 0x251) == 2);
  scc11.data[0] = 0U;
  assert(safety_rx_hook(&scc11));
  assert(safety_fwd_hook(2, 0x340) == -1);
  assert(safety_tx_hook(&lkas));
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
    check_main_transition((params[i] & 8U) ? 2U : 0U);
  }
  assert(set_safety_hooks(65535U, 0U) == -1);
  assert(set_safety_hooks(24U, 2U) == 0);
  assert(safety_setup.current_hooks == &hyundai_community_hooks);
  CANPacket_t cancel = {.addr = 0x4F1U, .data_len_code = 4U, .data = {4U, 0U, 0U, 0x10U}};
  assert(safety_rx_hook(&cancel));
  assert(!safety.controls_allowed && !safety.cruise_engaged_prev);
  assert(set_safety_hooks(24U, 2U) == 0);

  CANPacket_t hda = {.addr = 0x485U, .bus = 2U, .data_len_code = 4U, .data = {0x12U, 0x34U, 0x56U, 0x78U}};
  const uint8_t original[4] = {0x12U, 0x34U, 0x56U, 0x78U};
  assert(safety_fwd_hook(2, hda.addr) == 0);
  assert(!safety_tx_hook(&hda));
  assert(memcmp(hda.data, original, sizeof(original)) == 0);

  CANPacket_t scc11 = {.addr = 0x420U, .data_len_code = 8U, .data = {1U}};
  assert(safety_rx_hook(&scc11));
  assert(safety_fwd_hook(2, hda.addr) == 0);
  assert(memcmp(hda.data, original, sizeof(original)) == 0);
  hda.bus = 0U;
  assert(!safety_tx_hook(&hda));

  now += 1000000U;
  assert(safety_fwd_hook(2, hda.addr) == 0);
  safety_a.state.relay_malfunction = true;
  safety_b.state.relay_malfunction = true;
  assert(safety_fwd_hook(2, hda.addr) == -1);
  assert(safety_fwd_hook(0, 0x251) == -1);
  assert(memcmp(hda.data, original, sizeof(original)) == 0);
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
