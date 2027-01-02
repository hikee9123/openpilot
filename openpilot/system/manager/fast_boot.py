"""빌드 전에 실행되므로 컴파일된 모듈이나 Params에 의존하지 않는다."""
import hashlib
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

READY = ".fast_boot_ready"
OUTPUTS = (
  "openpilot/common/libparams_c.so",
  "msgq_repo/msgq/_ipc*.so", "msgq_repo/msgq/visionipc/_visionipc*.so",
  "rednose_repo/rednose/helpers/ekf_sym_pyx.so",
  "openpilot/system/camerad/camerad", "openpilot/selfdrive/pandad/pandad",
  "openpilot/system/loggerd/bootlog", "openpilot/system/loggerd/loggerd", "openpilot/system/loggerd/encoderd",
  "panda/board/obj/panda_h7.bin.signed", "panda/board/obj/bootstub.panda_h7.bin",
  "openpilot/selfdrive/controls/lib/longitudinal_mpc_lib/acados_ocp_solver_pyx.so",
  "openpilot/selfdrive/controls/lib/longitudinal_mpc_lib/c_generated_code/lib*.so",
  "openpilot/selfdrive/locationd/models/generated/libcar.so", "openpilot/selfdrive/locationd/models/generated/libpose.so",
  "openpilot/selfdrive/modeld/models/driving_tinygrad.safetensors",
  "openpilot/selfdrive/modeld/models/dmonitoring_model_tinygrad.safetensors",
  "openpilot/selfdrive/modeld/models/driving_warp_*_tinygrad.safetensors",
  "openpilot/selfdrive/modeld/models/dm_warp_*_tinygrad.safetensors",
)


def source_id(root: Path, version: Path) -> str | None:
  try:
    status = subprocess.check_output(["git", "--no-optional-locks", "status", "--porcelain=v2", "--branch", "--no-ahead-behind",
                                      "--untracked-files=normal"], cwd=root, timeout=5).splitlines()
    # 작업 파일이나 인덱스가 바뀌었거나 브랜치를 확인할 수 없으면 일반 빌드만 허용한다.
    if any(not line.startswith(b"# ") for line in status):
      return None
    fields = dict(line[2:].split(b" ", 1) for line in status)
    branch, commit = fields[b"branch.head"], fields[b"branch.oid"]
    os_version = version.read_text().strip()
    if branch == b"(detached)" or commit == b"(initial)" or not os_version:
      return None
    return repr((branch, commit, os_version, sys.implementation.cache_tag))
  except (OSError, subprocess.SubprocessError, ValueError, KeyError):
    return None


def fingerprint(root: Path, source: str | None, outputs: tuple[str, ...]) -> str | None:
  if not source:
    return None
  # 큰 모델을 매번 읽지 않고 필수 실행 파일과 라이브러리의 변경 및 누락을 확인한다.
  digest = hashlib.sha256(source.encode())
  try:
    for pattern in outputs:
      paths = sorted(root.glob(pattern))
      if not paths:
        return None
      for path in paths:
        stat = path.stat()
        if not path.is_file() or not stat.st_size:
          return None
        digest.update(repr((str(path.relative_to(root)), stat.st_size, stat.st_mode, stat.st_mtime_ns, stat.st_ctime_ns)).encode())
  except OSError:
    return None
  return digest.hexdigest()


def prepare_boot(root: Path, settings: Path, version: Path, build: Callable[[], None],
                 outputs: tuple[str, ...] = OUTPUTS) -> tuple[str | None, bool]:
  marker = root / READY
  # 매 부팅마다 이전 성공 기록을 먼저 소비한다. 시작이 중단되면 다음에는 빌드한다.
  previous = b""
  try:
    if marker.is_file() and not marker.is_symlink():
      with marker.open("rb") as f:
        previous = f.read(65)
    marker.unlink(missing_ok=True)
    enabled = (settings / "UsePrebuilt").read_bytes() == b"1"
    force = settings / "RebuildOnNextBoot"
    if force.exists() and force.read_bytes() != b"0":
      enabled = False
  except OSError:
    enabled = False
  source = source_id(root, version)
  if enabled and previous:
    digest = fingerprint(root, source, outputs)
    if digest and digest.encode() == previous:
      return digest, True

  build()
  # 빌드 도중 체크아웃이 바뀌었거나 작업 트리가 깨끗하지 않으면 재사용하지 않는다.
  if not source or source_id(root, version) != source:
    return None, False
  return fingerprint(root, source, outputs), False


def mark_ready(root: Path, digest: str) -> None:
  # 쓰기가 중단된 짧은 값은 다음 부팅의 비교에서 일치하지 않는다.
  with (root / READY).open("x", encoding="ascii") as f:
    f.write(digest)


def main():
  root = Path(__file__).resolve().parents[3]
  settings = Path(os.getenv("PARAMS_ROOT", "/data/params")) / os.getenv("OPENPILOT_PREFIX", "d")
  digest, reused = prepare_boot(root, settings, Path("/VERSION"), lambda: subprocess.check_call(["./build.py"]))
  os.environ["OPENPILOT_BOOT_MODE"] = "prebuilt" if reused else "build"
  os.environ["OPENPILOT_BOOT_DIGEST"] = digest or ""
  print(f"Boot mode: {os.environ['OPENPILOT_BOOT_MODE']}", flush=True)
  os.execl("./manager.py", "./manager.py")


if __name__ == "__main__":
  main()
