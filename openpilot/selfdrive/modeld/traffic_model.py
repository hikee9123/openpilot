"""Offroad-only installer for optional dashboard detectors. Never changes the driving model."""
import contextlib
import errno
import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from openpilot.common.basedir import BASEDIR
from openpilot.selfdrive.modeld.dashboard_bundle import ALL_MODELS, checked_bundle, expected as model_info, prepare_source, require_space
from openpilot.selfdrive.modeld.lamp_models import GRAPHS, SIZE
from openpilot.selfdrive.modeld.model_selection import STOCK, QCOM_FLAGS, TINYGRAD, build_id, digest

LOG = logging.getLogger(__name__)
CACHE = Path("/data/traffic_models")
MODULE = "openpilot.selfdrive.modeld.traffic_model"
TILED_MODELS = frozenset(("tiny", *GRAPHS))
KERNEL_VERSION = "adreno-tile-v1"


def selected(settings):
  return "tiny" if settings["SignalTiny"] else "nano"


def artifact(name):
  if name not in ALL_MODELS:
    raise ValueError(name)
  return CACHE / f"{name}.pkl"


def fingerprint(name, compiler=None):
  return {"source": model_info(name)[1], "compiler": compiler or build_id(STOCK)}


def prepared(name):
  path = artifact(name)
  if path.with_suffix(".failed").exists() or not path.is_file():
    return False
  try:
    record = json.loads(path.with_suffix(".json").read_text())
    return (isinstance(record, dict) and record.get("source") == model_info(name)[1] and path.stat().st_size > 0
            and (name not in TILED_MODELS or path.with_suffix(".kernel").read_text() == f'{KERNEL_VERSION} {record.get("sha256")}'))
  except (ValueError, OSError):
    return False


def verified_path(name, compiler=None):
  path = artifact(name)
  if not prepared(name):
    raise ValueError("Missing or invalid detector")
  record = json.loads(path.with_suffix(".json").read_text())
  if record != dict(fingerprint(name, compiler), sha256=digest(path)):
    raise ValueError("Recompile dashboard model")
  return path


def fetch(name):
  return prepare_source(name, CACHE)


