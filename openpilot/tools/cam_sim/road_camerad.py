"""Synthetic NV12 road frames for the PC camera viewer."""
import numpy as np


class RoadFrameGenerator:
  def __init__(self, width: int, height: int):
    self.width = width
    self.height = height

    yy, xx = np.indices((height, width), dtype=np.int32)
    horizon = int(height * 0.42)
    self.horizon = horizon

    center = width // 2
    lower = np.maximum(1, yy - horizon)
    road_scale = np.maximum(1, height - horizon)
    half_width = (lower * width) // (road_scale * 2) + width // 12

    self.road_region = (yy >= horizon) & (np.abs(xx - center) <= half_width)

    lane_width = np.maximum(3, lower // 42)
    lane_offset = np.maximum(8, lower // 5)
    self.left_lane = self.road_region & (np.abs(xx - (center - lane_offset)) <= lane_width)
    self.right_lane = self.road_region & (np.abs(xx - (center + lane_offset)) <= lane_width)
    self.grid_y = self.road_region & (((yy - horizon) % 92) < np.maximum(2, lower // 120))

    uv_h = height // 2
    self.uv = np.empty((uv_h, width), dtype=np.uint8)
    self.uv[:, 0::2] = 112
    self.uv[:, 1::2] = 142

  def frame(self, frame_id: int) -> bytes:
    y = np.empty((self.height, self.width), dtype=np.uint8)
    y[:self.horizon] = 108
    y[self.horizon:] = 56
    y[self.road_region] = 82

    y[self.left_lane] = 226
    y[self.right_lane] = 226
    if frame_id % 2 == 0:
      y[self.grid_y] = 114

    band = (frame_id * 7) % max(1, self.width)
    y[:, band:band + 4] = np.maximum(y[:, band:band + 4], 140)

    return np.concatenate((y.ravel(), self.uv.ravel())).tobytes()
