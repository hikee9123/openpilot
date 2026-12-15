import gzip
import hashlib
import io
import json
from types import SimpleNamespace

import pytest

from openpilot.selfdrive.modeld import dashboard_bundle as bundle
from openpilot.selfdrive.modeld import model_make, traffic_model as tm


@pytest.fixture
def cache(tmp_path, monkeypatch):
  monkeypatch.setattr(tm, "CACHE", tmp_path)
  monkeypatch.setattr(tm, "build_id", lambda _: "test-build")
  monkeypatch.setattr(model_make, "drop_priority", lambda: None)
  monkeypatch.setattr(bundle.urllib.request, "urlopen", lambda *a, **kw: pytest.fail("Unexpected download"))
  return tmp_path


@pytest.mark.parametrize("name", bundle.ALL_MODELS)
def test_real_bundles_offline(cache, name, monkeypatch):
  info = json.loads((bundle.BUNDLE / "manifest.json").read_text())[name]
  assert (info["source"], info["source_size"], info["source_sha256"]) == bundle.source(name)
  assert info["default"] == (name in bundle.DEFAULTS)
  assert info["version"] in info["source"]
  assert (bundle.BUNDLE / "LICENSES" / (info["license"] + ".txt")).is_file()
  assert tm.fetch(name) == "bundled"
  path = cache / f"{name}.onnx"
  assert (path.stat().st_size, tm.digest(path)) == bundle.expected(name)
  path.write_bytes(b"stale")
  assert tm.fetch(name) == "bundled"
  monkeypatch.setattr(bundle, "BUNDLE", cache)
  assert tm.fetch(name) == "cached"


@pytest.mark.parametrize("damage", ["absent", "manifest", "truncated", "bad_data", "excess"])
def test_recover_damaged_bundle(cache, monkeypatch, damage):
  raw = b"test onnx"
  sha = hashlib.sha256(raw).hexdigest()
  monkeypatch.setitem(bundle.OPENLENDA, "nano", (len(raw), sha))
  monkeypatch.setattr(bundle, "BUNDLE", cache)
  path = cache / "openlenda_nano.onnx.gz"
  if damage != "absent":
    compressed = gzip.compress({"bad_data": b"x" * len(raw), "excess": raw * 1000}.get(damage, raw))
    path.write_bytes(compressed[:-2] if damage == "truncated" else compressed)
    info = {"file": path.name, "size": len(raw), "sha256": sha, "compressed_size": path.stat().st_size, "compressed_sha256": tm.digest(path)}
    (cache / "manifest.json").write_text("{" if damage == "manifest" else json.dumps({"nano": info}))

  calls = []

  def download(url, timeout):
    calls.append(url)
    return io.BytesIO(raw)

  monkeypatch.setattr(bundle.urllib.request, "urlopen", download)
  assert tm.fetch("nano") == "downloaded"
  assert calls == [bundle.source("nano")[0]]
  assert (cache / "nano.onnx").read_bytes() == raw
  assert not list(cache.glob("*.part"))


def install(name):
  path = tm.artifact(name)
  path.write_bytes(b"compiled")
  path.with_suffix(".json").write_text(json.dumps(dict(tm.fingerprint(name), sha256=tm.digest(path))))
  return path


def fake_processes(monkeypatch, on_step=None):
  steps = []

  class Process:
    def __init__(self, cmd, **kwargs):
      step, name = cmd[-2:]
      steps.append((name, step))
      if step == "compile":
        tm.artifact(name).with_suffix(".tmp").write_bytes(b"new")
      self.returncode = on_step(name, step) if on_step else 0

    def __enter__(self):
      return self

    def __exit__(self, *args):
      pass

    def poll(self):
      return self.returncode

  monkeypatch.setattr(tm.subprocess, "Popen", Process)
  return steps


def wait_for_job(job):
  assert job.worker is not None
  job.worker.join(10)
  assert not job.busy


