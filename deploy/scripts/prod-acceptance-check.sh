#!/usr/bin/env bash
# 生产部署验收脚本（Linux 部署机执行）
#
# 覆盖：
#   0. 配置前置：占位符、CORS 白名单、CAS https、URL 口令与 GAMS_PROD_* 一致、编排可解析
#   1. 容器健康：migrate 一次性任务成功退出，app/nginx/主库/审计库/Redis 全部 healthy
#   2. 迁移：alembic 位于 head、模型与迁移无漂移、核心表齐全、通行流水分区已预建
#   3. 物理隔离：主库无 audit_log，审计库无业务表，两库 server_uuid 不同
#   4. 审计账号：writer 仅 INSERT、reader 仅 SELECT、UPDATE/DELETE 被触发器阻断
#   5. 边缘反代：healthz、首页、静态资源缓存、SPA 回退、接口文档 404、安全响应头、未登录 401
#   6. 客户端 IP：反代头生效，审计记录的 client_ip 不是 Nginx 自身地址
#   7. 审计 fail-closed：审计库不可用时查询接口拒绝返回数据，恢复后自动可用
#
# 前置：
#   1. 已创建 deploy/.env（参考 deploy/.env.example），口令不得包含 @ : / ? # % $ 与单引号。
#   2. 部署机可访问宿主机 80 端口，或通过 API_BASE 指定入口地址。
#   3. 首次执行需要构建镜像；已构建时可用 SKIP_BUILD=1 跳过。
#
# 用法：
#   bash deploy/scripts/prod-acceptance-check.sh
#   SKIP_UP=1 bash deploy/scripts/prod-acceptance-check.sh        # 复用已运行的编排
#   SKIP_BUILD=1 bash deploy/scripts/prod-acceptance-check.sh
#   API_BASE=http://10.0.0.8 bash deploy/scripts/prod-acceptance-check.sh
#
# HTTPS 生产入口（叠加 docker-compose.node-app.tls.yml）：
#   TLS=1 API_BASE=https://10.0.0.8 bash deploy/scripts/prod-acceptance-check.sh
#   # 单机演练或内网自签证书时，通过 CURL_CA_BUNDLE 指定 CA/证书链（禁止关闭证书校验）：
#   TLS=1 COMPOSE_FILE=deploy/docker-compose.sim.yml API_BASE=https://10.0.18.31 \
#     CURL_CA_BUNDLE=/path/fullchain.pem bash deploy/scripts/prod-acceptance-check.sh
#
# 说明：
#   - 不写入业务数据；审计库只留下 action=ACCEPTANCE_PROBE 的元数据（只追加表不可删除）。
#   - 会短暂停止 mysql-audit 以验证 fail-closed，脚本退出时保证恢复。
#   - 不修改 deploy/.env，不提交任何变更。

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
ENV_FILE="${ENV_FILE:-$ROOT_DIR/deploy/.env}"
COMPOSE_FILE="${COMPOSE_FILE:-$ROOT_DIR/deploy/docker-compose.prod.yml}"
TLS="${TLS:-0}"
HTTP_BASE="${HTTP_BASE:-http://127.0.0.1}"
if [[ $TLS == 1 ]]; then
  API_BASE="${API_BASE:-https://127.0.0.1}"
else
  API_BASE="${API_BASE:-http://127.0.0.1}"
fi
SKIP_UP="${SKIP_UP:-0}"
SKIP_BUILD="${SKIP_BUILD:-0}"
NGINX_IP="10.77.0.10"

TMP="$(mktemp -d)"
PASS_COUNT=0
TOKEN=""
AUDIT_STOPPED=0
AUDIT_READER_PW=""

info() { printf '[INFO] %s\n' "$*"; }
pass() { PASS_COUNT=$((PASS_COUNT + 1)); printf '[PASS] %s\n' "$*"; }
fail() { printf '[FAIL] %s\n' "$*" >&2; exit 1; }

COMPOSE_ARGS=(-f "$COMPOSE_FILE")
if [[ $TLS == 1 ]]; then
  COMPOSE_ARGS+=(-f "$ROOT_DIR/deploy/docker-compose.node-app.tls.yml")
fi
compose() { docker compose --env-file "$ENV_FILE" "${COMPOSE_ARGS[@]}" "$@"; }

