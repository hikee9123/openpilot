"""Offroad compilation of approved integrated models, supervised by the settings UI."""
import logging
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from openpilot.common.basedir import BASEDIR
from openpilot.selfdrive.modeld.model_selection import (MODELS, QCOM_FLAGS, STOCK, TINYGRAD, Selection, artifact, build_id,
                                                      digest, read_state, recover, save_state, source, timestamp, verified)

LOG_PATH = Path("/data/tmp/openpilot_custom_model_compile.log")
TIMEOUT = 2 * 60 * 60
logger = logging.getLogger(__name__)


def log_tail(limit: int = 10) -> list[str]:
  try:
    with LOG_PATH.open("rb") as f:
      f.seek(max(0, f.seek(0, os.SEEK_END) - 32768))
      return [line.strip() for line in f.read().decode(errors="replace").splitlines() if line.strip()][-limit:]
  except OSError:
    return []


def finish_log(line: str) -> None:
  try:
    with LOG_PATH.open("a", encoding="utf-8") as log:
      print(line, file=log)
  except OSError:
    logger.warning("Could not append model log")


def drop_priority() -> None:
  if sys.platform == "linux":
    from openpilot.common.realtime import drop_realtime
    drop_realtime()


def compile_onnx(name: str, output: Path, log, check: Callable, progress: Callable) -> None:
  env = os.environ.copy()
  for key in ("DEBUG", "BEAM", "NOOPT"):
    if not env.get(key, "").isdigit():
      env.pop(key, None)
  for flag in QCOM_FLAGS.split():
    key, value = flag.split("=", 1)
    env[key] = value
  env["PYTHONPATH"] = os.pathsep.join([str(TINYGRAD), BASEDIR, env.get("PYTHONPATH", "")])
  env["PYTHONUNBUFFERED"] = "1"
  # Validate the serialized JIT in a fresh process after the compiler releases GPU memory.
  for task in ("compile", "validate"):
    check()
    if task == "validate":
      progress(80)
      print("Checking model inputs, outputs and recurrent state", file=log)
    cmd = [sys.executable, "-m", "openpilot.selfdrive.modeld.model_make", str(os.getpid()), task, name, str(output)]
    with subprocess.Popen(cmd, cwd=BASEDIR, env=env, stdout=log, stderr=subprocess.STDOUT) as proc:
      try:
        while proc.poll() is None:
          check()
          if task == "compile" and output.exists():
            progress(65)
          time.sleep(0.25)
      finally:
        if proc.poll() is None:
          proc.kill()
      if proc.returncode:
        tail = log_tail()
        raise RuntimeError(tail[-1] if tail else f"{task} exited with code {proc.returncode}")


