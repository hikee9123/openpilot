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

    CANPacket_t main_msg = {.addr = 0x420U, .bus = safety_a.setup.hyundai_camera_scc ? 2U : 0U, .data_len_code = 8U};
    CANPacket_t mdps = {.addr = 0x251U, .bus = 0U, .data_len_code = 8U, .data = {1U, 2U, 255U, 4U, 5U, 6U, 7U, 8U}};
    CANPacket_t host_mdps = mdps;
    host_mdps.bus = 2U;
    assert(safety_fwd_hook(0, mdps.addr) == 2);
    assert(!safety_tx_hook(&host_mdps));
    for (unsigned int step = 0U; step < 3U; step++) {
      const bool main_on = step == 1U;
      main_msg.data[0] = main_on ? 1U : 0U;
      assert(safety_rx_hook(&main_msg));
      assert(safety_fwd_hook(0, mdps.addr) == (main_on ? -1 : 2));
      assert(safety_tx_hook(&host_mdps) == (main_on && (params[i] != 2U)));
      assert(safety_fwd_hook(0, 0x386) == 2);
      assert(safety_fwd_hook(2, 0x340) == (main_on ? -1 : 0));
      if ((params[i] == 2U) && !main_on) {
        // IG HEV: 최초 OFF와 ON에서 OFF로 전환한 직후 모두 순정 대기·소등·경고를 보존한다.
        const uint8_t icons[] = {1U, 0U, 4U};
        for (unsigned int j = 0U; j < sizeof(icons); j++) {
          CANPacket_t camera = {.addr = 0x340U, .bus = 2U, .data_len_code = 8U};
          camera.data[0] = (icons[j] == 1U) ? 4U : 0U;
          camera.data[1] = (icons[j] == 4U) ? 1U : 0U;
          camera.data[3] = 4U;
          camera.data[4] = (uint8_t)(j << 4);
          camera.data[7] = (icons[j] == 0U) ? 0x18U : (0x10U | icons[j]);
          camera.data[6] = (uint8_t)(camera.data[0] + camera.data[1] + camera.data[3] + camera.data[4] + camera.data[7]);
          const int destination = safety_fwd_hook(2, camera.addr);
          assert(destination == 0);
          assert(safety_rx_hook(&camera));
          CANPacket_t forwarded = camera;
          assert(safety_fwd_transform(&forwarded, destination));
          assert(memcmp(forwarded.data, camera.data, 8U) == 0);
          CANPacket_t host = camera;
          host.bus = 0U;
          assert(!safety_tx_hook(&host));
        }
      }
      if (!main_on) {
        CANPacket_t forwarded = mdps;
        assert(safety_fwd_transform(&forwarded, 2));
        assert(memcmp(forwarded.data, mdps.data, 8U) == 0);
      }
    }
  }
  assert(set_safety_hooks(65535U, 0U) == -1);
  assert(set_safety_hooks(24U, 2U) == 0);
  assert(safety_setup.current_hooks == &hyundai_community_hooks);
  CANPacket_t cancel = {.addr = 0x4F1U, .data_len_code = 4U, .data = {4U, 0U, 0U, 0x10U}};
  assert(safety_rx_hook(&cancel));
  // MAIN OFF에서 CANCEL 입력만으로 제어가 시작되지 않는다.
  assert(!safety.controls_allowed && !safety.cruise_engaged_prev);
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
  // SCC11 수신이 끊기면 MAIN ON 기록이 남아 있어도 순정 전달로 복귀한다.
  assert(safety_fwd_hook(0, 0x251) == 2);
  assert(safety_fwd_hook(2, 0x340) == 0);
  CANPacket_t mdps_tx = {.addr = 0x251U, .bus = 2U, .data_len_code = 8U};
  assert(!safety_tx_hook(&mdps_tx));
  assert(safety_fwd_hook(2, hda.addr) == 0);
  safety_a.state.relay_malfunction = true;
  safety_b.state.relay_malfunction = true;
  assert(safety_fwd_hook(0, 0x251) == -1);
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
