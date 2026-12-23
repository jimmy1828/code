#!/usr/bin/env bash
# P0-8 接入链路 Docker 联调脚本
#
# 覆盖：健康检查 → 正常批次入库 → 重复扫描幂等 → 整批拒收登记 →
#       失败批次 HTTP 重试与审计 → 陈旧「处理中」崩溃恢复。
#
# 前置：
#   1. 在 Linux 部署机执行（docker-compose.prod.yml 的 staging 使用绝对路径）。
#   2. 已创建 deploy/.env（参考 deploy/.env.example），含主库/审计库 root 口令与 Redis 口令。
#   3. staging 根目录对容器用户 10001 可写：
#        mkdir -p /data/gams/staging && chown -R 10001:10001 /data/gams/staging
#   4. 宿主 80 端口可用（或通过 API_BASE 指定 nginx 地址）。
#
# 用法：
#   bash deploy/scripts/p0-8-integration-check.sh
#   SKIP_BUILD=1 bash deploy/scripts/p0-8-integration-check.sh
#   KEEP=1 bash deploy/scripts/p0-8-integration-check.sh      # 保留测试数据便于排查
#   API_BASE=http://127.0.0.1:8080 bash deploy/scripts/p0-8-integration-check.sh
#
# 说明：
#   - 只操作 batch_id 以 p0-8- 开头的测试数据，结束时默认清理。
#   - access_time 固定为 2026-12-01，命中已有分区 p202612；跨月执行前需确认目标月分区已预建。
#   - 不修改 deploy/.env；不提交任何变更。

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
ENV_FILE="${ENV_FILE:-$ROOT_DIR/deploy/.env}"
COMPOSE_FILE="${COMPOSE_FILE:-$ROOT_DIR/deploy/docker-compose.prod.yml}"
API_BASE="${API_BASE:-http://127.0.0.1}"
SKIP_BUILD="${SKIP_BUILD:-0}"
KEEP="${KEEP:-0}"
IMAGE="${IMAGE:-gams-app:0.1.0}"
COOKIE_NAME="${GAMS_SESSION_COOKIE_NAME:-gams_session}"

RUN_ID="$(date +%Y%m%d%H%M%S)"
BATCH_VALID="p0-8-valid-$RUN_ID"
BATCH_BAD="p0-8-bad-$RUN_ID"
BATCH_RETRY="p0-8-retry-$RUN_ID"
BATCH_STALE="p0-8-stale-$RUN_ID"
SESSION_TOKEN="p0-8-session-$RUN_ID"

WORKDIR="$(mktemp -d /tmp/p0-8-check.XXXXXX)"
# ingest 容器以 uid 10001 运行，需能进入临时目录读取 CSV
chmod 755 "$WORKDIR"
PASS_COUNT=0
STACK_UP=0
TOKEN_CREATED=0

info() { printf '[INFO] %s\n' "$*"; }
pass() { PASS_COUNT=$((PASS_COUNT + 1)); printf '[PASS] %s\n' "$*"; }
fail() { printf '[FAIL] %s\n' "$*" >&2; exit 1; }