class ModelCompiler:
  def __init__(self, params, allowed: Callable[[], bool]):
    self.params = params
    self.allowed = allowed
    self.worker: threading.Thread | None = None
    self.cancelled = threading.Event()
    self.started_at = 0.
    self.progress = 0
    self.action = ""
    self.storage_error = False
    recover(params)

  @property
  def busy(self) -> bool:
    return self.worker is not None and self.worker.is_alive()

  def poll(self):
    # Disk state can outlive a worker, including after a failed final Params write.
    if self.busy:
      return read_state(self.params)
    self.worker = None
    state = read_state(self.params)
    if state.status == "running":
      failed = state.failure("storage" if self.storage_error else "restart", "Compilation stopped before completion")
      try:
        save_state(self.params, failed)
        self.storage_error = False
      except (OSError, RuntimeError):
        self.storage_error = True
      return failed
    return state

  def start(self, name: str, action: str = "select") -> None:
    if self.busy or name not in MODELS or not self.allowed() or action not in ("select", "rebuild", "clear"):
      return
    if action == "rebuild" and name == STOCK:
      return
    self.cancelled.clear()
    self.started_at = time.monotonic()
    self.progress = 0
    self.action = action
    self.worker = threading.Thread(target=self._run, args=(name, action), daemon=True, name="model-compile")
    self.worker.start()

  def cancel(self):
    if self.busy and self.progress < 95 and self.action != "clear":
      self.cancelled.set()

  def _progress(self, progress):
    self.progress = progress

  def _run(self, name: str, action: str = "select") -> None:
    deadline = time.monotonic() + TIMEOUT
    self.storage_error = False
    self.progress = 0
    old = read_state(self.params)
    job = replace(old, name="" if action == "clear" else name, status="running", progress=0, started=timestamp(), finished=0, error="", reason="")

    def check():
      if self.cancelled.is_set() or not self.allowed():
        raise InterruptedError("Cancelled or offroad conditions changed")
      if time.monotonic() >= deadline:
        raise TimeoutError("Model compilation timed out")

    try:
      drop_priority()
      save_state(self.params, job)
      check()
      if action == "clear":
        self._clear_unused(old, check)
        return
      cache = old.cache
      if name != STOCK:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with LOG_PATH.open("w", encoding="utf-8", buffering=1) as log:
          cache = self._prepare(old, name, log, check, action == "rebuild")
      self.progress = 95
      check()
      if read_state(self.params) != job:
        raise InterruptedError("Model selection changed")
      # Both the old and new slots remain valid across a power loss before this rename.
      done = replace(job, active=name, previous=old.active, cache=cache, status="success", progress=100, finished=timestamp())
      save_state(self.params, done)
      self.progress = 100
      if name != STOCK:
        finish_log(f"Ready: {name}")
    except Exception as exc:
      if isinstance(exc, InterruptedError):
        reason = "cancel" if self.cancelled.is_set() else "offroad"
      elif isinstance(exc, TimeoutError):
        reason = "timeout"
      elif isinstance(exc, (ValueError, FileNotFoundError)):
        reason = "source"
      elif isinstance(exc, OSError):
        reason = "storage"
      else:
        reason = "validation" if self.progress >= 80 else "compile"
      failed = job.failure(reason, f"{type(exc).__name__}: {exc}")
      if reason == "cancel":
        failed = replace(failed, status="cancelled")
      try:
        if read_state(self.params) in (old, job):
          save_state(self.params, failed)
      except (OSError, RuntimeError):
        self.storage_error = True
      if name != STOCK and action != "clear":
        finish_log(f"{name}: {failed.error}")

  def _clear_unused(self, old: Selection, check: Callable):
    # Deletion is restricted to known generated files. Keep the active slot, stock and all ONNX files.
    for name in MODELS:
      if name == STOCK:
        continue
      check()
      for slot in (0, 1):
        if name != old.active or slot != old.slot(name):
          artifact(name, slot).unlink(missing_ok=True)
      artifact(name).with_suffix(".pkl.tmp").unlink(missing_ok=True)
    check()
    cache = {k: v for k, v in old.cache.items() if k == old.active}
    save_state(self.params, replace(old, cache=cache, reason="cleared", status="idle", error="", name="", progress=0))
    self.progress = 100

  def _prepare(self, old: Selection, name: str, log, check: Callable, force: bool) -> dict:
    print(f"Checking {name}", file=log)
    self.progress = 5
    for model in (STOCK, name):
      if digest(source(model)) != MODELS[model][1]:
        raise ValueError(f"ONNX checksum mismatch: {model}. Check Git LFS.")
      check()

    self.progress = 15
    if not force and verified(old, name):
      print("Using verified cache", file=log)
      return old.cache

    build = build_id(name)
    slot = 1 - old.slot(name) if name in old.cache else 0
    target = artifact(name, slot)
    temp = artifact(name).with_suffix(".pkl.tmp")
    temp.unlink(missing_ok=True)
    try:
      check()
      print("Compiling and testing with tinygrad", file=log)
      self.progress = 25
      compile_onnx(name, temp, log, check, self._progress)
      check()
      self.progress = 90
      if temp.stat().st_size == 0 or build != build_id(name):
        raise RuntimeError("Empty output or stock build changed")
      entry = {"build": build, "sha256": digest(temp), "slot": slot}
      check()
      with temp.open("r+b") as f:
        os.fsync(f.fileno())
      temp.replace(target)
      if sys.platform == "linux":
        fd = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
          os.fsync(fd)
        finally:
          os.close(fd)
      return old.cache | {name: entry}
    finally:
      temp.unlink(missing_ok=True)


if __name__ == "__main__":
  import ctypes
  import signal

  _, parent, task, model, destination = sys.argv
  if model not in MODELS or model == STOCK or Path(destination) != artifact(model).with_suffix(".pkl.tmp"):
    raise SystemExit("Invalid compile target")
  # Stop the helper if the UI or supervising thread exits.
  if ctypes.CDLL(None).prctl(1, signal.SIGKILL, 0, 0, 0) != 0 or os.getppid() != int(parent):
    raise SystemExit("Compile supervisor unavailable")
  os.sched_setaffinity(0, range(8))
  if task == "validate":
    from openpilot.selfdrive.modeld.model_validation import validate_artifact
    validate_artifact(destination)
  elif task == "compile":
    os.execv(sys.executable, [sys.executable, str(TINYGRAD / "examples/openpilot/compile_onnx.py"),
                              str(source(model)), destination, "--out-of-band", "--benchmark-runs", "1"])
  else:
    raise SystemExit("Invalid compiler operation")