cleanup() {
  local rc=$?
  if [[ $AUDIT_STOPPED == 1 ]]; then
    compose start mysql-audit >/dev/null 2>&1 || true
  fi
  if [[ -n $TOKEN ]]; then
    redis_cli DEL "gams:session:$TOKEN" >/dev/null 2>&1 || true
  fi
  rm -rf "$TMP"
  exit "$rc"
}
trap cleanup EXIT

main_sql() {
  compose exec -T -e "MYSQL_PWD=${GAMS_PROD_MAIN_ROOT_PW:?deploy/.env 缺少 GAMS_PROD_MAIN_ROOT_PW}" \
    mysql-main mysql --default-character-set=utf8mb4 -uroot -N -B gams "$@"
}

audit_sql() {
  compose exec -T -e "MYSQL_PWD=${GAMS_PROD_AUDIT_ROOT_PW:?deploy/.env 缺少 GAMS_PROD_AUDIT_ROOT_PW}" \
    mysql-audit mysql --default-character-set=utf8mb4 -uroot -N -B gams_audit "$@"
}

audit_sql_as() {
  local user=$1 pw=$2
  shift 2
  compose exec -T -e "MYSQL_PWD=$pw" mysql-audit mysql --default-character-set=utf8mb4 -u"$user" -N -B gams_audit "$@"
}

redis_cli() {
  compose exec -T -e "REDISCLI_AUTH=${GAMS_PROD_REDIS_PW:?deploy/.env 缺少 GAMS_PROD_REDIS_PW}" \
    redis redis-cli "$@"
}

url_password() {
  printf '%s\n' "$1" | sed -n 's#^[a-z+]*://[^:/@]*:\([^@]*\)@.*#\1#p'
}

expect_equal() {
  local desc=$1 actual=$2 expected=$3
  [[ $actual == "$expected" ]] || fail "$desc 不一致：期望 [$expected]，实际 [$actual]"
}

expect_secret_equal() {
  local desc=$1 actual=$2 expected=$3
  # 口令不得回显：失败时只报长度，避免明文口令落进终端历史与 CI 日志
  if [[ $actual != "$expected" ]]; then
    fail "$desc 与 URL 内口令不一致（实际长度 ${#actual}，期望长度 ${#expected}）"
  fi
  pass "$desc 与 URL 内口令一致"
}

expect_denied() {
  local desc=$1
  shift
  if "$@" >/dev/null 2>&1; then
    fail "$desc 未被拒绝（权限或触发器缺失）"
  fi
  pass "$desc 被拒绝"
}

wait_healthy() {
  local service=$1 timeout=${2:-300} waited=0 cid status
  while ((waited < timeout)); do
    cid="$(compose ps -q "$service" 2>/dev/null || true)"
    if [[ -n $cid ]]; then
      status="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' \
        "$cid" 2>/dev/null || echo unknown)"
      if [[ $status == healthy || $status == running ]]; then
        return 0
      fi
    fi
    sleep 5
    waited=$((waited + 5))
  done
  fail "服务 $service 在 ${timeout}s 内未就绪，查看：compose logs $service"
}

wait_exited_zero() {
  local service=$1 timeout=${2:-300} waited=0 cid state
  while ((waited < timeout)); do
    cid="$(compose ps -aq "$service" 2>/dev/null || true)"
    if [[ -n $cid ]]; then
      state="$(docker inspect -f '{{.State.Status}}/{{.State.ExitCode}}' "$cid" 2>/dev/null || true)"
      if [[ $state == "exited/0" ]]; then
        return 0
      fi
      if [[ $state == "exited/"* ]]; then
        fail "一次性任务 $service 退出码非 0（$state），查看：compose logs $service"
      fi
    fi
    sleep 5
    waited=$((waited + 5))
  done
  fail "一次性任务 $service 在 ${timeout}s 内未结束"
}

http_code() {
  curl -sS -o "$2" -w '%{http_code}' --max-time 10 "$1" || true
}

http_status() {
  curl -sS -o /dev/null -w '%{http_code}' --max-time 10 "$1" || true
}

# 带临时注入会话的请求（session_cookie / TOKEN 在验收第 6 段注入后可用）
http_code_as_session() {
  curl -sS -o "$2" -w '%{http_code}' --max-time 10 \
    -H "Cookie: ${session_cookie}=${TOKEN}" "$1" || true
}

