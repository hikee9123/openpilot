"""Build static 320px ONNX graphs from pinned numeric storages. Never unpickle downloaded checkpoints."""
import base64
import gzip
import hashlib
import io
import json
from pathlib import Path
import zipfile

BRAKE_URL = "https://huggingface.co/Sawanparuthipqr/brakeLight_detection_models/resolve/ea54c0d683f792684ca1ed9c9cc507fb41f5549a/Yolo"
TURN_REPO = "https://raw.githubusercontent.com/HsuYuHao00953141/DL2024_Team6_Turn-Signal-Detection-for-Vehicles"
TURN_URL = f"{TURN_REPO}/5cc5828bc839d484a8680dd3d1285b7000c4a6ff/YOLOv12_training_result/weights/best.pt"
SOURCES = {
  "brake8": (f"{BRAKE_URL}/yolov8n_dir.zip", 19262644, "004f7995754cd1290c6c08e89433a1c8ac849a8e390eeb8e529040813ddc7eed"),
  "brake11": (f"{BRAKE_URL}/yolo11n_dir.zip", 17763494, "d2851e91ddae51f7eaaed114309a19c1f670b5f174954bb786c353e7132f9fa6"),
  "turn12": (TURN_URL, 5446563, "806cfdb6d224d74dad3d156a989322eb35ef135c7cce86d4f402530ee2f167e9"),
}
GRAPHS = {
  "brake8": "fd6e21b84bbd3b28c0a9c46979f1986e9e4e58cfac1df31570d43ada724ec3cc",
  "brake11": "14d771405a336adbb23330410ec56de8905090d9b0e153087a55d19fcae68cbb",
  "turn12": "eeae132d5f64adb8585b384632d32eccecb7c44766e82837917bc18eef4de657",
}
SIZE = 320


def validate_logits(name, sample):
  """Compare DFL and class channels across all three strides against FP32 ONNX Runtime."""
  import numpy as np
  reference = {
    "brake8": [[7.351, -9.455, -9.789], [3.137, -7.976, -7.592], [2.050, -6.871, -6.608]],
    "brake11": [[6.068, -8.221, -9.088], [2.032, -8.352, -8.212], [2.597, -6.648, -6.750]],
    "turn12": [[3.406, -14.282, -14.323, -14.286], [-.759, -12.542, -12.132, -12.669], [1.319, -11.317, -10.628, -11.045]],
  }
  observed = sample[[0, 1906, 2050]]
  if not np.allclose(np.concatenate((observed[:, :1], observed[:, 64:]), axis=1), reference[name], rtol=.04, atol=.25):
    raise ValueError("Rear lamp warmup differs from reference")


def brake_name(settings):
  return "brake11" if settings["RearBrake11"] else "brake8"


def enabled_models(settings):
  if not settings["ShowCarTracking"] or not settings["RearLamps"]:
    return []
  return ([brake_name(settings)] if settings["RearBrakeAI"] else []) + (["turn12"] if settings["RearTurnAI"] else [])


def assemble(name: str, data: bytes) -> bytes:
  import numpy as np
  _, size, checksum = SOURCES[name]
  if len(data) != size or hashlib.sha256(data).hexdigest() != checksum:
    raise ValueError("Rear lamp source checksum mismatch")
  if name != "turn12":
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
      data = archive.read("classifier_train/weights/best.pt")
  # Each local recipe alternates fixed protobuf bytes with a numbered FP16 storage from the original ZIP.
  recipe = Path(__file__).with_name("lamp_graphs") / f"{name}.json.gz"
  with gzip.open(recipe, "rt", encoding="ascii") as f:
    parts = json.load(f)
  output = bytearray()
  with zipfile.ZipFile(io.BytesIO(data)) as checkpoint:
    for chunk, slot in parts:
      output.extend(base64.b64decode(chunk, validate=True))
      if slot is not None:
        values = np.frombuffer(checkpoint.read(f"best/data/{int(slot)}"), dtype="<f2")
        output.extend(values.astype("<f4").tobytes())
  if hashlib.sha256(output).hexdigest() != GRAPHS[name]:
    raise ValueError("Rear lamp ONNX checksum mismatch")
  return bytes(output)
