#!/usr/bin/env bash
set -euo pipefail

project_root="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$project_root"

if [[ ! -f ".env" ]]; then
  echo "缺少 .env。请先执行：cp .env.example .env，按需启用飞书。" >&2
  exit 1
fi

reinstall=0
foreground=0
for arg in "$@"; do
  case "$arg" in
    --reinstall) reinstall=1 ;;
    --foreground) foreground=1 ;;
  esac
done

python_bin="${PYTHON_BIN:-python3}"
if [[ ! -x ".venv/bin/python" ]]; then
  "$python_bin" -m venv .venv
fi

if [[ "$reinstall" == 1 || ! -f ".venv/.dependencies-installed" ]]; then
  .venv/bin/python -m pip install --upgrade pip
  .venv/bin/python -m pip install -r requirements.txt
  touch .venv/.dependencies-installed
fi

if [[ "$foreground" == 1 ]]; then
  exec .venv/bin/python -m app.main
fi

if .venv/bin/python -m app.service_control status >/dev/null 2>&1; then
  .venv/bin/python -m app.service_control status
  echo "如需重启，请先执行 ./stop.sh"
  exit 0
fi

# 后台运行；日志写入 logs/gold-monitor.log，控制台输出丢弃以免重复。
nohup .venv/bin/python -m app.main >/dev/null 2>&1 &

if ! .venv/bin/python -m app.service_control status --wait 15; then
  echo "启动失败，请查看 logs/gold-monitor.log，或执行 ./run.sh --foreground 排查。" >&2
  exit 1
fi
echo "停止服务：./stop.sh"
