#!/usr/bin/env bash

export OMP_NUM_THREADS=1
export MKL_NUM_THREADS=1
export NUMEXPR_NUM_THREADS=1
export OPENBLAS_NUM_THREADS=1
export VECLIB_MAXIMUM_THREADS=1

if [ -z "$AGNOS_VERSION" ]; then
  export AGNOS_VERSION="21"
fi

export STAGING_ROOT="/data/safe_staging"

# 20.8에서 21로 전환할 때만 NetworkManager가 포함된 기존 설치 화면을 사용한다.
function agnos_updater_path {
  local legacy="$1/agnos20/updater"
  local digest="86d8e83be5e2c7a1e9a443a8bc0ddc706ea6c40a822f86aaf35fc09641082487"
  if [[ "$2" == "20.8" && "$AGNOS_VERSION" == "21" && -x "$legacy" ]] &&
      printf '%s  %s\n' "$digest" "$legacy" | sha256sum --check --status; then
    printf '%s\n' "$legacy"
  else
    printf '%s\n' "$1/updater"
  fi
}
