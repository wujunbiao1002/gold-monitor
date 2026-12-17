#!/usr/bin/env bash
set -euo pipefail

project_root="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$project_root"

if [[ ! -x ".venv/bin/python" ]]; then
  echo "缺少 .venv，服务尚未通过 run.sh 启动过。" >&2
  exit 1
fi

exec .venv/bin/python -m app.service_control stop "$@"