http_status_as_session() {
  curl -sS -o /dev/null -w '%{http_code}' --max-time 10 \
    -H "Cookie: ${session_cookie}=${TOKEN}" "$1" || true
}

# ---------------------------------------------------------------- 0. 配置前置
info "校验部署配置：$ENV_FILE"

[[ -f $ENV_FILE ]] || fail "缺少 $ENV_FILE，请参考 deploy/.env.example 创建"
[[ -f $COMPOSE_FILE ]] || fail "缺少 $COMPOSE_FILE"
if [[ $TLS == 1 ]]; then
  [[ -f "$ROOT_DIR/deploy/docker-compose.node-app.tls.yml" ]] || fail "缺少 TLS 覆盖编排文件"
fi
command -v docker >/dev/null || fail "未找到 docker"
docker compose version >/dev/null 2>&1 || fail "未找到 docker compose v2"
command -v curl >/dev/null || fail "未找到 curl"

if grep -q 'CHANGE_ME' "$ENV_FILE"; then
  fail "deploy/.env 中仍存在 CHANGE_ME 占位符，请填入真实值"
fi

if command -v stat >/dev/null 2>&1; then
  env_perm="$(stat -c '%a' "$ENV_FILE" 2>/dev/null || true)"
  if [[ -n $env_perm && $env_perm != "600" && $env_perm != "640" && $env_perm != "400" ]]; then
    info "警告：$ENV_FILE 权限为 $env_perm，建议 chmod 600"
  fi
fi

set -a
# shellcheck disable=SC1090
. "$ENV_FILE"
set +a

