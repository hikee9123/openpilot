import numpy as np
import pytest
from tinygrad import Context, Tensor

from openpilot.selfdrive.modeld.dashboard_compile import make_detector_jit


def test_mapped_input_updates_the_same_tensor():
  from tinygrad import Device
  from tinygrad_repo.examples.openpilot.helpers import allocate_inputs
  from openpilot.selfdrive.modeld.traffic_model import mapped_input

  shape = (1, 3, 8, 8)
  inputs = allocate_inputs({"images": (shape, "float32", Device.DEFAULT)})
  view = mapped_input(inputs["images"])
  if view is None:
    assert Device.DEFAULT != "QCOM"
    return
  for value in (0., 1., .5):
    frame = np.full(shape, value, dtype=np.float32)
    np.copyto(view, frame)
    np.testing.assert_array_equal(inputs["images"].numpy(), frame)


@pytest.mark.parametrize("field,channels", [("output", 13), ("heads", 66), ("heads", 67)])
def test_transposed_output_survives_capture_and_replay(field, channels):
  # All five ONNX graphs end in a channels-first to channels-last transpose.
  with Context(OPENPILOT_HACKS=1):
    run = make_detector_jit(lambda inputs: {field: inputs["images"].permute(0, 2, 1)})
    for offset in range(3):
      raw = np.arange(channels * 10, dtype=np.float32).reshape(1, channels, 10) + offset
      buffer = Tensor(np.zeros((1, 10, channels), dtype=np.float32)).realize()
      run(output_buffers={field: buffer}, images=Tensor(raw).realize())
      np.testing.assert_array_equal(buffer.numpy(), raw.transpose(0, 2, 1))


@pytest.mark.parametrize("channels,kernel,stride,width", [(16, 1, 1, 10), (96, 3, 1, 13), (32, 3, 2, 20)])
def test_qcom_convolution_matches_reference(channels, kernel, stride, width):
  from tinygrad import Device
  if Device.DEFAULT != "QCOM":
    pytest.skip("requires C3X Adreno")
  from openpilot.selfdrive.modeld.dashboard_qcom import conv

  rng = np.random.default_rng(12)
  image = rng.standard_normal((1, channels, width, width)).astype(np.float16).astype(np.float32)
  weights = rng.standard_normal((16, channels, kernel, kernel)).astype(np.float16).astype(np.float32)
  bias = rng.standard_normal(16).astype(np.float32)
  pad = kernel // 2
  padded = np.pad(image, ((0, 0), (0, 0), (pad, pad), (pad, pad)))
  patches = np.lib.stride_tricks.sliding_window_view(padded, (kernel, kernel), axis=(2, 3))[:, :, ::stride, ::stride]
  expected = np.einsum("bcyxij,ocij->boyx", patches, weights) + bias[None, :, None, None]
  with Context(IMAGE=0, OPENPILOT_HACKS=0):
    actual = conv(Tensor(image), Tensor(weights), Tensor(bias), strides=(stride, stride), pads=(pad,) * 4, dilations=(1, 1))
    np.testing.assert_allclose(actual.numpy(), expected, atol=.001, rtol=.001)