compose() { docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE" "$@"; }

main_sql() {
  compose exec -T -e "MYSQL_PWD=${GAMS_PROD_MAIN_ROOT_PW:?deploy/.env 缺少 GAMS_PROD_MAIN_ROOT_PW}" \
    mysql-main mysql --default-character-set=utf8mb4 -uroot -N -B gams "$@"
}

audit_sql() {
  compose exec -T -e "MYSQL_PWD=${GAMS_PROD_AUDIT_ROOT_PW:?deploy/.env 缺少 GAMS_PROD_AUDIT_ROOT_PW}" \
    mysql-audit mysql --default-character-set=utf8mb4 -uroot -N -B gams_audit "$@"
}

redis_cli() {
  compose exec -T -e "REDISCLI_AUTH=${GAMS_PROD_REDIS_PW:?deploy/.env 缺少 GAMS_PROD_REDIS_PW}" \
    redis redis-cli "$@"
}

wait_sql() {
  local label="$1" query="$2" expected="$3" timeout="${4:-180}" deadline actual
  deadline=$((SECONDS + timeout))
  while ((SECONDS < deadline)); do
    actual="$(main_sql -e "$query" | tr -d '[:space:]')"
    if [[ "$actual" == "$expected" ]]; then
      pass "$label"
      return 0
    fi
    sleep 5
  done
  actual="$(main_sql -e "$query" | tr -d '[:space:]')"
  fail "$label 超时：期望 [$expected]，当前 [$actual]"
}

assert_sql() {
  local label="$1" query="$2" expected="$3" actual
  actual="$(main_sql -e "$query" | tr -d '[:space:]')"
  [[ "$actual" == "$expected" ]] || fail "$label：期望 [$expected]，实际 [$actual]"
  pass "$label"
}

wait_audit() {
  local label="$1" query="$2" expected="$3" timeout="${4:-60}" deadline actual
  deadline=$((SECONDS + timeout))
  while ((SECONDS < deadline)); do
    actual="$(audit_sql -e "$query" | tr -d '[:space:]')"
    if [[ "$actual" == "$expected" ]]; then
      pass "$label"
      return 0
    fi
    sleep 3
  done
  actual="$(audit_sql -e "$query" | tr -d '[:space:]')"
  fail "$label 超时：期望 [$expected]，当前 [$actual]"
}

wait_http_ready() {
  local deadline=$((SECONDS + 300))
  while ((SECONDS < deadline)); do
    if compose exec -T app python -c \
      "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3)" \
      >/dev/null 2>&1; then
      pass "app /healthz 就绪"
      return 0
    fi
    sleep 5
  done
  fail "app 在 300s 内未就绪，查看：docker compose logs app"
}

trigger_scan() {
  info "手动触发一次 staging 扫描（跳过扫描周期等待）"
  compose exec -T app python -c \
    "import asyncio; from app.modules.ops.scanner import scan_staging_once; print(asyncio.run(scan_staging_once(full=True)))"
}

trigger_queue() {
  info "手动触发一次队列处理"
  compose exec -T app python -c \
    "import asyncio; from app.modules.ops.queue import process_pending; print(asyncio.run(process_pending(limit=20)))"
}

settle_seconds() {
  compose exec -T app python -c \
    "from app.core.config import get_settings; print(get_settings().ingest_scan_settle_seconds)" |
    tail -n 1 | tr -d '[:space:]'
}

run_ingest() {
  local input="$1" manifest="$2" batch="$3" expected_exit="$4" rc=0
  info "ingest $batch"
  set +e
  docker run --rm \
    --network "$NETWORK" \
    --env-file "$ENV_FILE" \
    -v "$STAGING_ROOT:$STAGING_ROOT" \
    -v "$WORKDIR:$WORKDIR" \
    --entrypoint python \
    "$IMAGE" -m ingest \
    --source dc_library --dataset access_records \
    --input "$input" --manifest "$manifest" \
    --batch-id "$batch" --staging-dir "$STAGING_ROOT"
  rc=$?
  set -e
  [[ "$rc" -eq "$expected_exit" ]] || fail "ingest $batch 退出码 $rc，期望 $expected_exit"
}

# raw_row_id 即 BIANH，是 access_records 幂等键的一部分；
# 每个批次必须用不同前缀，否则后续批次会被判为「已存在重复」而写入 0 条。
make_csv() {
  local path="$1" prefix="$2" card1="$3" card2="$4" auth="$5"
  cat >"$path" <<EOF
BIANH,SJ,LX,KH,RZLX
${prefix}001,20261201080000,0,$card1,$auth
${prefix}002,20261201080100,1,$card2,$auth
EOF
  chmod 644 "$path"
}

make_manifest() {
  local path="$1" batch="$2"
  cat >"$path" <<EOF
{"batch_id":"$batch","declared_count":2}
EOF
  chmod 644 "$path"
}

batch_dir() { printf '%s/dc_library/access_records/%s' "$STAGING_ROOT" "$1"; }

cleanup() {
  local rc=$?
  if ((TOKEN_CREATED == 1)); then
    redis_cli DEL "gams:session:$SESSION_TOKEN" >/dev/null 2>&1 || true
  fi
  if ((STACK_UP == 1)) && ((rc == 0)) && [[ "$KEEP" != "1" ]]; then
    info "清理 p0-8 测试数据"
    main_sql -e "
      DELETE FROM access_records WHERE batch_id LIKE 'p0-8-%';
      DELETE FROM ingest_queue   WHERE batch_id LIKE 'p0-8-%';
      DELETE FROM ingest_batch   WHERE batch_id LIKE 'p0-8-%';
      DELETE FROM person_alias
       WHERE source_system='dc_library' AND source_pk IN ('P0T08C001','P0T08C002');
      DELETE FROM persons WHERE person_id IN ('P0T08P001','P0T08P002');
    " >/dev/null 2>&1 || true
    rm -rf "$(batch_dir "$BATCH_VALID")" "$(batch_dir "$BATCH_BAD")" \
           "$(batch_dir "$BATCH_RETRY")" "$(batch_dir "$BATCH_STALE")" 2>/dev/null || true
  elif ((rc == 0)) && [[ "$KEEP" == "1" ]]; then
    info "KEEP=1，保留测试数据：$BATCH_VALID / $BATCH_BAD / $BATCH_RETRY / $BATCH_STALE"
  fi
  rm -rf "$WORKDIR"
  exit "$rc"
}
trap cleanup EXIT

# ---------------------------------------------------------------- 0. 前置检查
[[ -f "$ENV_FILE" ]] || fail "缺少 $ENV_FILE（参考 deploy/.env.example）"
[[ -f "$COMPOSE_FILE" ]] || fail "缺少 $COMPOSE_FILE"
command -v docker >/dev/null || fail "未找到 docker"
command -v curl >/dev/null || fail "未找到 curl"

set -a
# shellcheck disable=SC1090
. "$ENV_FILE"
set +a

STAGING_ROOT="${GAMS_INGEST_STAGING_DIR:-/data/gams/staging}"
[[ "$STAGING_ROOT" == /* ]] || fail "GAMS_INGEST_STAGING_DIR 必须是绝对路径，当前：$STAGING_ROOT"

info "项目根目录: $ROOT_DIR"
info "staging 根目录: $STAGING_ROOT"

# ---------------------------------------------------------------- 1. 启动编排
if [[ "$SKIP_BUILD" == "1" ]]; then
  compose up -d
else
  compose up -d --build
fi
STACK_UP=1

wait_http_ready

NETWORK="$(docker network ls --filter name=gams-internal --format '{{.Name}}' | head -n 1)"
[[ -n "$NETWORK" ]] || fail "未找到 gams-internal 网络"

docker image inspect "$IMAGE" >/dev/null 2>&1 || fail "镜像 $IMAGE 不存在，请先执行 compose build"

# staging 必须可写（ingest 以镜像默认用户 10001 运行）
if ! docker run --rm -v "$STAGING_ROOT:$STAGING_ROOT" --entrypoint python "$IMAGE" -c \
  'import os,sys; p=os.path.join(sys.argv[1], ".p0-8-probe"); open(p, "w").close(); os.remove(p)' \
  "$STAGING_ROOT" >/dev/null 2>&1; then
  fail "staging 根目录不可写：chown -R 10001:10001 $STAGING_ROOT"
fi
pass "staging 对容器用户可写"

# ---------------------------------------------------------------- 2. 种子数据
info "写入测试人员、别名与门点"
main_sql <<'SQL'
INSERT INTO persons
  (person_id, student_no, name, dept_id, dept_name, person_type, status,
   source_system, created_at, updated_at)
VALUES
  ('P0T08P001', 'P0T08S001', 'P0-8联调甲', 'D08', 'P0-8联调学院', 1, 1,
   'dc_library', NOW(3), NOW(3)),
  ('P0T08P002', 'P0T08S002', 'P0-8联调乙', 'D08', 'P0-8联调学院', 1, 1,
   'dc_library', NOW(3), NOW(3))
ON DUPLICATE KEY UPDATE
  student_no = VALUES(student_no),
  name = VALUES(name),
  dept_id = VALUES(dept_id),
  dept_name = VALUES(dept_name);

DELETE FROM person_alias
 WHERE source_system = 'dc_library'
   AND source_pk IN ('P0T08C001', 'P0T08C002');

INSERT INTO person_alias
  (source_system, alias_type, source_pk, person_id, created_at, updated_at)
VALUES
  ('dc_library', 'card_no', 'P0T08C001', 'P0T08P001', NOW(3), NOW(3)),
  ('dc_library', 'card_no', 'P0T08C002', 'P0T08P002', NOW(3), NOW(3));

INSERT INTO access_points
  (gate_id, gate_name, building_id, building_name, floor, area_code,
   device_id, device_type, direction_mode, status, source_system, updated_at)
VALUES
  ('LIB-MAIN', '图书馆主入口', 'B08', 'P0-8联调楼', '1F', 'A08',
   NULL, 4, 3, 1, 'dc_library', NOW(3))
ON DUPLICATE KEY UPDATE gate_id = gate_id;
SQL
pass "种子数据就绪"
assert_sql "种子中文按 utf8mb4 正确落库" \
  "SELECT COUNT(*) FROM persons WHERE person_id='P0T08P001' AND name='P0-8联调甲' AND dept_name='P0-8联调学院'" 1

SETTLE="$(settle_seconds)"
[[ "$SETTLE" =~ ^[0-9]+$ ]] || fail "读取 settle 配置失败：$SETTLE"
info "扫描静默期 ${SETTLE}s"

# ---------------------------------------------------------------- 3. 正常批次
make_csv "$WORKDIR/valid.csv" "P08V${RUN_ID}" P0T08C001 P0T08C002 人脸识别
make_manifest "$WORKDIR/valid.json" "$BATCH_VALID"
run_ingest "$WORKDIR/valid.csv" "$WORKDIR/valid.json" "$BATCH_VALID" 0
pass "有效批次 ingest 通过校验"

# 走真实定时器：settle + 扫描周期，最长等 180s
wait_sql "批次完成 status=5" \
  "SELECT status FROM ingest_batch WHERE batch_id='$BATCH_VALID'" 5 180
wait_sql "队列成功 status=3" \
  "SELECT status FROM ingest_queue WHERE batch_id='$BATCH_VALID'" 3 60
assert_sql "批次写入 2 条流水" \
  "SELECT COUNT(*) FROM access_records WHERE batch_id='$BATCH_VALID'" 2
assert_sql "流水的 ingest_at 已填写" \
  "SELECT COUNT(*) FROM access_records WHERE batch_id='$BATCH_VALID' AND ingest_at IS NOT NULL" 2
assert_sql "队列仅一行" \
  "SELECT COUNT(*) FROM ingest_queue WHERE batch_id='$BATCH_VALID'" 1
assert_sql "重试次数为 0" \
  "SELECT retry_count FROM ingest_queue WHERE batch_id='$BATCH_VALID'" 0

# 幂等：再次触发扫描，不得重复入队或重复写流水
sleep "$((SETTLE + 2))"
trigger_scan
assert_sql "重复扫描后队列仍为一行" \
  "SELECT COUNT(*) FROM ingest_queue WHERE batch_id='$BATCH_VALID'" 1
assert_sql "重复扫描后流水仍为 2 条" \
  "SELECT COUNT(*) FROM access_records WHERE batch_id='$BATCH_VALID'" 2
pass "重复扫描幂等"

# ---------------------------------------------------------------- 4. 整批拒收
make_csv "$WORKDIR/bad.csv" "P08X${RUN_ID}" P0T08C001 P0T08C002 指纹
make_manifest "$WORKDIR/bad.json" "$BATCH_BAD"
run_ingest "$WORKDIR/bad.csv" "$WORKDIR/bad.json" "$BATCH_BAD" 2
pass "无效批次 ingest 返回退出码 2"

sleep "$((SETTLE + 2))"
trigger_scan
wait_sql "拒收批次登记 status=6" \
  "SELECT status FROM ingest_batch WHERE batch_id='$BATCH_BAD'" 6 60
assert_sql "拒收原因非空" \
  "SELECT COUNT(*) FROM ingest_batch WHERE batch_id='$BATCH_BAD' AND reject_reason IS NOT NULL" 1
assert_sql "拒收批次未入队" \
  "SELECT COUNT(*) FROM ingest_queue WHERE batch_id='$BATCH_BAD'" 0
assert_sql "拒收批次无流水" \
  "SELECT COUNT(*) FROM access_records WHERE batch_id='$BATCH_BAD'" 0

# ---------------------------------------------------------------- 5. HTTP 查询与审计
info "向 Redis 注入 sys_admin 测试会话"
redis_cli SET "gams:session:$SESSION_TOKEN" \
  '{"user_id":"p0-8-check","role":"sys_admin","dept_ids":[],"building_ids":[]}' EX 3600 \
  >/dev/null
TOKEN_CREATED=1
COOKIE="${COOKIE_NAME}=${SESSION_TOKEN}"

code="$(curl -sS -o /dev/null -w '%{http_code}' "$API_BASE/api/v1/ops/ingest/batches")"
[[ "$code" == "401" ]] || fail "未登录访问期望 401，实际 $code"
pass "未登录访问返回 401"

LIST_BODY="$WORKDIR/list.json"
code="$(curl -sS -o "$LIST_BODY" -w '%{http_code}' \
  -H "Cookie: $COOKIE" \
  "$API_BASE/api/v1/ops/ingest/batches?source_system=dc_library&page=1&size=50")"
[[ "$code" == "200" ]] || fail "批次列表期望 200，实际 $code"
grep -q "$BATCH_VALID" "$LIST_BODY" || fail "列表响应缺少 $BATCH_VALID"
grep -q "$BATCH_BAD" "$LIST_BODY" || fail "列表响应缺少 $BATCH_BAD"
if grep -q "$STAGING_ROOT" "$LIST_BODY"; then
  fail "列表响应泄露了 staging 绝对路径"
fi
pass "批次列表返回且不含绝对路径"

code="$(curl -sS -o "$WORKDIR/detail.json" -w '%{http_code}' \
  -H "Cookie: $COOKIE" "$API_BASE/api/v1/ops/ingest/batches/$BATCH_VALID")"
[[ "$code" == "200" ]] || fail "批次详情期望 200，实际 $code"
grep -q '"status":5' "$WORKDIR/detail.json" || grep -q '"status": 5' "$WORKDIR/detail.json" ||
  fail "详情状态不是 5"
grep -q '"queue"' "$WORKDIR/detail.json" || fail "详情缺少 queue 字段"
pass "批次详情结构正确"

# ---------------------------------------------------------------- 6. 失败重试
make_csv "$WORKDIR/retry.csv" "P08R${RUN_ID}" P0T08C001 P0T08C002 校园卡
make_manifest "$WORKDIR/retry.json" "$BATCH_RETRY"
run_ingest "$WORKDIR/retry.csv" "$WORKDIR/retry.json" "$BATCH_RETRY" 0

RETRY_DIR="$(batch_dir "$BATCH_RETRY")"
main_sql -e "
  INSERT INTO ingest_batch
    (batch_id, source_system, dataset, declared_count, received_count,
     accepted_count, rejected_count, status, staging_path, started_at)
  VALUES
    ('$BATCH_RETRY', 'dc_library', 'access_records', 2, 2, 2, 0, 4, '$RETRY_DIR', NOW(3))
  ON DUPLICATE KEY UPDATE status = 4;
  INSERT INTO ingest_queue
    (batch_id, dataset, source_system, staging_path, status, retry_count,
     last_error, enqueued_at, updated_at)
  VALUES
    ('$BATCH_RETRY', 'access_records', 'dc_library', '$RETRY_DIR', 4, 3,
     'RuntimeError: synthetic failure', NOW(3) - INTERVAL 10 MINUTE, NOW(3) - INTERVAL 10 MINUTE)
  ON DUPLICATE KEY UPDATE
    status = 4,
    retry_count = 3,
    last_error = 'RuntimeError: synthetic failure',
    updated_at = NOW(3) - INTERVAL 10 MINUTE;
"
info "构造失败队列行完成"

code="$(curl -sS -o "$WORKDIR/retry-response.json" -w '%{http_code}' -X POST \
  -H "Cookie: $COOKIE" "$API_BASE/api/v1/ops/ingest/batches/$BATCH_RETRY/retry")"
[[ "$code" == "200" ]] || fail "重试接口期望 200，实际 $code"
grep -qE '"code"[[:space:]]*:[[:space:]]*0' "$WORKDIR/retry-response.json" ||
  fail "重试响应 code 非 0"
pass "重试接口返回成功"
assert_sql "重试后队列回到待处理" \
  "SELECT COUNT(*) FROM ingest_queue WHERE batch_id='$BATCH_RETRY' AND status IN (1,2,3)" 1
assert_sql "重试后 retry_count=4" \
  "SELECT retry_count FROM ingest_queue WHERE batch_id='$BATCH_RETRY'" 4
assert_sql "last_error 已清空" \
  "SELECT COUNT(*) FROM ingest_queue WHERE batch_id='$BATCH_RETRY' AND last_error IS NULL" 1

trigger_queue
wait_sql "重试批次最终成功 status=3" \
  "SELECT status FROM ingest_queue WHERE batch_id='$BATCH_RETRY'" 3 60
# 队列成功时 apply_report 已提交，批次状态与流水同一事务内落库
assert_sql "重试批次完成 status=5" \
  "SELECT status FROM ingest_batch WHERE batch_id='$BATCH_RETRY'" 5
assert_sql "重试批次写入 2 条流水" \
  "SELECT COUNT(*) FROM access_records WHERE batch_id='$BATCH_RETRY'" 2

wait_audit "重试审计 SUCCESS 已落库" \
  "SELECT COUNT(*) FROM audit_log WHERE action='INGEST_RETRY' AND target_id='$BATCH_RETRY' AND outcome='SUCCESS'" 1 30
wait_audit "重试审计 ATTEMPT 已落库" \
  "SELECT COUNT(*) FROM audit_log WHERE action='INGEST_RETRY' AND target_id='$BATCH_RETRY' AND outcome='ATTEMPT'" 1 30
# 列表与详情各写一条 QUERY 审计，只要求「至少一条」：COUNT(*) >= 1 返回 1
wait_audit "查询审计已落库" \
  "SELECT COUNT(*) >= 1 FROM audit_log WHERE action='QUERY' AND user_id='p0-8-check'" 1 30

# ---------------------------------------------------------------- 7. 崩溃自愈
make_csv "$WORKDIR/stale.csv" "P08S${RUN_ID}" P0T08C001 P0T08C002 二维码
make_manifest "$WORKDIR/stale.json" "$BATCH_STALE"
run_ingest "$WORKDIR/stale.csv" "$WORKDIR/stale.json" "$BATCH_STALE" 0

STALE_DIR="$(batch_dir "$BATCH_STALE")"
main_sql -e "
  INSERT INTO ingest_queue
    (batch_id, dataset, source_system, staging_path, status, retry_count,
     last_error, enqueued_at, updated_at)
  VALUES
    ('$BATCH_STALE', 'access_records', 'dc_library', '$STALE_DIR', 2, 0,
     NULL, NOW(3) - INTERVAL 2 HOUR, NOW(3) - INTERVAL 2 HOUR)
  ON DUPLICATE KEY UPDATE
    status = 2,
    retry_count = 0,
    last_error = NULL,
    updated_at = NOW(3) - INTERVAL 2 HOUR;
"
assert_sql "已构造超时处理中行" \
  "SELECT status FROM ingest_queue WHERE batch_id='$BATCH_STALE'" 2

info "重启 app 触发启动回收"
compose restart app
wait_http_ready
wait_sql "陈旧行被回收并最终成功 status=3" \
  "SELECT status FROM ingest_queue WHERE batch_id='$BATCH_STALE'" 3 240
assert_sql "崩溃恢复批次完成 status=5" \
  "SELECT status FROM ingest_batch WHERE batch_id='$BATCH_STALE'" 5

# ---------------------------------------------------------------- 8. 汇总
printf '\n========== P0-8 联调结果 ==========\n'
printf '通过检查项: %s\n' "$PASS_COUNT"
printf '批次: %s / %s / %s / %s\n' \
  "$BATCH_VALID" "$BATCH_BAD" "$BATCH_RETRY" "$BATCH_STALE"
printf '结论: PASS\n'