def mapped_input(tensor):
  import numpy as np

  # as_memoryview() can return a detached copy. Only use a real host mapping.
  view = tensor.uop.buffer._host_mv()
  if view is None or view.readonly:
    return None
  return np.frombuffer(view, dtype=np.float32).reshape(tensor.shape)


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
  # Each observer calls infer serially. Reading the result synchronizes the GPU
  # before the next frame overwrites the persistent input buffer.
  reusable = allocate_inputs(jit["input_specs"]) if (name or path.stem) in TILED_MODELS else None
  mapped = mapped_input(reusable["images"]) if reusable is not None else None

  def infer(image):
    if mapped is None:
      inputs = allocate_inputs(jit["input_specs"], lambda arrays: np.copyto(arrays["images"], image))
    else:
      np.copyto(mapped, image)
      inputs = reusable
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
    self.queue: tuple[str, ...] = ()
    self.results: dict[str, str] = {}
    self.bundled: dict[str, bool] = {}
    self.checked: dict[str, str] = {}
    self.stamps: dict[str, tuple] = {}
    self.scan_pending = True

  @property
  def busy(self):
    return self.worker is not None and self.worker.is_alive()

  def open(self):
    if not self.busy:
      self.results = {}
      self.name = None
      self.status = "idle"
    self.scan_pending = True

  @staticmethod
  def _stamp(name):
    path = artifact(name)
    if path.with_suffix(".failed").exists():
      raise ValueError("Detector failed at runtime")
    files = [path, path.with_suffix(".json")]
    if name in TILED_MODELS:
      files.append(path.with_suffix(".kernel"))
    return tuple((s.st_mtime_ns, s.st_ctime_ns, s.st_size) for s in map(Path.stat, files))

  def _mark_ready(self, name):
    self.stamps[name] = self._stamp(name)
    self.checked[name] = "ready"

  def ready(self, name):
    # Avoid reading metadata or hashing compiled models on every UI frame.
    try:
      return self.checked.get(name) == "ready" and self.stamps.get(name) == self._stamp(name)
    except (OSError, ValueError):
      return False

  def refresh(self):
    if self.scan_pending and not self.busy and self.allowed():
      self.scan_pending = False
      self.name = None
      self.worker = threading.Thread(target=self._inspect, daemon=True, name="detector-check")
      self.worker.start()

  def _inspect(self):
    from openpilot.selfdrive.modeld.model_make import drop_priority
    drop_priority()
    # Never hash large models on the UI thread. Compute the shared build ID once per pass.
    compiler = None
    for name in ALL_MODELS:
      if not self.allowed():
        self.scan_pending = True
        return
      self.bundled[name] = checked_bundle(name) is not None
      path = artifact(name)
      if not path.is_file() and not path.with_suffix(".failed").exists():
        self.checked[name] = "missing"
        continue
      try:
        if compiler is None:
          compiler = build_id(STOCK)
        verified_path(name, compiler)
        self._mark_ready(name)
      except (OSError, ValueError):
        self.checked[name] = "invalid"

  def start(self, name):
    self.start_batch((name,))

  def start_batch(self, names):
    queue = tuple(names)
    if self.busy or not queue or any(n not in ALL_MODELS for n in queue) or not self.allowed():
      return
    self.queue = queue
    self.results = {}
    self.name = queue[0]
    self.status = "check"
    self.cancel.clear()
    self.worker = threading.Thread(target=self._batch, daemon=True, name="detector-compile")
    self.worker.start()

  def _batch(self):
    for name in self.queue:
      self.name = name
      self._run(name)
      self.results[name] = self.status
      if self.status in ("cancelled", "storage"):
        break
    self.scan_pending = True

  def _run(self, name):
    from openpilot.selfdrive.modeld.model_make import drop_priority
    path = artifact(name)
    temp = path.with_suffix(".tmp")
    record = path.with_suffix(".json.tmp")
    kernel = path.with_suffix(".kernel.tmp")
    deadline = time.monotonic() + 1800

    def check():
      if self.cancel.is_set() or not self.allowed() or time.monotonic() >= deadline:
        raise InterruptedError

    try:
      drop_priority()
      check()
      self.status = "check"
      expected = fingerprint(name)
      try:
        verified_path(name, expected["compiler"])
      except (OSError, ValueError):
        self.checked[name] = "invalid" if path.exists() else "missing"
      else:
        check()
        self._mark_ready(name)
        self.status = "reused"
        return

      CACHE.mkdir(mode=0o700, parents=True, exist_ok=True)
      temp.unlink(missing_ok=True)
      record.unlink(missing_ok=True)
      # The old artifact remains available while ONNX, JIT buffers and the new artifact coexist.
      require_space(CACHE, 4 * model_info(name)[0])
      env = os.environ | dict(flag.split("=") for flag in QCOM_FLAGS.split())
      for key in ("DEBUG", "BEAM", "NOOPT"):
        if not env.get(key, "").isdigit():
          env.pop(key, None)
      env["PYTHONPATH"] = os.pathsep.join((str(TINYGRAD), BASEDIR, env.get("PYTHONPATH", "")))
      mode = "w" if not self.results else "a"
      with (CACHE / "compile.log").open(mode) as log:
        for step in ("download", "compile", "validate"):
          self.status = step
          check()
          print(name, step, file=log, flush=True)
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
              require_space(CACHE, 0)
              raise RuntimeError(step)
      check()
      if not temp.stat().st_size or fingerprint(name) != expected:
        raise ValueError("Invalid artifact or compiler changed")
      checksum = digest(temp)
      record.write_text(json.dumps(dict(expected, sha256=checksum)))
      # Older UI processes compare the whole JSON object. Bind the kernel
      # revision to this artifact separately so they can still load it.
      if name in TILED_MODELS:
        kernel.write_text(f"{KERNEL_VERSION} {checksum}")
      check()
      temp.replace(path)
      if name in TILED_MODELS:
        kernel.replace(path.with_suffix(".kernel"))
      record.replace(path.with_suffix(".json"))
      path.with_suffix(".failed").unlink(missing_ok=True)
      self._mark_ready(name)
      self.status = "ready"
    except InterruptedError:
      self.status = "cancelled"
    except Exception as e:
      LOG.exception("Dashboard model preparation failed: %s", name)
      self.status = "storage" if isinstance(e, OSError) and e.errno == errno.ENOSPC else "failed"
    finally:
      for partial in (temp, record, kernel, path.with_suffix(".part")):
        with contextlib.suppress(OSError):
          partial.unlink(missing_ok=True)


if __name__ == "__main__":
  import ctypes
  _, parent, job, model = sys.argv
  if ctypes.CDLL(None).prctl(1, signal.SIGKILL, 0, 0, 0) != 0 or os.getppid() != int(parent):
    raise SystemExit("Supervisor unavailable")
  target = artifact(model).with_suffix(".tmp")
  if job == "download":
    print(model, fetch(model), flush=True)
  elif job == "compile":
    source = CACHE / f"{model}.onnx"
    if digest(source) != model_info(model)[1]:
      raise SystemExit("Wrong model checksum")
    # The custom kernel owns texture layout. Disable automatic image fusion and
    # view folding only in this child, before tinygrad and its workers import.
    if model in TILED_MODELS:
      os.environ.update(IMAGE="0", OPENPILOT_HACKS="0")
    from openpilot.selfdrive.modeld.dashboard_compile import compile_detector
    compile_detector(source, target, tiled=model in TILED_MODELS)
  elif job == "validate":
    load_detector(target, model)
  else:
    raise SystemExit("Unknown operation")
