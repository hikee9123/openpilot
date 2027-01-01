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

  def test_hyundai_community_header(self):
    source = SRC + """
#include <assert.h>
#include "opendbc/safety/modes/hyundai_community.h"

static uint32_t now = 1000U;
uint32_t microsecond_timer_get(void) { return now; }

static void receive_scc12(CANPacket_t *msg, uint8_t mode, uint8_t counter) {
  msg->data[1] = mode << 5;
  msg->data[7] = counter;
  msg->data[7] |= hyundai_compute_checksum(msg) << 4;
  assert(safety_rx_hook(msg));
}

int main(void) {
  assert(set_safety_hooks(24U, 2U) == -1);
  assert(set_safety_hooks(SAFETY_HYUNDAI, 2U) == 0);
  safety_a.setup.current_hooks = &hyundai_community_hooks;
  safety_a.setup.current_safety_config = hyundai_community_hooks.init(2U);
  safety_b = safety_a;
  assert(safety_fwd_hook(2, 0x340U) == 0);

  CANPacket_t bits = {.addr = 0x4F1U, .data_len_code = 4U, .data = {8U, 0U, 0U, 0x10U}};
  CANPacket_t scc11 = {.addr = 0x420U, .data_len_code = 8U, .data = {1U}};
  CANPacket_t scc12 = {.addr = 0x421U, .data_len_code = 8U};
  assert(safety_rx_hook(&bits));
  assert(safety_rx_hook(&scc11));
  assert(safety_fwd_hook(2, 0x340U) == -1);
  assert(safety_fwd_hook(2, 0x485U) == 0);
  receive_scc12(&scc12, 1U, 1U);
  assert(!safety.controls_allowed);

  receive_scc12(&scc12, 0U, 2U);
  bits.data[0] = HYUNDAI_BTN_SET;
  bits.data[3] = 0x20U;
  assert(safety_rx_hook(&bits));
  receive_scc12(&scc12, 1U, 3U);
  assert(safety.controls_allowed);
  assert(!safety_tx_hook(&bits));
  bits.data[0] = 8U | HYUNDAI_BTN_RESUME;
  assert(!safety_tx_hook(&bits));

  CANPacket_t brake = {.addr = 0x394U, .data_len_code = 8U, .data = {0U, 0x20U, 0U, 0U, 0U, 0x40U}};
  brake.data[6] = hyundai_compute_checksum(&brake);
  assert(safety_rx_hook(&brake));
  assert(!safety.controls_allowed);
  brake.data[1] = 0x40U;
  brake.data[5] = 0U;
  brake.data[6] = hyundai_compute_checksum(&brake);
  assert(safety_rx_hook(&brake));

  receive_scc12(&scc12, 0U, 4U);
  bits.data[0] = HYUNDAI_BTN_RESUME;
  bits.data[3] = 0x30U;
  assert(safety_rx_hook(&bits));
  receive_scc12(&scc12, 1U, 5U);
  assert(safety.controls_allowed);

  bits.data[0] = HYUNDAI_BTN_CANCEL;
  bits.data[3] = 0x40U;
  assert(safety_rx_hook(&bits));
  assert(!safety.controls_allowed);
  receive_scc12(&scc12, 1U, 6U);
  assert(!safety.controls_allowed);

  now += 1000000U;
  bits.data[0] = HYUNDAI_BTN_RESUME;
  assert(!safety_tx_hook(&bits));
  assert(safety_fwd_hook(2, 0x340U) == 0);
  assert(!safety_redundancy_fault);
  return 0;
}
"""
    with tempfile.TemporaryDirectory() as tmp:
      binary = Path(tmp) / "community"
      subprocess.run(["cc", "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-I", ROOT,
                      "-x", "c", "-", "-o", binary], input=source, text=True, check=True)
      subprocess.run([binary], check=True)


if __name__ == "__main__":
  unittest.main()
