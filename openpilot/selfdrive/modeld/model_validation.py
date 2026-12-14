"""Checks for the three pinned supercombos. Only run offroad or at startup."""
import base64
import hashlib
import pickle

import numpy as np

from openpilot.selfdrive.modeld.parse_model_outputs import Parser

SLICE_DIGEST = "a73ab93c2163f2b6dec58c1398116d7b4abaa2f9f4e6a01fa1f2a7c6cb7d9a83"
STATES = {"state_img_q": ((2, 5, 6, 128, 256), "uint8"), "state_desire_q": ((132, 1, 8), "float32"),
          "state_feat_q": ((128, 1, 512), "float32")}
INPUTS = STATES | {"new_img": ((2, 6, 128, 256), "uint8"), "desire": ((8,), "float32"),
                   "traffic_convention": ((1, 2), "float32"), "action_t": ((1, 2), "float32")}
OUTPUTS = {f"next_{k}": v for k, v in STATES.items()} | {"outputs": ((1, 2580), "float32")}


def validate_specs(jit) -> None:
  for key, expected in (("input_specs", INPUTS), ("output_specs", OUTPUTS)):
    specs = {k: (tuple(shape), np.dtype(dtype).name) for k, (shape, dtype, _) in jit[key].items()}
    if specs != expected:
      raise ValueError(f"Unexpected {key}")
  meta = jit["metadata"]
  if set(meta["output_shapes"]) != OUTPUTS.keys() or hashlib.sha256(meta["metadata"]["output_slices"].encode()).hexdigest() != SLICE_DIGEST:
    raise ValueError("Unexpected model output layout")


def validate_outputs(raw, state, parsed) -> None:
  if raw.shape != (1, 2580) or parsed["plan"].shape != (1, 33, 15) or parsed["action"].shape != (1, 4):
    raise ValueError("Unexpected inference output shape")
  if not np.isfinite(raw).all() or any(not np.isfinite(x).all() for x in parsed.values() if isinstance(x, np.ndarray)):
    raise ValueError("Non-finite inference output")
  for key, (shape, _) in STATES.items():
    if state[key].shape != shape or not np.isfinite(state[key]).all():
      raise ValueError(f"Invalid recurrent output {key}")


def validate_artifact(path) -> None:
  from examples.openpilot.helpers import allocate_inputs, load_pickle
  jit = load_pickle(path, out_of_band=True)
  validate_specs(jit)
  slices = pickle.loads(base64.b64decode(jit["metadata"]["metadata"]["output_slices"]))
  inputs = allocate_inputs(jit["input_specs"])
  buffers = allocate_inputs(jit["output_specs"])
  jit["run"](output_buffers=buffers, **inputs)
  raw = buffers["outputs"].numpy()
  parsed = Parser().parse_outputs({key: raw[:, sl].copy() for key, sl in slices.items()})
  validate_outputs(raw, {k: buffers["next_" + k].numpy() for k in STATES}, parsed)
