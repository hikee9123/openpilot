"""Offline IG HEV comparison of recorded status flags against hikee9123/master cd985e751.

Pass consecutive local rlog.zst files from one route in chronological order.
Only recorded faults are counted. A different camera response cannot be inferred.
"""
import argparse
import json
from collections import Counter
from pathlib import Path

import zstandard

MAIN_TIMEOUT_NS = 1_000_000_000  # HYUNDAI_COMMUNITY_SCC11_TIMEOUT
LOOKBACK_NS = 200_000_000


def read_frames(paths):
  from openpilot.cereal import log

  for path in paths:
    with path.open("rb") as source, zstandard.ZstdDecompressor().stream_reader(source) as stream:
      data = stream.read()
    for event in log.Event.read_multiple_bytes(data):
      if event.which() == "can":
        for frame in event.can:
          if frame.address in (0x420, 0x251, 0x340):
            yield event.logMonoTime, frame.address, frame.src, frame.dat


def review(frames):
  counts = Counter(confirmed_mdps=0, active_status_differences=0, availability_differences=0,
                   camera_fault_edges=0, faults_after_active_echo=0, invalid_frames=0)
  main_until = 0
  last_active = last_camera = None
  previous_fault = False
  previous_time = 0
  for now, address, src, data in frames:
    if now < previous_time:
      raise ValueError("Log timestamps moved backwards. Check route and segment order.")
    previous_time = now
    if now >= main_until:
      last_active = last_camera = None
    if (address, src) == (0x420, 0):
      main_until = now + MAIN_TIMEOUT_NS if len(data) == 8 and data[0] & 1 else 0
    elif now < main_until and (address, src) == (0x251, 130):
      # Panda's transmit echo to the camera. Exclude host requests and bus 0 input.
      if len(data) != 8 or (sum(data) - data[3]) % 256 != data[3]:
        counts["invalid_frames"] += 1
        continue
      counts["confirmed_mdps"] += 1
      # Compare only the two fixed status flags in cd985e751 create_mdps12.
      # No replacement CAN payload is generated.
      if data[1] & 0x20:
        counts["active_status_differences"] += 1
        last_active = now
      if not data[1] & 0x10:
        counts["availability_differences"] += 1
    elif now < main_until and (address, src) == (0x340, 2):
      if len(data) != 8 or (sum(data) - data[6]) % 256 != data[6]:
        counts["invalid_frames"] += 1
        last_camera = None
        continue
      fault = bool(data[3] & 0x10)
      if last_camera is not None and now - last_camera <= 30_000_000 and fault and not previous_fault:
        counts["camera_fault_edges"] += 1
        if last_active is not None and now - last_active <= LOOKBACK_NS:
          counts["faults_after_active_echo"] += 1
      previous_fault = fault
      last_camera = now
  return counts


if __name__ == "__main__":
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("logs", nargs="+", type=Path)
  print(json.dumps(review(read_frames(parser.parse_args().logs)), indent=2))
