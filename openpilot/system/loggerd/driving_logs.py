import os
import re
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

# 현재 카운터 방식과 이전 날짜 방식의 주행 구간만 허용한다.
SEGMENT = re.compile(r"(?:[0-9a-f]{8}--[0-9a-f]{10}|\d{4}-\d{2}-\d{2}--\d{2}-\d{2}-\d{2})--\d+")
LOG_FILES = {"rlog", "qlog", "rlog.zst", "qlog.zst", "rlog.bz2", "qlog.bz2",
             "fcamera.hevc", "ecamera.hevc", "dcamera.hevc", "qcamera.ts"}


def _segments(root: Path):
  # 경로를 다시 따라가지 않고 열린 폴더 안에서만 파일을 조회하고 삭제한다.
  flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
  try:
    base = os.open(root, flags)
  except FileNotFoundError:
    return
  try:
    with os.scandir(base) as entries:
      for entry in entries:
        if not SEGMENT.fullmatch(entry.name) or not entry.is_dir(follow_symlinks=False):
          continue
        try:
          fd = os.open(entry.name, flags, dir_fd=base)
        except FileNotFoundError:
          continue
        try:
          with os.scandir(fd) as contents:
            files = list(contents)
          logs = [f for f in files if f.name in LOG_FILES and f.is_file(follow_symlinks=False)]
          if logs:
            yield base, entry.name, fd, logs, any(f.name.endswith(".lock") for f in files)
        finally:
          os.close(fd)
  finally:
    os.close(base)


def log_usage(root: Path) -> tuple[int, int]:
  count = size = 0
  with closing(_segments(root)) as segments:
    for _, _, _, logs, _ in segments:
      count += 1
      for log in logs:
        try:
          size += log.stat(follow_symlinks=False).st_size
        except FileNotFoundError:
          continue
  return count, size


def delete_driving_logs(root: Path, can_delete: Callable[[], bool]) -> int:
  deleted = 0
  with closing(_segments(root)) as segments:
    for base, name, fd, logs, locked in segments:
      if locked:
        continue
      # 진단 자료와 알 수 없는 파일은 보존하고 빈 구간 폴더만 정리한다.
      try:
        for log in logs:
          if not can_delete():
            return deleted
          if any(filename.endswith(".lock") for filename in os.listdir(fd)):
            break
          os.unlink(log.name, dir_fd=fd)
        else:
          if not os.listdir(fd):
            os.rmdir(name, dir_fd=base)
          deleted += 1
      except FileNotFoundError:
        # 저장 공간 관리 프로세스가 먼저 정리한 경우
        continue
  return deleted
