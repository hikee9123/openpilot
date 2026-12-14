"""Select only integrated supercombos checked against this branch's small model."""
import hashlib
import logging
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from pathlib import Path

from openpilot.common.basedir import BASEDIR

logger = logging.getLogger(__name__)
MODELS_DIR = Path(__file__).resolve().parent / "models"
QCOM_FLAGS = "DEV=QCOM IMAGE=1 FLOAT16=1 NOLOCALS=1 JIT_BATCH_SIZE=0 OPENPILOT_HACKS=1"
STOCK = "Crumbly Cheddar"
# Official LFS object IDs, in menu order. The names stored in Params are never used as paths.
MODELS = {
  STOCK: ("", "962396e7909556af6a9c7bfb7ad6db01a8d2c8da0760379eb71efda004cb3548"),  # c162fdcc02
  "Smoked Cheddar": ("supercombos/smoked_cheddar", "1fde7dcba06458495ceefed58cc62757ffa236972eb38446540208704d4c3716"),  # e170f08049
  "Cheddar": ("supercombos/cheddar", "350a47ea36e554fb71634c7361b2c2a2a3da07ecb211a4c6cff3d2c3013d1d82"),  # b3ab22efe1
}

STATE_KEY = "CustomModelState"
TINYGRAD = Path(BASEDIR) / "tinygrad_repo"
LEGACY = ("ActiveModelName", "CustomModelCache", "CustomModelCompileName", "CustomModelCompileStatus", "CustomModelCompileError",
          "CustomModelCompileProgress", "CustomModelCompileStartedAt", "CustomModelCompileFinishedAt")


@dataclass(frozen=True)
class Selection:
  # A single Params rename publishes the selected artifact and the outcome together.
  active: str = STOCK
  previous: str = STOCK
  cache: dict = field(default_factory=dict)
  name: str = ""
  status: str = "idle"
  progress: int = 0
  started: int = 0
  finished: int = 0
  error: str = ""
  reason: str = ""

  def failure(self, reason: str, error: str):
    return replace(self, status="failed", progress=0, reason=reason, error=error[-500:], finished=timestamp())

  def slot(self, name: str) -> int:
    entry = self.cache.get(name)
    return int(isinstance(entry, dict) and entry.get("slot") == 1)


def timestamp() -> int:
  return int(datetime.now().timestamp())


def read_state(params) -> Selection:
  raw = params.get(STATE_KEY)
  if not isinstance(raw, dict):
    return Selection()
  try:
    s = Selection(**raw)
    if (s.active in MODELS and s.previous in MODELS and (s.name == "" or s.name in MODELS)
        and s.status in ("idle", "running", "success", "failed", "cancelled")
        and all(isinstance(v, str) for v in (s.error, s.reason)) and isinstance(s.cache, dict)
        and all(type(v) is int for v in (s.progress, s.started, s.finished)) and 0 <= s.progress <= 100):
      return s
  except TypeError:
    pass
  return Selection()


def save_state(params, state: Selection) -> None:
  data = asdict(state)
  for _ in range(3):
    try:
      params.put(STATE_KEY, data, block=True)
    except (OSError, RuntimeError):
      logger.warning("Model state write failed", exc_info=True)
    if params.get(STATE_KEY) == data:
      return
  raise OSError("Could not persist model state")


def recover(params) -> None:
  """Called at manager and UI startup, before accepting any new work."""
  try:
    raw = params.get(STATE_KEY)
    state = read_state(params)
    if raw is None:
      old = params.get("ActiveModelName")
      request = params.get("CustomModelCompileName")
      if old in MODELS and old != STOCK:
        # Pre-migration cache entries had no compiler fingerprint. Require a fresh build.
        state = Selection(name=old).failure("cache", "Recompile after migration")
      elif params.get("CustomModelCompileStatus") == "running" and request in MODELS:
        state = Selection(name=request).failure("restart", "Compilation interrupted by restart")
    if state.status == "running":
      state = state.failure("restart", "Compilation interrupted by restart")
    if asdict(state) != raw:
      save_state(params, state)
    # Keep keys registered until migration so clear_all() cannot delete them first.
    for key in LEGACY:
      if raw is None or params.get(key) is not None:
        params.remove(key)
  except (OSError, RuntimeError):
    logger.exception("Could not recover model selection")


def source(name: str) -> Path:
  return MODELS_DIR / MODELS[name][0] / "driving_supercombo.onnx"


def artifact(name: str, slot: int = 0) -> Path:
  return source(name).with_name("driving_tinygrad.pkl.alt" if slot else "driving_tinygrad.pkl")


def digest(path: Path) -> str:
  with path.open("rb") as f:
    return hashlib.file_digest(f, "sha256").hexdigest()


def build_id(name: str) -> str:
  # SCons tracks all tinygrad sources for the stock binary. Include the actual
  # stock bytes and compiler sources so copying/touching a file never changes identity.
  parts = ["v2", MODELS[name][1], MODELS[STOCK][1], QCOM_FLAGS, digest(artifact(STOCK))]
  for file in ("pyproject.toml", "examples/openpilot/compile_onnx.py", "examples/openpilot/helpers.py", "tinygrad/nn/onnx.py",
               "tinygrad/engine/jit.py", "tinygrad/codegen/compile.py", "tinygrad/runtime/ops_qcom.py"):
    parts.append(digest(TINYGRAD / file))
  return hashlib.sha256("|".join(parts).encode()).hexdigest()


def verified(state: Selection, name: str) -> bool:
  entry = state.cache.get(name)
  path = artifact(name, state.slot(name))
  try:
    return (isinstance(entry, dict) and path.is_file() and path.stat().st_size > 0 and entry.get("build") == build_id(name)
            and entry.get("sha256") == digest(path))
  except OSError:
    return False


def load_selected(params, load):
  """Select once at startup. A failed custom warmup must never prevent loading stock."""
  state = read_state(params)
  name = state.active
  model = None
  if name != STOCK:
    reason = "cache"
    try:
      if not verified(state, name):
        raise ValueError("Missing, changed or outdated compiled model")
      reason = "warmup"
      model = load(artifact(name, state.slot(name)))
      model.warmup(validate=True)
    except Exception as exc:
      logger.exception("Cannot load %s, reverting to %s", name, STOCK)
      model = None
      try:
        if read_state(params) == state:
          cache = {k: v for k, v in state.cache.items() if k != name}
          fallback = Selection(active=STOCK, previous=name, name=name, cache=cache)
          save_state(params, fallback.failure(reason, f"{type(exc).__name__}: {exc}"))
      except (OSError, RuntimeError):
        logger.exception("Could not save model fallback")
      name = STOCK
  if model is None:
    model = load(None)
  try:
    params.put("CustomModelLastLoad", name, block=True)
  except (OSError, RuntimeError):
    logger.exception("Could not record loaded model")
  return model