def test_reuse_and_cache_validation(cache, monkeypatch):
  job = tm.SignalCompiler(lambda: True)
  steps = fake_processes(monkeypatch)
  for name in bundle.ALL_MODELS:
    install(name)
  tm.artifact("brake8").write_bytes(b"corrupt")
  tm.artifact("turn12").with_suffix(".failed").touch()
  tm.artifact("tiny").with_suffix(".json").write_text("[]")
  tm.artifact("brake11").with_suffix(".json").write_text('{"compiler":"old"}')
  job.refresh()
  wait_for_job(job)
  assert all(job.bundled.values())
  assert [n for n in bundle.ALL_MODELS if job.ready(n)] == ["nano"]
  job.start_batch(bundle.ALL_MODELS)
  wait_for_job(job)
  assert job.results["nano"] == "reused"
  assert steps == [(n, step) for n in bundle.ALL_MODELS[1:] for step in ("download", "compile", "validate")]
  assert all(job.ready(n) for n in bundle.ALL_MODELS)
  steps.clear()
  job.start_batch(bundle.DEFAULTS)
  wait_for_job(job)
  assert not steps and job.results == dict.fromkeys(bundle.DEFAULTS, "reused")


@pytest.mark.parametrize("suffix", [".pkl", ".json", ".failed"])
def test_ready_changes_after_inspection(cache, suffix):
  job = tm.SignalCompiler(lambda: True)
  path = install("nano")
  job.start("nano")
  wait_for_job(job)
  assert job.ready("nano")
  path.with_suffix(suffix).write_bytes(b"changed")
  assert not job.ready("nano")
  job.open()
  assert not job.results and job.scan_pending
  job.refresh()
  wait_for_job(job)
  assert job.checked["nano"] == "invalid"


@pytest.mark.parametrize("change", ["compiler", "source"])
def test_stale_cache_rebuild(cache, monkeypatch, change):
  job = tm.SignalCompiler(lambda: True)
  install("nano")
  if change == "compiler":
    monkeypatch.setattr(tm, "build_id", lambda _: "changed")
  else:
    monkeypatch.setitem(bundle.OPENLENDA, "nano", (10, "new-sha"))
  steps = fake_processes(monkeypatch)
  job.start("nano")
  wait_for_job(job)
  assert len(steps) == 3 and job.ready("nano")
  assert tm.verified_path("nano").read_bytes() == b"new"


def test_only_slow_detector_caches_need_recompilation(cache):
  for name in bundle.ALL_MODELS:
    path = tm.artifact(name)
    path.write_bytes(b"previous build")
    old = {"source": bundle.expected(name)[1], "compiler": "test-build", "sha256": tm.digest(path)}
    path.with_suffix(".json").write_text(json.dumps(old))
  assert tm.verified_path("nano") == tm.artifact("nano")
  for name in ("tiny", "brake8", "brake11", "turn12"):
    assert not tm.prepared(name)
    with pytest.raises(ValueError):
      tm.verified_path(name)


def test_updated_detector_is_readable_by_running_ui(cache, monkeypatch):
  fake_processes(monkeypatch)
  job = tm.SignalCompiler(lambda: True)
  job.start("tiny")
  wait_for_job(job)
  path = tm.verified_path("tiny")
  assert json.loads(path.with_suffix(".json").read_text()) == {
    "source": bundle.expected("tiny")[1], "compiler": "test-build", "sha256": tm.digest(path),
  }
  path.with_suffix(".kernel").write_text("stale")
  assert not job.ready("tiny") and not tm.prepared("tiny")


@pytest.mark.parametrize("cause", ["ignition", "cancel", "invalid"])
def test_batch_interrupt(cache, monkeypatch, cause):
  allowed = True
  job = tm.SignalCompiler(lambda: allowed)
  old = install("brake8")
  old.with_suffix(".failed").touch()

  def change(name, step):
    nonlocal allowed
    if name == "brake8" and step == "compile":
      if cause == "ignition":
        allowed = False
      elif cause == "cancel":
        job.cancel.set()
    return int(cause == "invalid" and name == "brake8" and step == "validate")

  fake_processes(monkeypatch, change)
  job.start_batch(bundle.DEFAULTS)
  wait_for_job(job)
  assert job.ready("nano")
  assert not job.ready("brake8") and old.read_bytes() == b"compiled"
  assert job.ready("turn12") == (cause == "invalid")
  assert job.results["brake8"] == ("failed" if cause == "invalid" else "cancelled")
  assert not list(cache.glob("*.tmp"))


def test_storage_limit_preserves_valid_cache(cache, monkeypatch):
  install("nano")
  job = tm.SignalCompiler(lambda: True)
  steps = fake_processes(monkeypatch)
  monkeypatch.setattr(bundle.shutil, "disk_usage", lambda _: SimpleNamespace(free=0))
  job.start_batch(bundle.DEFAULTS)
  wait_for_job(job)
  assert not steps and job.results == {"nano": "reused", "brake8": "storage"}
  assert tm.verified_path("nano").read_bytes() == b"compiled"
  assert not tm.prepared("brake8")
