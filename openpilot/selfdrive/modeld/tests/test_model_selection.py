import io
import os
import threading
from dataclasses import asdict, replace
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import numpy as np
import pytest

from openpilot.selfdrive.modeld import model_make as make
from openpilot.selfdrive.modeld import model_selection as models
from openpilot.selfdrive.modeld import model_validation as validation
from openpilot.selfdrive.modeld.model_selection import STATE_KEY, STOCK, Selection, artifact, read_state, save_state


class Params(dict):
  def put(self, key, value, block=False):
    assert block
    self[key] = value

  def remove(self, key):
    self.pop(key, None)


@pytest.fixture
def setup(tmp_path, monkeypatch):
  monkeypatch.setattr(models, "MODELS_DIR", tmp_path)
  monkeypatch.setattr(make, "LOG_PATH", tmp_path / "compile.log")
  monkeypatch.setattr(make, "drop_priority", lambda: None)
  for name, (directory, _) in models.MODELS.items():
    path = models.source(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(name)
    monkeypatch.setitem(models.MODELS, name, (directory, models.digest(path)))
  artifact(STOCK).write_bytes(b"stock")
  p = Params()
  compiler = make.ModelCompiler(p, lambda: True)
  compile_onnx = Mock(side_effect=lambda name, path, log, check, progress: path.write_bytes(name.encode()))
  monkeypatch.setattr(make, "compile_onnx", compile_onnx)
  return SimpleNamespace(params=p, compiler=compiler, compile=compile_onnx)


@pytest.mark.parametrize("name", [None, "", "1.Stock_Model", "2.Steam_Powered", "11.POP_Model", "../other", STOCK])
def test_migrate_legacy_names(name):
  params = Params.fromkeys(models.LEGACY, "old")
  params.update(ActiveModelName=name, CustomModelCompileStatus="success", CustomModelCompileName="11.POP_Model")
  models.recover(params)
  assert not params.keys() & set(models.LEGACY)
  assert read_state(params) == Selection()
  load = Mock()
  assert models.load_selected(params, load) == load.return_value
  load.assert_called_once_with(None)
  load.return_value.warmup.assert_not_called()


def test_legacy_cache_needs_rebuild():
  p = Params(ActiveModelName="Cheddar", CustomModelCache={"Cheddar": {"build": "old"}})
  models.recover(p)
  s = read_state(p)
  assert s.active == STOCK and s.name == "Cheddar" and s.reason == "cache" and not s.cache
  models.recover(p)
  assert read_state(p) == s


@pytest.mark.parametrize("bad", [[], {"active": "../bad"}, {"active": []}, {"progress": None}, {"cache": 2}])
def test_bad_state_recovers_to_stock(bad):
  p = Params({STATE_KEY: bad})
  models.recover(p)
  assert p[STATE_KEY] == asdict(Selection())


def test_compile_switch_cache_and_stock(setup):
  p = setup.params
  for name in ("Cheddar", "Smoked Cheddar", "Cheddar"):
    setup.compiler._run(name)
    s = read_state(p)
    assert s.status == "success" and s.started <= s.finished and s.progress == 100
    assert s.active == name
    load = Mock()
    assert models.load_selected(p, load) is load.return_value
    load.assert_called_once_with(artifact(name, s.slot(name)))
    load.return_value.warmup.assert_called_once_with(validate=True)
    assert p["CustomModelLastLoad"] == name
  assert "Using verified cache" in make.log_tail()
  setup.compiler._run(STOCK)
  assert read_state(p).active == STOCK and read_state(p).previous == "Cheddar"
  assert setup.compile.call_count == 2
  assert artifact(STOCK).read_bytes() == b"stock"


@pytest.mark.parametrize("failure", ["compile", "empty", "interrupted", "lfs", "stock", "timeout", "validation"])
def test_failed_compile_preserves_choice_and_retries(setup, failure, monkeypatch):
  setup.compiler._run("Cheddar")
  name = "Smoked Cheddar"
  original = setup.compile.side_effect

  def fail(name, path, log, check, progress):
    path.write_bytes(b"" if failure == "empty" else b"incomplete")
    if failure == "compile":
      raise RuntimeError("Failed the benchmark")
    if failure == "validation":
      progress(80)
      raise RuntimeError("Non-finite outputs")
    if failure == "interrupted":
      setup.compiler.allowed = lambda: False

  setup.compile.side_effect = fail
  if failure == "timeout":
    monkeypatch.setattr(make, "TIMEOUT", 0)
  src = models.source(STOCK if failure == "stock" else name)
  content = src.read_bytes()
  if failure in ("stock", "lfs"):
    src.write_bytes(b"version https://git-lfs.github.com/spec/v1")
  setup.compiler._run(name)
  s = read_state(setup.params)
  assert s.active == "Cheddar" and s.status == "failed" and s.error and s.progress < 100
  if failure == "validation":
    assert s.reason == "validation"
  assert not artifact(name).exists() and not artifact(name).with_suffix(".pkl.tmp").exists()
  assert models.verified(s, "Cheddar")
  src.write_bytes(content)
  monkeypatch.setattr(make, "TIMEOUT", 100)
  setup.compiler.allowed = lambda: True
  setup.compile.side_effect = original
  setup.compiler._run(name)
  s = read_state(setup.params)
  assert s.active == name and s.status == "success" and not s.error


@pytest.mark.parametrize("failure", ["missing", "corrupt", "cache", "updated", "load", "warmup"])
def test_fallback_and_recompile(setup, failure):
  name = "Cheddar"
  setup.compiler._run(name)
  load = Mock()
  if failure == "missing":
    artifact(name).unlink()
  elif failure == "corrupt":
    artifact(name).write_bytes(b"changed")
  elif failure == "cache":
    save_state(setup.params, replace(read_state(setup.params), cache={}))
  elif failure == "updated":
    artifact(STOCK).write_bytes(b"new stock")
  elif failure == "load":
    load.side_effect = [ValueError("jit"), load.return_value]
  elif failure == "warmup":
    load.return_value.warmup.side_effect = RuntimeError("device error")
  assert models.load_selected(setup.params, load) is load.return_value
  load.assert_called_with(None)
  assert load.call_count == (2 if failure in ("load", "warmup") else 1)
  s = read_state(setup.params)
  assert s.active == STOCK and s.name == name and s.status == "failed"
  assert setup.params["CustomModelLastLoad"] == STOCK
  setup.compiler._run(name)
  assert setup.compile.call_count == 2


def test_build_identity_content_not_time(setup, monkeypatch):
  setup.compiler._run("Cheddar")
  s = read_state(setup.params)
  stock = artifact(STOCK)
  t = stock.stat().st_mtime_ns
  os.utime(stock, ns=(t, t + 2_000_000_000))
  assert models.verified(s, "Cheddar")
  stock.write_bytes(b"other")
  os.utime(stock, ns=(t, t))
  assert not models.verified(s, "Cheddar")
  stock.write_bytes(b"stock")
  original = models.digest
  monkeypatch.setattr(models, "digest", lambda file: "changed" if file.name == "compile_onnx.py" else original(file))
  assert not models.verified(s, "Cheddar")


@pytest.mark.parametrize("after", [False, True])
def test_power_loss_at_commit(setup, monkeypatch, after):
  c, p = setup.compiler, setup.params
  c._run("Cheddar")
  put = p.put

  def interrupt(k, v, block):
    if k == STATE_KEY and v["status"] == "success":
      if after:
        put(k, v, block)
      raise SystemExit
    put(k, v, block)

  monkeypatch.setattr(p, "put", interrupt)
  with pytest.raises(SystemExit):
    c._run("Smoked Cheddar")
  models.recover(p)
  s = read_state(p)
  assert (s.active, s.status) == (("Smoked Cheddar", "success") if after else ("Cheddar", "failed"))
  assert models.verified(s, s.active)


@pytest.mark.parametrize("writes_lost", [1, 3, 100])
def test_lost_final_write(setup, monkeypatch, writes_lost):
  c, p = setup.compiler, setup.params
  c._run("Cheddar")
  old = read_state(p)
  put = p.put
  lost = 0

  def lose(k, v, block):
    nonlocal lost
    if v["status"] != "running" and lost < writes_lost:
      lost += 1
      return
    put(k, v, block)

  monkeypatch.setattr(p, "put", lose)
  c._run("Cheddar", "rebuild")
  s = c.poll()
  assert not c.busy and s.status == ("success" if writes_lost == 1 else "failed")
  assert ("Ready: Cheddar" in make.log_tail()) == (writes_lost == 1)
  assert s.slot("Cheddar") == (1 if writes_lost == 1 else 0)
  assert models.verified(old, "Cheddar") and models.verified(s, "Cheddar")
  monkeypatch.setattr(p, "put", put)
  assert c.poll().status != "running"


def test_rebuild_and_clear_unused(setup):
  c, p = setup.compiler, setup.params
  c._run("Smoked Cheddar")
  c._run("Cheddar")
  c._run("Cheddar", "rebuild")
  assert setup.compile.call_count == 3
  assert read_state(p).slot("Cheddar") == 1
  c._run("Cheddar", "clear")
  assert models.verified(read_state(p), "Cheddar")
  assert not artifact("Cheddar").exists() and not artifact("Smoked Cheddar").exists()
  assert all(models.source(name).is_file() for name in models.MODELS)
  assert artifact(STOCK).read_bytes() == b"stock"


def test_standalone_compile_stops_when_ignition_returns(setup):
  from openpilot.cereal import log
  from openpilot.selfdrive.ui.custom import model_offroad

  class Messages(dict):
    alive = valid = {"deviceState": True, "pandaStates": True}
    recv_time = {"deviceState": 10., "pandaStates": 10.}

  panda = log.PandaState.new_message(pandaType="tres", harnessStatus="notConnected")
  sm = Messages(deviceState=log.DeviceState.new_message(), pandaStates=[panda])
  compiler = setup.compiler
  compiler.allowed = lambda: model_offroad(sm, 10.)
  compiler._run("Cheddar")
  assert read_state(setup.params).active == "Cheddar"

  def ignition_on(name, path, stream, check, progress):
    path.write_bytes(b"incomplete")
    panda.harnessStatus = "normal"
    panda.ignitionLine = True
    check()

  setup.compile.side_effect = ignition_on
  compiler._run("Smoked Cheddar")
  state = read_state(setup.params)
  assert state.reason == "offroad" and state.active == "Cheddar"
  assert not artifact("Smoked Cheddar").exists()
  compiler.start(STOCK)
  assert compiler.worker is None


def test_worker_cancel_duplicate_and_ignition(setup):
  c = setup.compiler
  c.allowed = lambda: False
  c.start("Cheddar")
  assert not c.busy
  c.allowed = lambda: True
  c.start("../unknown")
  assert not c.busy
  entered, release = threading.Event(), threading.Event()

  def hold(name, output, log, check, progress):
    entered.set()
    release.wait(5)
    check()

  setup.compile.side_effect = hold
  c.start("Cheddar")
  assert entered.wait(3) and c.busy
  c.start("Smoked Cheddar")
  c.cancel()
  release.set()
  c.worker.join(5)
  assert not c.busy and c.poll().status == "cancelled"
  assert read_state(setup.params).active == STOCK
  setup.compile.assert_called_once()


def test_compiler_killed_on_interruption(tmp_path, monkeypatch):
  child = Mock()
  child.poll.return_value = None
  new_process = Mock()
  new_process.return_value.__enter__ = Mock(return_value=child)
  new_process.return_value.__exit__ = Mock(return_value=False)
  monkeypatch.setattr(make.subprocess, "Popen", new_process)
  with pytest.raises(InterruptedError):
    make.compile_onnx("Cheddar", tmp_path / "out.pkl", None, Mock(side_effect=[None, InterruptedError]), Mock())
  child.kill.assert_called_once()
  assert new_process.call_args.kwargs["env"]["DEV"] == "QCOM"


def test_output_validation():
  raw = np.zeros((1, 2580))
  states = {k: np.zeros(shape, dtype=dtype) for k, (shape, dtype) in validation.STATES.items()}
  parsed = {"plan": np.zeros((1, 33, 15)), "action": np.zeros((1, 4))}
  validation.validate_outputs(raw, states, parsed)
  for array in (raw, states["state_feat_q"], parsed["plan"]):
    array.flat[0] = np.nan
    with pytest.raises(ValueError):
      validation.validate_outputs(raw, states, parsed)
    array.flat[0] = 0
  with pytest.raises(ValueError):
    validation.validate_outputs(raw[:, :-1], states, parsed)


def test_compiler_and_validator_run_in_order(tmp_path, monkeypatch):
  child = MagicMock(returncode=0)
  child.poll.return_value = 0
  child.__enter__.return_value = child
  launch = Mock(return_value=child)
  monkeypatch.setattr(make.subprocess, "Popen", launch)
  stages = []
  output = tmp_path / "out.pkl"
  make.compile_onnx("Cheddar", output, io.StringIO(), lambda: None, stages.append)
  assert [call.args[0][-3:] for call in launch.call_args_list] == [[task, "Cheddar", str(output)] for task in ("compile", "validate")]
  assert stages == [80]


def test_incompatible_specs_rejected(monkeypatch):
  def specs(items):
    return {key: (*pair, "QCOM") for key, pair in items.items()}

  import hashlib
  monkeypatch.setattr(validation, "SLICE_DIGEST", hashlib.sha256(b"layout").hexdigest())
  jit = {"input_specs": specs(validation.INPUTS), "output_specs": specs(validation.OUTPUTS),
         "metadata": {"metadata": {"output_slices": "layout"}, "output_shapes": validation.OUTPUTS}}
  validation.validate_specs(jit)
  jit["metadata"]["metadata"]["output_slices"] = "wrong"
  with pytest.raises(ValueError):
    validation.validate_specs(jit)
  jit["metadata"]["metadata"]["output_slices"] = "layout"
  jit["output_specs"]["outputs"] = ((1, 2579), "float32", "QCOM")
  with pytest.raises(ValueError):
    validation.validate_specs(jit)
