#!/usr/bin/env bash

if [[ -n "${CAM_SIM:-}" && ! -f /AGNOS ]]; then
  cd "$(dirname "$0")" || exit 1
  if [[ -d .venv/bin ]]; then export PATH="$PWD/.venv/bin:$PATH"; fi
  if [[ ! "${DEBUG:-0}" =~ ^[0-9]+$ ]]; then unset DEBUG; fi
  exec python3 -m openpilot.tools.cam_sim
fi

exec ./launch_chffrplus.sh
