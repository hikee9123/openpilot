"""PC-only recipe builder. See selfdrive/modeld/lamp_graphs/README.md for dependencies."""
import argparse
import base64
import gzip
import hashlib
import io
import json
from pathlib import Path
import zipfile

import numpy as np
import onnx
import onnxruntime as ort
import torch
from torch import nn
from ultralytics.nn.modules import block, Conv, DWConv, Concat, Detect
from ultralytics.nn.tasks import DetectionModel

from openpilot.selfdrive.modeld.lamp_models import GRAPHS, SIZE, SOURCES, validate_logits


class Heads(nn.Module):
  def __init__(self, base):
    super().__init__()
    self.base = base

  def forward(self, images):
    return torch.cat([s.flatten(2) for s in self.base(images)[1]], 2).transpose(1, 2)


def split_attention(self, x):
  """Adapt the original YOLOv12 split QK/V checkpoint layout to the newer AAttn module."""
  b, c, h, w = x.shape
  v = self.v(x)
  dims = (b * self.area, h * w // self.area, self.num_heads, self.head_dim)

  def heads(z):
    return z.flatten(2).transpose(1, 2).reshape(dims).transpose(1, 2)

  q, k = self.qk(x).chunk(2, dim=1)
  weights = torch.softmax((heads(q) @ heads(k).transpose(-1, -2)) * (self.head_dim ** -.5), dim=-1)
  result = (weights @ heads(v)).transpose(1, 2).reshape(b, h*w, c).transpose(1, 2).reshape(b, c, h, w)
  return self.proj(result + self.pe(v))


def export(name, data):
  safe = [nn.SiLU, nn.BatchNorm2d, nn.ModuleList, nn.Sequential, nn.Conv2d, nn.Identity, nn.MaxPool2d, nn.Upsample,
          Conv, DWConv, Concat, Detect, DetectionModel, block.A2C2f, block.AAttn, block.ABlock, block.Attention, block.Bottleneck,
          block.C2PSA, block.C2f, block.C3k, block.C3k2, block.DFL, block.PSABlock, block.SPPF]
  with torch.serialization.safe_globals(safe):
    model = torch.load(io.BytesIO(data), map_location="cpu", weights_only=True)["model"].float().eval()
  if name == "turn12":
    for module in model.modules():
      if isinstance(module, block.AAttn):
        module.forward = split_attention.__get__(module)
  classes = ["right", "left", "no_light"] if name == "turn12" else ["BrakeLightOFF", "BrakeLightON"]
  if model.names != dict(enumerate(classes)):
    raise ValueError("Unexpected model classes")
  wrapper = Heads(model).eval()
  x = torch.rand(1, 3, SIZE, SIZE)
  buffer = io.BytesIO()
  with torch.inference_mode():
    wrapper(x)
    torch.onnx.export(wrapper, x, buffer, input_names=["images"], output_names=["heads"], opset_version=17,
                      do_constant_folding=False, dynamo=False)
    graph = buffer.getvalue()
    onnx.checker.check_model(graph)
    session = ort.InferenceSession(graph, providers=["CPUExecutionProvider"])
    for sample in (x, torch.zeros_like(x), torch.full_like(x, 114 / 255)):
      raw = session.run(None, {"images": sample.numpy()})[0]
      np.testing.assert_allclose(raw, wrapper(sample).numpy(), atol=.002, rtol=.001)
    validate_logits(name, raw[0])
  return graph


def strip_weights(graph, data):
  with zipfile.ZipFile(io.BytesIO(data)) as z:
    slots = {z.read(n): n.split("/")[-1] for n in z.namelist() if n.startswith("best/data/")}
  parts = []
  for tensor in onnx.load_from_string(graph).graph.initializer:
    array = onnx.numpy_helper.to_array(tensor)
    half = array.astype("<f2")
    if not np.array_equal(array, half):
      raise ValueError(tensor.name)
    field = tensor.SerializeToString()
    offset = graph.index(field) + field.index(tensor.raw_data)
    parts.append((offset, len(tensor.raw_data), slots[half.tobytes()]))
  segments = []
  previous = 0
  for offset, size, slot in sorted(parts):
    if previous > offset:
      raise ValueError("Overlapping tensors")
    segments.append([base64.b64encode(graph[previous:offset]).decode(), slot])
    previous = offset + size
  segments.append([base64.b64encode(graph[previous:]).decode(), None])
  return gzip.compress(json.dumps(segments, separators=(",", ":")).encode(), compresslevel=9, mtime=0)


def main():
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("name", choices=SOURCES)
  parser.add_argument("source", type=Path)
  parser.add_argument("output", type=Path)
  args = parser.parse_args()
  data = args.source.read_bytes()
  _, size, checksum = SOURCES[args.name]
  if len(data) != size or hashlib.sha256(data).hexdigest() != checksum:
    raise ValueError("Expected the pinned source archive")
  if args.name != "turn12":
    with zipfile.ZipFile(io.BytesIO(data)) as z:
      data = z.read("classifier_train/weights/best.pt")
  torch.set_num_threads(3)
  torch.manual_seed(0)
  graph = export(args.name, data)
  digest = hashlib.sha256(graph).hexdigest()
  if digest != GRAPHS[args.name]:
    raise ValueError(f"Unexpected graph digest {digest}")
  args.output.write_bytes(strip_weights(graph, data))


if __name__ == "__main__":
  main()
