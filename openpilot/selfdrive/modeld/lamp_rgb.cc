#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <arm_neon.h>

// Match traffic_light.prepare's nearest-neighbour sampling and letterbox.
// Return normalized RGB planes directly, without intermediate BGR and UV arrays.
extern "C" bool lamp_rgb(const uint8_t *src, size_t bytes, int width, int height,
                         int stride, int uv_offset, float *rgb, int size) {
  constexpr int side = 320;
  constexpr int plane = side * side;
  if (size != side || width <= 0 || height <= 0 || width % 2 || height % 2 ||
      stride < width || uv_offset < 0 || static_cast<size_t>(stride) * height > static_cast<size_t>(uv_offset) ||
      static_cast<size_t>(uv_offset) + static_cast<size_t>(stride) * (height / 2) > bytes) {
    return false;
  }
  const double scale = static_cast<double>(side) / std::max(width, height);
  const int w = static_cast<int>(width * scale);
  const int h = static_cast<int>(height * scale);
  int col[side];
  for (int x = 0; x < w; ++x) col[x] = static_cast<int>((x + .5) * width / w);
  auto normalize = [](float32x4_t value) {
    const auto max_value = vdupq_n_f32(255.0f);
    return vdivq_f32(vminq_f32(vmaxq_f32(value, vdupq_n_f32(0)), max_value), max_value);
  };
  // Gather a row before vectorizing the colour conversion. Zero the unused
  // lanes in the final block for portrait frames, then overwrite the padding.
  uint8_t ys[side] = {}, us[side] = {}, vs[side] = {};
  auto load = [](const uint8_t *p) {
    return vmovl_u8(vld1_u8(p));
  };
  auto to_float = [](uint16x4_t samples) { return vcvtq_f32_u32(vmovl_u16(samples)); };
  for (int y = 0; y < h; ++y) {
    const int row = static_cast<int>((y + .5) * height / h);
    const auto *luma = src + static_cast<size_t>(row) * stride;
    const auto *uv = src + uv_offset + static_cast<size_t>(row / 2) * stride;
    for (int x = 0; x < w; ++x) {
      ys[x] = luma[col[x]];
      us[x] = uv[col[x] & ~1];
      vs[x] = uv[col[x] | 1];
    }
    auto convert = [&](int i, uint16x4_t yy, uint16x4_t uu, uint16x4_t vv) {
      const auto lum = to_float(yy);
      const auto u = to_float(uu) - 128.0f;
      const auto v = to_float(vv) - 128.0f;
      vst1q_f32(rgb + i, normalize(lum + 1.13983f * v));
      vst1q_f32(rgb + plane + i, normalize(lum - .39465f * u - .58060f * v));
      vst1q_f32(rgb + 2 * plane + i, normalize(lum + 2.03211f * u));
    };
    for (int x = 0; x < w; x += 8) {
      const auto yy = load(ys + x), uu = load(us + x), vv = load(vs + x);
      convert(y * side + x, vget_low_u16(yy), vget_low_u16(uu), vget_low_u16(vv));
      convert(y * side + x + 4, vget_high_u16(yy), vget_high_u16(uu), vget_high_u16(vv));
    }
    for (int c = 0; c < 3; ++c) {
      std::fill_n(rgb + c * plane + y * side + w, side - w, 114.0f / 255.0f);
    }
  }
  for (int c = 0; c < 3; ++c) {
    std::fill_n(rgb + c * plane + h * side, plane - h * side, 114.0f / 255.0f);
  }
  return true;
}
