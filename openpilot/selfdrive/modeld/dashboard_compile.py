"""Compile the optional dashboard detectors in the offroad worker only."""
import time

import numpy as np
from tinygrad import Device, TinyJit
from tinygrad.dtype import _to_np_dtype
from tinygrad.nn.onnx import OnnxRunner
from tinygrad_repo.examples.openpilot.helpers import allocate_inputs, dump_pickle, load_pickle


def make_detector_jit(runner):
  @TinyJit(prune=True)
  def run(output_buffers, **inputs):
    for key, value in runner(inputs).items():
      # Keep the final 3-D transpose separate from the flat output store.
      # Otherwise tinygrad's fold_moved_after tries to permute a 1-D buffer.
      output_buffers[key].assign(value.contiguous()).realize()

  return run


def compile_detector(source, target, *, tiled):
  runner = OnnxRunner(source)
  if tiled:
    from openpilot.selfdrive.modeld.dashboard_qcom import conv
    # OnnxRunner initially shares the global op registry. Override only this instance.
    runner.onnx_ops = dict(runner.onnx_ops, Conv=conv)

  def specs(tensors):
    return {key: (tensor.shape, np.dtype(_to_np_dtype(tensor.dtype)).name, Device.DEFAULT) for key, tensor in tensors.items()}

  input_specs = specs(runner.graph_inputs)
  output_specs = specs(runner(allocate_inputs(input_specs)))

  def sample(seed):
    def initialize(arrays):
      images = arrays["images"]
      images[...] = np.random.default_rng(seed).standard_normal(images.shape)

    return allocate_inputs(input_specs, initialize) | {"output_buffers": allocate_inputs(output_specs)}

  # The driving benchmark forces OPENPILOT_HACKS=1, which folds away the
  # contiguous views needed by the detector's texture inputs.
  def benchmark(fxn, *, output_buffers, **inputs):
    fxn(output_buffers=output_buffers, **inputs)
    return next(iter(output_buffers.values())).numpy().copy()

  run = make_detector_jit(runner)
  inputs = sample(42)
  expected = benchmark(run, **inputs)
  for _ in range(2):
    np.testing.assert_equal(benchmark(run, **inputs), expected)
  if np.array_equal(benchmark(run, **sample(43)), expected):
    raise ValueError("Detector output did not change with different input")
  start = time.monotonic()
  result = benchmark(run, **inputs)
  print(f"Detector inference {(time.monotonic() - start) * 1000:.2f} ms")
  np.testing.assert_equal(result, expected)

  dump_pickle({"run": run, "input_specs": input_specs, "output_specs": output_specs}, target)
  loaded = load_pickle(target, out_of_band=True)
  np.testing.assert_equal(benchmark(loaded["run"], **sample(42)), expected)
