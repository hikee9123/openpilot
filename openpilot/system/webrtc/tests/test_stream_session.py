import asyncio
import json
import time
from unittest.mock import AsyncMock

import fastcapnp as capnp
from openpilot.common.test import OpenpilotTestCase
from openpilot.common.params import Params
from openpilot.cereal import messaging, log
from teleoprtc.tracks import VIDEO_CLOCK_RATE

from openpilot.system.webrtc.device.messaging import CerealOutgoingMessageProxy, CerealIncomingMessageProxy
from openpilot.system.loggerd.log_upload import UploadDisabled
from openpilot.system.webrtc.webrtcd import ServerState, StreamSession, handle_get_stream, handle_post_notify
from openpilot.system.webrtc.helpers import StreamRequestBody
from openpilot.system.webrtc.device.video import LiveStreamVideoStreamTrack


class TestStreamSession(OpenpilotTestCase):
  def setup_method(self):
    self.params = Params()
    self.params.put_bool("UploadLogs", True, block=True)
    self.loop = asyncio.new_event_loop()

  def teardown_method(self):
    self.loop.stop()
    self.loop.close()

  def test_outgoing_proxy(self, mocker):
    test_msg = log.Event.new_message()
    test_msg.logMonoTime = 123
    test_msg.valid = True
    test_msg.customReservedRawData0 = b"test"
    expected_dict = {"type": "customReservedRawData0", "logMonoTime": 123, "valid": True, "data": "test"}
    expected_json = json.dumps(expected_dict).encode()

    channel = mocker.Mock()
    channel.is_open.return_value = True
    proxy = CerealOutgoingMessageProxy(["customReservedRawData0"])
    def mocked_update(t):
      proxy.sm.update_msgs(0, [test_msg])

    mocker.patch.object(messaging.SubMaster, "update", side_effect=mocked_update)
    proxy.add_channel(channel)

    proxy.update()

    channel.send.assert_called_once_with(expected_json)

  def test_outgoing_proxy_raw(self, mocker):
    pm = messaging.PubMaster(["customReservedRawData0"])
    proxy = CerealOutgoingMessageProxy(["customReservedRawData0"], raw=True)
    channel = mocker.Mock()
    channel.is_open.return_value = True
    channel.max_message_size.return_value = 1024
    proxy.add_channel(channel)

    small = messaging.new_message(None, customReservedRawData0=b"test").to_bytes()
    big = messaging.new_message(None, customReservedRawData0=bytes(2048)).to_bytes()
    pm.send("customReservedRawData0", small)
    pm.send("customReservedRawData0", big)
    proxy.update()

    # raw capnp bytes are passed through, messages bigger than the channel's max are dropped
    channel.send.assert_called_once_with(small)

  def test_incoming_proxy(self, mocker):
    tested_msgs = [
      {"type": "customReservedRawData0", "data": "test"}, # primitive
      {"type": "can", "data": [{"address": 0, "dat": "", "src": 0}]}, # list
      {"type": "testJoystick", "data": {"axes": [0, 0], "buttons": [False]}}, # dict
    ]

    mocked_pubmaster = mocker.MagicMock(spec=messaging.PubMaster)

    proxy = CerealIncomingMessageProxy(mocked_pubmaster)

    for msg in tested_msgs:
      proxy.send(json.dumps(msg).encode())

      mocked_pubmaster.send.assert_called_once()
      mt, md = mocked_pubmaster.send.call_args.args
      msg_type = msg["type"]
      assert isinstance(msg_type, str)
      assert mt == msg_type
      assert isinstance(md, capnp._DynamicStructBuilder)
      assert hasattr(md, msg_type)

      mocked_pubmaster.reset_mock()

  def test_livestream_track(self, mocker):
    fake_msg = messaging.new_message("livestreamCabinEncodeData")

    config = {"receive.return_value": fake_msg.to_bytes()}
    mocker.patch("msgq.SubSocket", spec=True, **config)
    track = LiveStreamVideoStreamTrack("driver")

    assert track.id.startswith("driver")

    for i in range(5):
      packet = self.loop.run_until_complete(track.recv())
      if i == 0:
        start_ns = time.monotonic_ns()
        start_pts = packet.pts
      assert abs(i + packet.pts - (start_pts + (((time.monotonic_ns() - start_ns) * VIDEO_CLOCK_RATE) // 1_000_000_000))) < 450 #5ms
      assert bytes(packet) == b""

  def test_stream_rejects_non_json_content_type(self):
    response = self.loop.run_until_complete(handle_get_stream(ServerState(), b"{}", "text/plain"))

    assert response == (415, b'{"error": "unsupported media type"}', "application/json; charset=utf-8")

  def test_disabled_stream_and_notify(self, mocker):
    self.params.put_bool("UploadLogs", False, block=True)
    state = ServerState()
    session = mocker.patch("openpilot.system.webrtc.webrtcd.StreamSession")
    response = self.loop.run_until_complete(handle_get_stream(state, b"{}", "application/json"))
    assert response[0] == 403
    session.assert_not_called()
    response = self.loop.run_until_complete(handle_post_notify(state, {"data": "private"}))
    assert response[0] == 403

  def test_disable_during_stream(self, mocker):
    mocker.patch("openpilot.system.webrtc.webrtcd._default_route_ip", return_value=None)
    builder = mocker.patch("teleoprtc.builder.WebRTCAnswerBuilder")
    stream = builder.return_value.stream.return_value
    stream.wait_for_connection = AsyncMock()
    stream.has_messaging_channel.return_value = False
    stream.wait_for_disconnection = asyncio.Event().wait
    stream.stop = AsyncMock()
    session = StreamSession(StreamRequestBody("offer", [], False))

    async def check():
      session.start()
      await asyncio.sleep(0)
      self.params.put_bool("UploadLogs", False, block=True)
      assert session.run_task is not None
      done, _ = await asyncio.wait([session.run_task], timeout=2)
      assert session.run_task in done
      stream.stop.assert_awaited_once()

    self.loop.run_until_complete(check())

  def test_disabled_outgoing_messages_and_video(self, mocker):
    channel = mocker.Mock()
    channel.is_open.return_value = True
    channel.max_message_size.return_value = 1024
    mocker.patch.object(messaging, "sub_sock")
    mocker.patch.object(messaging, "drain_sock_raw", return_value=[b"private"])
    sm = mocker.patch.object(messaging, "SubMaster").return_value
    sm.updated = {"logMessage": True}
    sm.logMonoTime = {"logMessage": 1}
    sm.valid = {"logMessage": True}
    sm.__getitem__.return_value = "private"
    proxies = [CerealOutgoingMessageProxy(["logMessage"], raw=raw) for raw in (True, False)]
    track = LiveStreamVideoStreamTrack("road")
    frame = mocker.Mock()
    frame.which.return_value = "livestreamNarrowRoadEncodeData"
    frame.livestreamNarrowRoadEncodeData.idx.flags = 0
    frame.livestreamNarrowRoadEncodeData.header = b""
    frame.livestreamNarrowRoadEncodeData.data = b"video"
    mocker.patch.object(messaging, "recv_one_or_none", return_value=frame)
    self.params.put_bool("UploadLogs", False, block=True)
    for proxy in proxies:
      proxy.add_channel(channel)
      proxy.update()
    channel.send.assert_not_called()
    with self.assertRaises(UploadDisabled):
      self.loop.run_until_complete(track.recv())
