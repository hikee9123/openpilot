"""Offroad-only installer for optional dashboard detectors. Never changes the driving model."""
import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

from openpilot.common.basedir import BASEDIR
from openpilot.selfdrive.modeld.lamp_models import GRAPHS, SIZE, SOURCES, assemble
from openpilot.selfdrive.modeld.model_selection import STOCK, QCOM_FLAGS, TINYGRAD, build_id, digest

LOG = logging.getLogger(__name__)
CACHE = Path("/data/traffic_models")
RELEASE = "https://github.com/turingmotors/openlenda/releases/download/v0.1.0"
MODELS = {
  "nano": (3679870, "f2faf4ac620e9892dce07630f2aa33a079b0f6b96683fc0d8047fcfd8a188fbd"),
  "tiny": (20189062, "eac63059349c35ff8d095dd0b5c2926e21247bfba41f61d092f6dece8965e918"),
}
MODULE = "openpilot.selfdrive.modeld.traffic_model"


def selected(settings):
  return "tiny" if settings["SignalTiny"] else "nano"


def artifact(name):
  if name not in MODELS and name not in GRAPHS:
    raise ValueError(name)
  return CACHE / f"{name}.pkl"


def fingerprint(name):
  return {"source": GRAPHS[name] if name in GRAPHS else MODELS[name][1], "compiler": build_id(STOCK)}


def prepared(name):
  path = artifact(name)
  return path.is_file() and path.with_suffix(".json").is_file() and not path.with_suffix(".failed").exists()


def verified_path(name):
  path = artifact(name)
  record = json.loads(path.with_suffix(".json").read_text())
  if record != dict(fingerprint(name), sha256=digest(path)):
    raise ValueError("Recompile traffic model")
  return path


def fetch(name):
  if name in SOURCES:
    url, size, _ = SOURCES[name]
    sha = GRAPHS[name]
  else:
    url = f"{RELEASE}/openlenda_{name}.onnx"
    size, sha = MODELS[name]
  path = CACHE / f"{name}.onnx"
  if path.is_file() and digest(path) == sha:
    return
  temp = path.with_suffix(".part")
  try:
    with urllib.request.urlopen(url, timeout=30) as response:
      data = response.read(size + 1)
    temp.write_bytes(assemble(name, data) if name in GRAPHS else data)
    if len(data) != size or digest(temp) != sha:
      raise ValueError("Detector checksum mismatch")
    temp.replace(path)
  finally:
    temp.unlink(missing_ok=True)


def load_detector(path, name=None):
  import numpy as np
  from tinygrad_repo.examples.openpilot.helpers import allocate_inputs, load_pickle

  jit = load_pickle(path, out_of_band=True)
  lamp = name in GRAPHS
  size = SIZE if lamp else 416
  output = "heads" if lamp else "output"
  output_shape = (1, 2100, 67 if name == "turn12" else 66) if lamp else (1, 3549, 13)
  for key, field, shape in (("input_specs", "images", (1, 3, size, size)), ("output_specs", output, output_shape)):
    specs = jit[key]
    if set(specs) != {field} or tuple(specs[field][0]) != shape or np.dtype(specs[field][1]) != np.float32:
      raise ValueError("Unexpected detector tensor layout")
  outputs = allocate_inputs(jit["output_specs"])

  def infer(image):
    inputs = allocate_inputs(jit["input_specs"], lambda arrays: np.copyto(arrays["images"], image))
    jit["run"](output_buffers=outputs, **inputs)
    result = outputs[output].numpy()[0]
    if not np.isfinite(result).all() or (not lamp and np.any((result[:, 4:] < 0) | (result[:, 4:] > 1))):
      raise ValueError("Invalid detector output")
    return result

  sample = infer(np.full((1, 3, size, size), 114 / 255 if lamp else 114, dtype=np.float32))
  if lamp:
    from openpilot.selfdrive.modeld.lamp_models import validate_logits
    validate_logits(name, sample)
  return infer


class SignalCompiler:
  def __init__(self, allowed):
    self.allowed = allowed
    self.worker: threading.Thread | None = None
    self.cancel = threading.Event()
    self.status = "idle"
    self.name = None

  @property
  def busy(self):
    return self.worker is not None and self.worker.is_alive()

  def start(self, name):
    if self.busy or (name not in MODELS and name not in GRAPHS) or not self.allowed():
      return
    self.name = name
    self.cancel.clear()
    self.worker = threading.Thread(target=self._run, args=(name,), daemon=True, name="signal-compile")
    self.worker.start()

  def _run(self, name):
    from openpilot.selfdrive.modeld.model_make import drop_priority
    path = artifact(name)
    temp = path.with_suffix(".tmp")
    deadline = time.monotonic() + 1800

    def check():
      if self.cancel.is_set() or not self.allowed() or time.monotonic() >= deadline:
        raise InterruptedError

    try:
      drop_priority()
      CACHE.mkdir(mode=0o700, parents=True, exist_ok=True)
      env = os.environ | dict(flag.split("=") for flag in QCOM_FLAGS.split())
      for key in ("DEBUG", "BEAM", "NOOPT"):
        if not env.get(key, "").isdigit():
          env.pop(key, None)
      env["PYTHONPATH"] = os.pathsep.join((str(TINYGRAD), BASEDIR, env.get("PYTHONPATH", "")))
      expected = fingerprint(name)
      check()
      temp.unlink(missing_ok=True)
      with (CACHE / "compile.log").open("w") as log:
        for step in ("download", "compile", "validate"):
          self.status = step
          check()
          cmd = [sys.executable, "-m", MODULE, str(os.getpid()), step, name]
          with subprocess.Popen(cmd, cwd=BASEDIR, env=env, stdout=log, stderr=subprocess.STDOUT) as proc:
            try:
              while proc.poll() is None:
                check()
                time.sleep(.2)
            finally:
              if proc.poll() is None:
                proc.kill()
            if proc.returncode:
              raise RuntimeError(step)
      if fingerprint(name) != expected:
        raise ValueError("Compiler changed")
      record = path.with_suffix(".json.tmp")
      record.write_text(json.dumps(dict(expected, sha256=digest(temp))))
      check()
      temp.replace(path)
      record.replace(path.with_suffix(".json"))
      path.with_suffix(".failed").unlink(missing_ok=True)
      self.status = "ready"
    except InterruptedError:
      self.status = "cancelled"
    except Exception:
      LOG.exception("Signal model preparation failed")
      self.status = "failed"
    finally:
      temp.unlink(missing_ok=True)
      path.with_suffix(".json.tmp").unlink(missing_ok=True)


if __name__ == "__main__":
  import ctypes
  _, parent, job, model = sys.argv
  if ctypes.CDLL(None).prctl(1, signal.SIGKILL, 0, 0, 0) != 0 or os.getppid() != int(parent):
    raise SystemExit("Supervisor unavailable")
  target = artifact(model).with_suffix(".tmp")
  if job == "download":
    fetch(model)
  elif job == "compile":
    source = CACHE / f"{model}.onnx"
    if digest(source) != fingerprint(model)["source"]:
      raise SystemExit("Wrong model checksum")
    os.execv(sys.executable, [sys.executable, str(TINYGRAD / "examples/openpilot/compile_onnx.py"),
                              str(source), str(target), "--out-of-band", "--benchmark-runs", "1"])
  elif job == "validate":
    load_detector(target, model)
  else:
    raise SystemExit("Unknown operation")
