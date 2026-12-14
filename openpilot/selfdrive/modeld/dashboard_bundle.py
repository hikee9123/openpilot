"""Offline sources for the five optional dashboard detectors. Never handles driving models."""
import errno
import gzip
import hashlib
import json
from pathlib import Path
import shutil
import urllib.request
import zlib

from openpilot.selfdrive.modeld.lamp_models import GRAPHS, SOURCES, assemble
from openpilot.selfdrive.modeld.model_selection import digest

BUNDLE = Path(__file__).with_name("dashboard_models")
DEFAULTS = ("nano", "brake8", "turn12")
ALL_MODELS = (*DEFAULTS, "tiny", "brake11")
RELEASE = "https://github.com/turingmotors/openlenda/releases/download/v0.1.0"
OPENLENDA = {
  "nano": (3679870, "f2faf4ac620e9892dce07630f2aa33a079b0f6b96683fc0d8047fcfd8a188fbd"),
  "tiny": (20189062, "eac63059349c35ff8d095dd0b5c2926e21247bfba41f61d092f6dece8965e918"),
}
# Bound extraction even if the local manifest is damaged. Downloads use the same original pins.
OUTPUT_SIZES = {"brake8": 12175256, "brake11": 10550936, "turn12": 10467449}


def source(name):
  if name in SOURCES:
    return SOURCES[name]
  return (f"{RELEASE}/openlenda_{name}.onnx", *OPENLENDA[name])


def expected(name):
  return (OUTPUT_SIZES[name], GRAPHS[name]) if name in GRAPHS else OPENLENDA[name]


def checked_bundle(name):
  """Verify the compressed container before reading it. Missing bundles are recoverable."""
  size, sha = expected(name)
  filename = f"{'openlenda_' if name in OPENLENDA else ''}{name}.onnx.gz"
  path = BUNDLE / filename
  try:
    entry = json.loads((BUNDLE / "manifest.json").read_text(encoding="utf-8"))[name]
    if (entry["file"] == filename and entry["size"] == size and entry["sha256"] == sha
        and path.stat().st_size == entry["compressed_size"] and digest(path) == entry["compressed_sha256"]):
      return path
  except (OSError, KeyError, TypeError, ValueError):
    pass
  return None


def extract(name, path, destination):
  size, sha = expected(name)
  remaining = size
  checksum = hashlib.sha256()
  try:
    with gzip.open(path, "rb") as compressed, destination.open("wb") as output:
      while remaining:
        chunk = compressed.read(min(1024 * 1024, remaining))
        if not chunk:
          return False
        checksum.update(chunk)
        output.write(chunk)
        remaining -= len(chunk)
      return not compressed.read(1) and checksum.hexdigest() == sha
  except (FileNotFoundError, gzip.BadGzipFile, EOFError, zlib.error):
    return False


def require_space(directory, needed):
  # Allow room for the next temporary file without consuming the last 64 MiB on /data.
  if shutil.disk_usage(directory).free < needed + (64 << 20):
    raise OSError(errno.ENOSPC, "Insufficient storage for dashboard model")


def prepare_source(name, cache):
  size, sha = expected(name)
  path = cache / f"{name}.onnx"
  if path.is_file() and path.stat().st_size == size and digest(path) == sha:
    return "cached"
  require_space(cache, size)
  temp = path.with_suffix(".part")
  try:
    local = checked_bundle(name)
    if local and extract(name, local, temp):
      origin = "bundled"
    else:
      url, length, _ = source(name)
      with urllib.request.urlopen(url, timeout=30) as response:
        data = response.read(length + 1)
      temp.write_bytes(assemble(name, data) if name in GRAPHS else data)
      if len(data) != length or temp.stat().st_size != size or digest(temp) != sha:
        raise ValueError("Detector checksum mismatch")
      origin = "downloaded"
    temp.replace(path)
    return origin
  finally:
    temp.unlink(missing_ok=True)
