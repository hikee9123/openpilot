import json
import unittest
from unittest.mock import patch

from openpilot.system.ui.lib import wifi_manager as wifi


class NetworkdSocket:
  def __init__(self):
    self.requests = []
    self.replies = []
    self.closed = False

  def connect(self, path):
    pass

  def send(self, data):
    self.requests.append(json.loads(data))
    return len(data)

  def recv(self, size):
    if not self.replies:
      raise BlockingIOError
    return self.replies.pop(0)

  def close(self):
    self.closed = True

  def reply(self, networks=(), **state):
    self.replies.append(json.dumps({"seen": len(self.requests), "networks": networks, **state}).encode())


APS = [["1", "-68", "[WPA2-PSK-CCMP]", "Home"], ["2", "-52", "[ESS]", "Phone"]]


class TestWifiManager(unittest.TestCase):
  def setUp(self):
    self.clock = self.enterContext(patch("time.monotonic", return_value=0.0))
    self.enterContext(patch.object(wifi, "Params", None))
    self.agnos = self.enterContext(patch.object(wifi, "AGNOS"))
    self.agnos.exists.return_value = False
    self.path = self.enterContext(patch.object(wifi, "SOCKET"))
    self.path.exists.return_value = True
    transport = self.enterContext(patch.object(wifi, "socket", AF_UNIX=1, SOCK_SEQPACKET=5, SOCK_NONBLOCK=2048))
    self.first, self.second = NetworkdSocket(), NetworkdSocket()
    transport.socket.side_effect = [self.first, self.second]
    self.manager = wifi.WifiManager()
    self.updates = []
    self.manager.add_callbacks(networks_updated=lambda nets: self.updates.append([n.ssid for n in nets]))

  def tick(self, now):
    self.clock.return_value = now
    self.manager.process_callbacks()

  def test_missing_service_retries_at_intervals_then_recovers(self):
    self.path.exists.return_value = False
    for frame in range(60):
      self.tick(frame / 60)
    self.assertEqual(self.path.exists.call_count, 1)
    self.tick(13)
    self.assertEqual(self.manager.scan_status, wifi.ScanStatus.UNAVAILABLE)
    self.path.exists.return_value = True
    self.tick(15)
    self.first.reply(APS)
    self.tick(16)
    self.assertEqual(self.updates, [["Phone", "Home"]])

  def test_empty_reply_is_not_a_dead_service(self):
    self.tick(0)
    self.first.reply()
    self.tick(1)
    self.assertEqual(self.manager.scan_status, wifi.ScanStatus.SCANNING)
    self.tick(13)
    self.assertEqual(self.manager.scan_status, wifi.ScanStatus.EMPTY)
    self.assertFalse(self.first.closed)
    self.first.reply(APS)
    self.tick(14)
    self.assertEqual(self.manager.scan_status, wifi.ScanStatus.READY)
    self.first.reply()
    self.tick(15)
    self.assertEqual(self.manager.scan_status, wifi.ScanStatus.EMPTY)

  def test_service_starting_late_gets_a_full_reply_window(self):
    self.path.exists.return_value = False
    self.tick(0)
    self.path.exists.return_value = True
    self.tick(13)
    self.assertEqual(self.manager.scan_status, wifi.ScanStatus.SCANNING)
    self.first.reply(APS)
    self.tick(14)
    self.assertEqual(self.manager.scan_status, wifi.ScanStatus.READY)

  def test_refused_connection_and_retry(self):
    with patch.object(self.first, "connect", side_effect=ConnectionRefusedError):
      self.tick(0)
      self.tick(1)
    self.assertTrue(self.first.closed)
    self.assertFalse(self.second.requests)
    self.tick(2)
    self.second.reply(APS)
    self.tick(3)
    self.assertEqual(self.updates, [["Phone", "Home"]])

  def test_invalid_reply_does_not_crash_the_ui(self):
    self.tick(0)
    self.first.replies.append(b"{")
    self.tick(1)
    self.assertTrue(self.first.closed)
    self.tick(3)
    self.second.reply(APS)
    self.tick(4)
    self.assertEqual(self.updates, [["Phone", "Home"]])

  def test_stale_reply_does_not_cancel_timeout(self):
    self.tick(0)
    self.first.reply(APS, seen=0)
    self.tick(13)
    self.assertEqual(self.updates, [])
    self.assertTrue(self.first.closed)
    self.assertEqual(self.manager.scan_status, wifi.ScanStatus.TIMEOUT)
    self.tick(15)
    self.assertEqual(self.manager.scan_status, wifi.ScanStatus.TIMEOUT)
    self.second.reply(APS)
    self.tick(16)
    self.assertEqual(self.updates, [["Phone", "Home"]])

  def test_disconnection_clears_stale_results_and_ip(self):
    self.tick(0)
    self.first.reply(APS, ssid="Home", connected=True, ip="192.0.2.1")
    self.tick(1)
    self.first.replies.append(b"")
    self.tick(2)
    self.assertEqual(self.updates, [["Home", "Phone"], []])
    self.assertEqual(self.manager.ipv4_address, "")
    self.assertIsNone(self.manager.connected_ssid)

  def test_retry_bypasses_delay_and_sends_only_active(self):
    self.path.exists.return_value = False
    self.tick(0)
    self.path.exists.return_value = True
    self.manager.rescan()
    self.assertEqual(self.first.requests, [["active", True]])
    self.first.reply(APS)
    self.tick(0.1)
    self.assertEqual(self.updates, [["Phone", "Home"]])

  def test_device_diagnostics(self):
    self.path.exists.return_value = False
    self.agnos.exists.return_value = True
    with patch.object(wifi, "WLAN") as wlan, patch.object(wifi, "VERSION") as version:
      version.read_text.return_value = "20.8\n"
      self.tick(13)
      self.assertEqual(self.manager.scan_status, wifi.ScanStatus.LEGACY)
      version.read_text.return_value = "21\n"
      wlan.exists.return_value = False
      self.tick(16)
      self.assertEqual(self.manager.scan_status, wifi.ScanStatus.NO_DEVICE)
      wlan.exists.return_value = True
      self.tick(19)
      self.assertEqual(self.manager.scan_status, wifi.ScanStatus.UNAVAILABLE)

  def test_no_supplicant_is_not_an_empty_scan(self):
    self.agnos.exists.return_value = True
    with patch.object(wifi, "WLAN"), patch.object(wifi, "VERSION"), patch.object(wifi, "WPA_CTRL") as ctrl:
      ctrl.exists.return_value = False
      self.tick(0)
      self.first.reply()
      self.tick(13)
      self.assertEqual(self.manager.scan_status, wifi.ScanStatus.UNAVAILABLE)
      ctrl.exists.return_value = True
      self.tick(16)
      self.assertEqual(self.manager.scan_status, wifi.ScanStatus.EMPTY)

  def test_reconnect_does_not_replay_password_or_activate_hidden_panel(self):
    self.tick(0)
    self.manager.connect_to_network("Home", "test-password")
    self.manager.set_active(False)
    self.first.replies.append(b"")
    self.tick(1)
    self.tick(3)
    self.assertEqual(self.second.requests, [["active", False]])
