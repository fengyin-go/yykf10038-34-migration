#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
if [ ! -d .venv ]; then
  python3 -m venv .venv
fi
.venv/bin/pip install -q -r requirements.txt
# PATROL_VAR_DIR 存放运行期状态、SQLite 库和内存侧流水；
# 默认是 backend/var，容器里建议挂一个卷。
export PATROL_VAR_DIR="${PATROL_VAR_DIR:-$(pwd)/var}"
exec .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