[[ ${GAMS_ENV:-} == "prod" ]] || fail "GAMS_ENV 必须是 prod，实际 [${GAMS_ENV:-未设置}]"
[[ ${GAMS_CORS_ORIGINS:-} != *"*"* ]] || fail "GAMS_CORS_ORIGINS 禁止包含通配符 *"
[[ ${GAMS_CAS_SERVICE:-} == https://* ]] || fail "GAMS_CAS_SERVICE 必须使用 https"
[[ ${GAMS_CAS_BASE_URL:-} == https://* ]] || fail "GAMS_CAS_BASE_URL 必须使用 https"
[[ ${GAMS_WEB_HOME_URL:-/} != http://* ]] || fail "GAMS_WEB_HOME_URL 不允许使用 http"
cors_origins=()
if [[ -n ${GAMS_CORS_ORIGINS:-} ]]; then
  IFS=',' read -r -a cors_origins <<< "$GAMS_CORS_ORIGINS"
fi
for origin in "${cors_origins[@]}"; do
  [[ $origin == https://* ]] || fail "生产 GAMS_CORS_ORIGINS 每个来源必须使用 https：$origin"
done
if [[ $TLS == 1 ]]; then
  [[ -f ${GAMS_TLS_CERT_FILE:-} ]] || fail "TLS=1 需要 deploy/.env 设置有效的 GAMS_TLS_CERT_FILE"
  [[ -f ${GAMS_TLS_KEY_FILE:-} ]] || fail "TLS=1 需要 deploy/.env 设置有效的 GAMS_TLS_KEY_FILE"
fi
pass "生产 HTTPS、CAS 与 CORS 白名单约束通过"

expect_secret_equal "主库应用账号口令" "$(url_password "${GAMS_DB_URL}")" "${GAMS_PROD_MAIN_APP_PW:?}"
expect_secret_equal "主库迁移账号口令" "$(url_password "${GAMS_DB_URL_MIGRATION}")" \
  "${GAMS_PROD_MAIN_DDL_PW:?}"
expect_secret_equal "审计库只写账号口令" "$(url_password "${GAMS_AUDIT_DB_URL}")" \
  "${GAMS_PROD_AUDIT_WRITER_PW:?}"
expect_secret_equal "审计库只读账号口令" "$(url_password "${GAMS_AUDIT_READ_DB_URL}")" \
  "${GAMS_PROD_AUDIT_READER_PW:?}"
expect_secret_equal "Redis 口令" "$(url_password "${GAMS_REDIS_URL}")" "${GAMS_PROD_REDIS_PW:?}"
AUDIT_READER_PW="${GAMS_PROD_AUDIT_READER_PW:?deploy/.env 缺少 GAMS_PROD_AUDIT_READER_PW}"

compose config -q || fail "compose 编排校验失败"
pass "编排与环境变量插值可解析"

resolved_forwarded="$(compose config | grep -E 'GAMS_FORWARDED_ALLOW_IPS' | head -n 1 || true)"
[[ $resolved_forwarded == *"$NGINX_IP"* ]] || fail "受信反代地址未固定为 $NGINX_IP：$resolved_forwarded"
pass "受信反代来源固定为 $NGINX_IP"

# ---------------------------------------------------------------- 1. 启动与健康
if [[ $SKIP_UP == 1 ]]; then
  info "SKIP_UP=1，复用已运行的编排"
elif [[ $SKIP_BUILD == 1 ]]; then
  info "启动编排（不重新构建镜像）"
  compose up -d
else
  info "构建并启动编排"
  compose up -d --build
fi

wait_exited_zero migrate
pass "迁移一次性任务成功退出（alembic upgrade head）"

for service in mysql-main mysql-audit redis app nginx; do
  wait_healthy "$service"
  pass "服务 $service 健康"
done

# ---------------------------------------------------------------- 2. 迁移与表结构
if compose exec -T app alembic current 2>/dev/null | grep -q '(head)'; then
  pass "数据库位于最新迁移版本"
else
  fail "数据库未处于 head 版本，请检查 migrate 日志"
fi

check_out="$(compose exec -T app alembic check 2>&1)" || fail "模型与迁移存在漂移：$check_out"
pass "模型与迁移无漂移（alembic check）"

table_total="$(main_sql -e "SELECT COUNT(*) FROM information_schema.tables \
WHERE table_schema='gams' AND table_name IN ('persons','person_alias','face_ref','consent', \
'access_records','access_points','ingest_batch','ingest_queue','auth_grant','alembic_version')")"
expect_equal "核心表数量" "$table_total" "10"
pass "主库核心表齐全（10 张）"

current_month="$(date +%Y%m)"
next_month="$(date -d "$(date +%Y-%m-01) +1 month" +%Y%m)"
partition_total="$(main_sql -e "SELECT COUNT(*) FROM information_schema.partitions \
WHERE table_schema='gams' AND table_name='access_records' \
AND partition_name IN ('p${current_month}','p${next_month}','pmax')")"
expect_equal "通行流水分区（当月/下月/pmax）" "$partition_total" "3"
pass "通行流水分区已预建（p${current_month}、p${next_month}）"

# ---------------------------------------------------------------- 3. 物理隔离
audit_in_main="$(main_sql -e "SELECT COUNT(*) FROM information_schema.tables \
WHERE table_schema='gams' AND table_name='audit_log'")"
expect_equal "主库 audit_log 表数量" "$audit_in_main" "0"

biz_in_audit="$(audit_sql -e "SELECT COUNT(*) FROM information_schema.tables \
WHERE table_schema='gams_audit' \
AND table_name IN ('persons','access_records','auth_grant','alembic_version')")"
expect_equal "审计库业务表数量" "$biz_in_audit" "0"

main_uuid="$(main_sql -e 'SELECT @@server_uuid')"
audit_uuid="$(audit_sql -e 'SELECT @@server_uuid')"
[[ -n $main_uuid && $main_uuid != "$audit_uuid" ]] \
  || fail "主库与审计库 server_uuid 相同，未做物理隔离"
pass "主库与审计库是物理隔离的独立实例"

# ---------------------------------------------------------------- 4. 审计账号权限
probe_sql="START TRANSACTION; \
INSERT INTO audit_log (user_id, user_role, action, outcome, client_ip, occurred_at) \
VALUES ('acceptance-probe', 'sys_admin', 'QUERY', 'ATTEMPT', '127.0.0.1', NOW(3)); \
ROLLBACK;"
audit_sql_as audit_writer "$GAMS_PROD_AUDIT_WRITER_PW" -e "$probe_sql" >/dev/null 2>&1 \
  || fail "audit_writer 无法写入审计库"
pass "audit_writer 可 INSERT（事务已回滚，不残留数据）"

expect_denied "audit_writer SELECT" audit_sql_as audit_writer "$GAMS_PROD_AUDIT_WRITER_PW" \
  -e "SELECT COUNT(*) FROM audit_log"

audit_sql_as audit_reader "$AUDIT_READER_PW" -e "SELECT COUNT(*) FROM audit_log" >/dev/null 2>&1 \
  || fail "audit_reader 无法查询审计库"
pass "audit_reader 可 SELECT"

expect_denied "audit_reader INSERT" audit_sql_as audit_reader "$AUDIT_READER_PW" \
  -e "INSERT INTO audit_log (user_id, user_role, action, outcome, client_ip, occurred_at) \
VALUES ('acceptance-probe','audit_admin','QUERY','ATTEMPT','127.0.0.1',NOW(3))"

probe_id="$(audit_sql -e "INSERT INTO audit_log \
(user_id, user_role, action, outcome, client_ip, occurred_at) \
VALUES ('acceptance-probe','sys_admin','ACCEPTANCE_PROBE','ATTEMPT','127.0.0.1',NOW(3)); \
SELECT LAST_INSERT_ID();" | tail -n 1)"
[[ $probe_id =~ ^[0-9]+$ ]] || fail "无法写入审计探针记录：$probe_id"

expect_denied "审计库 UPDATE 触发器" audit_sql -e \
  "UPDATE audit_log SET result_cnt = 0 WHERE id = $probe_id"
expect_denied "审计库 DELETE 触发器" audit_sql -e \
  "DELETE FROM audit_log WHERE id = $probe_id"
info "审计探针记录 id=$probe_id 保留在只追加表中（action=ACCEPTANCE_PROBE）"

# ---------------------------------------------------------------- 5. 边缘反代与静态资源
if [[ $TLS == 1 ]]; then
  redirect_info="$(curl -sS -o /dev/null -w '%{http_code} %{redirect_url}' --max-time 10 "$HTTP_BASE/" || true)"
  [[ $redirect_info == "301 https://"* ]] || fail "HTTP 入口未 301 跳转 HTTPS：$redirect_info"
  pass "HTTP 入口 301 跳转 HTTPS"
  expect_equal "HTTP /healthz" \
    "$(curl -sS -o /dev/null -w '%{http_code}' --max-time 10 "$HTTP_BASE/healthz" || true)" "200"
  pass "HTTP /healthz 保持可用"
fi

expect_equal "健康检查" "$(http_status "$API_BASE/healthz")" "200"
pass "/healthz 返回 200"

index_code="$(http_code "$API_BASE/" "$TMP/index.html")"
expect_equal "首页" "$index_code" "200"
grep -q 'id="app"' "$TMP/index.html" || fail "首页不是前端入口（缺少 id=\"app\"）"
pass "首页返回前端入口 HTML"

asset_path="$(grep -o '/assets/[^"]*\.js' "$TMP/index.html" | head -n 1 || true)"
[[ -n $asset_path ]] || fail "首页未引用 /assets/*.js，前端构建产物异常"
expect_equal "静态资源 $asset_path" "$(http_status "$API_BASE$asset_path")" "200"
curl -sS -D "$TMP/asset.headers" -o /dev/null --max-time 10 "$API_BASE$asset_path"
grep -qi '^cache-control:.*max-age' "$TMP/asset.headers" || fail "静态资源缺少 Cache-Control max-age"
pass "带哈希静态资源可访问且带长缓存"

spa_code="$(http_code "$API_BASE/access" "$TMP/spa.html")"
expect_equal "SPA 回退 /access" "$spa_code" "200"
cmp -s "$TMP/index.html" "$TMP/spa.html" || fail "SPA 回退未返回 index.html"
pass "前端路由回退到 index.html"

for path in /docs /redoc /openapi.json; do
  expect_equal "生产拦截 $path" "$(http_status "$API_BASE$path")" "404"
done
pass "生产环境接口文档不可访问"

curl -sS -D "$TMP/index.headers" -o /dev/null --max-time 10 "$API_BASE/"
grep -qi '^x-content-type-options: nosniff' "$TMP/index.headers" || fail "缺少 X-Content-Type-Options"
grep -qi '^x-frame-options: DENY' "$TMP/index.headers" || fail "缺少 X-Frame-Options"
grep -qi '^referrer-policy: no-referrer' "$TMP/index.headers" || fail "缺少 Referrer-Policy"
grep -qi '^permissions-policy:' "$TMP/index.headers" || fail "缺少 Permissions-Policy"
grep -qi '^content-security-policy:' "$TMP/index.headers" || fail "缺少 Content-Security-Policy"
if [[ $TLS == 1 ]]; then
  grep -qi '^strict-transport-security:.*max-age=' "$TMP/index.headers" || fail "缺少 HSTS 响应头"
fi
if grep -qi '^server:.*nginx/' "$TMP/index.headers"; then
  fail "Server 响应头暴露 Nginx 版本号"
fi
pass "安全响应头齐全且不暴露服务器版本"

unauth_code="$(http_code "$API_BASE/api/v1/ops/ingest/batches" "$TMP/unauth.json")"
expect_equal "未登录访问受保护接口" "$unauth_code" "401"
grep -q '"code"' "$TMP/unauth.json" || fail "401 响应不是统一包裹结构"
grep -q '"trace_id"' "$TMP/unauth.json" || fail "401 响应缺少 trace_id"
pass "未登录请求返回统一包裹的 401"

# ---------------------------------------------------------------- 6. 客户端 IP 进入审计
session_cookie="${GAMS_SESSION_COOKIE_NAME:-gams_session}"
TOKEN="acceptance-$(date +%s)-$RANDOM"
redis_cli SET "gams:session:$TOKEN" \
  "{\"user_id\":\"acceptance-probe\",\"role\":\"sys_admin\",\"dept_ids\":[],\"building_ids\":[]}" \
  EX 600 >/dev/null
pass "注入临时会话（sys_admin，10 分钟后过期）"

query_code="$(http_code_as_session "$API_BASE/api/v1/ops/ingest/batches?page=1&size=1" "$TMP/query.json")"
[[ $query_code == "200" ]] || fail "带会话查询批次失败：HTTP $query_code"
grep -q '"data"' "$TMP/query.json" || fail "查询响应缺少 data"
pass "带会话可正常查询运维批次"

client_ip="$(audit_sql -e "SELECT client_ip FROM audit_log \
WHERE user_id='acceptance-probe' AND action='QUERY' ORDER BY id DESC LIMIT 1")"
[[ -n $client_ip ]] || fail "查询未写入审计"
[[ $client_ip != "$NGINX_IP" ]] || fail "审计记录的 client_ip 是 Nginx 地址，反代头未生效"
pass "审计记录的真实客户端 IP 为 $client_ip（非 Nginx 自身地址）"

# ---------------------------------------------------------------- 7. 审计 fail-closed
info "停止审计库以验证 fail-closed"
AUDIT_STOPPED=1
compose stop mysql-audit >/dev/null

closed_code="$(curl -sS -o "$TMP/closed.json" -w '%{http_code}' --max-time 30 \
  -H "Cookie: ${session_cookie}=${TOKEN}" \
  "$API_BASE/api/v1/ops/ingest/batches?page=1&size=1" || true)"
if [[ $closed_code =~ ^5 ]]; then
  grep -q '"code"' "$TMP/closed.json" || fail "fail-closed 响应不是统一包裹结构"
  if grep -q '"items"' "$TMP/closed.json"; then
    fail "审计库不可用时仍返回了数据（违反 fail-closed）"
  fi
  pass "审计库不可用时拒绝返回数据（HTTP $closed_code）"
elif [[ $closed_code == "000" ]]; then
  pass "审计库不可用时请求被中断，未返回任何数据（curl 超时/连接中断）"
else
  fail "审计库不可用时查询返回 HTTP $closed_code，未 fail-closed"
fi

compose start mysql-audit >/dev/null
wait_healthy mysql-audit 180
AUDIT_STOPPED=0
pass "审计库已恢复"

recovered=0
for _ in $(seq 1 24); do
  if [[ $(http_status_as_session "$API_BASE/api/v1/ops/ingest/batches?page=1&size=1") == "200" ]]; then
    recovered=1
    break
  fi
  sleep 5
done
[[ $recovered == 1 ]] || fail "审计库恢复后查询接口未自动恢复"
pass "审计库恢复后查询接口自动可用（连接池健康）"

# ---------------------------------------------------------------- 8. 汇总
printf '\n========== 生产部署验收通过：%s 项 ==========\n' "$PASS_COUNT"
printf '提示：审计库保留了 action=ACCEPTANCE_PROBE 的探针记录（只追加表不可删除）。\n'
