#!/usr/bin/env bash
# 本地演练：内存旧端 → SQLite 新端切换中断 → 恢复续办 → 重复导入 → 重启 → 回滚。
# 用法：cd backend && ./scripts/cutover_drill.sh
# 需要已在 .venv 安装 requirements.txt；脚本自己起停 uvicorn，不碰 8000 端口。
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PORT="${PORT:-8091}"
BASE="http://127.0.0.1:${PORT}"
WORK="$(mktemp -d)"
export PATROL_VAR_DIR="$WORK/var"
export PATROL_DB_PATH="$WORK/var/patrol.sqlite3"
LINK=""

cleanup() {
  if [ -n "${SERVER_PID:-}" ]; then kill -9 "$SERVER_PID" 2>/dev/null || true; fi
}
trap cleanup EXIT

start_server() {
  ( cd "$ROOT" && .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port "$PORT" >"$WORK/server.log" 2>&1 ) &
  SERVER_PID=$!
  for _ in $(seq 1 50); do
    if curl -fsS "$BASE/api/health" >/dev/null 2>&1; then return 0; fi
    sleep 0.2
  done
  echo "服务未能启动，日志：" >&2
  cat "$WORK/server.log" >&2
  exit 1
}

stop_server_hard() {
  kill -9 "$SERVER_PID" 2>/dev/null || true
  wait "$SERVER_PID" 2>/dev/null || true
  SERVER_PID=""
}

# 数据库里取 JSON 字段的小工具：python3 -c 从 stdin 读，不让解释器加载本目录代码
field() {
  python3 -c "import json,sys;print(json.load(sys.stdin)$1)"
}

echo "== 1. 启动内存旧端 =="
start_server
field "['backend']" < <(curl -fsS "$BASE/api/health")

echo "== 2. 打开河谷湿地材料，确认历史线索与待审线索 =="
curl -fsS "$BASE/api/cross/route/2/illegal-clues" \
  | python3 -c "import json,sys;d=json.load(sys.stdin);print([(c['线索编号'],c['status']) for c in d['illegal_clues']])"

echo "== 3. 建立迁移联并导入存量 =="
LINK=$(curl -fsS -X POST "$BASE/api/migration/start" \
  -H 'Content-Type: application/json' \
  -d '{"route_code":"ROUTE-2026-002"}' | field "['link']['link_no']")
echo "迁移联：$LINK"

echo "== 4. 旧页受理待审线索，审核回信暂扣 =="
curl -fsS -X POST "$BASE/api/illegal_clue/4/receipts" \
  -H 'Content-Type: application/json' \
  -d '{"receipt_no":"RC-2026-004","evidence_state":"已受理","evidence":"临时围堰照片8张，面积测量完成","operator":"管理局张科长"}' \
  | field "['entry']['evidence_state']"
curl -fsS -X POST "$BASE/api/migration/simulate-crash" \
  | python3 -c "import json,sys;d=json.load(sys.stdin);print('resumable:',[(r['receipt_no'],r['evidence_state'],r['resumable']) for r in d['resumable_receipts']])"

echo "== 5. 硬杀进程并重启，按磁盘状态恢复 =="
stop_server_hard
start_server
field "['backend']" < <(curl -fsS "$BASE/api/health")
curl -fsS -X POST "$BASE/api/migration/recover" \
  -H 'Content-Type: application/json' -d "{\"link_no\":\"$LINK\"}" \
  | python3 -c "import json,sys;d=json.load(sys.stdin);print(d['message']);print('resumable:',[(r['receipt_no'],r['evidence_state']) for r in d['link']['pending_receipts']])"

echo "== 6. 持原回执从新端续办 =="
curl -fsS -X POST "$BASE/api/migration/resume" \
  -H 'Content-Type: application/json' \
  -d "{\"link_no\":\"$LINK\",\"receipt_no\":\"RC-2026-004\",\"handed_to\":\"XX县自然资源局\"}" \
  | python3 -c "import json,sys;d=json.load(sys.stdin);print(d['original_clue_code'],d['clue']['status'],d['receipt']['evidence_state'])"

echo "== 7. 重复导入两次，确认不重复 =="
for _ in 1 2; do
  curl -fsS -X POST "$BASE/api/migration/reimport" \
    -H 'Content-Type: application/json' -d "{\"link_no\":\"$LINK\"}" \
    | python3 -c "import json,sys;d=json.load(sys.stdin);print(d['link']['stats']['reimport']['inserted'])"
done

echo "== 8. 反查路线证据与待补项 =="
curl -fsS "$BASE/api/cross/route/2/evidence" \
  | python3 -c "import json,sys;d=json.load(sys.stdin);print('backend',d['backends']);print('evidence',[(e['clue_code'],e['receipt_no'],e['evidence_state']) for e in d['evidence']]);print('pending',[p['receipt_no'] for p in d['pending_evidence']])"

echo "== 9. 重启新库进程，核对编号/原链接/历史 =="
stop_server_hard
start_server
field "['backend']" < <(curl -fsS "$BASE/api/health")
curl -fsS "$BASE/api/migration/links/$LINK" \
  | python3 -c "
import json,sys
d=json.load(sys.stdin)
w=[r for r in d['routes'] if r['original_code']=='ROUTE-2026-002'][0]
print('route',w['original_code'],w['original_id'],'->',w['imported_id'])
print('accepted',[(h['receipt_no'],h['handover_state']) for h in w['accepted_handovers']])
print('clues',[(c['original_code'],c['original_id'],c['original_route_id'],c['status']) for c in w['clues']])
"

echo "== 10. 回滚，核对旧端当时接受的交接 =="
curl -fsS -X POST "$BASE/api/migration/rollback" \
  -H 'Content-Type: application/json' -d "{\"link_no\":\"$LINK\"}" \
  | python3 -c "import json,sys;print(json.load(sys.stdin)['message'])"
curl -fsS "$BASE/api/patrol_route/2/handovers" \
  | python3 -c "import json,sys;d=json.load(sys.stdin);print([(h['receipt_no'],h['handover_state'],h['received_at']) for h in d['handovers']])"

echo "演练完成，工作目录：$WORK"
