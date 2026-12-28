#!/usr/bin/env bash
# 三机部署前配置核对（在应用节点执行；不启动容器、不修改配置、不回显任何口令）
#
# 覆盖：
#   1. deploy/.env 未被 Git 跟踪，且不存在 CHANGE_ME 占位符
#   2. 生产 HTTPS 约束：CAS base/service、CORS 来源、绝对首页地址
#   3. 应用节点 TLS 证书与私钥可读、未过期且互相匹配
#   4. 三机连接串：账号/口令一致、主库与审计库节点分离、端口与绑定 IP 一致
#   5. 最小来源限制：MySQL 账号来源必须等于应用节点内网 IP，禁止 %
#   6. Redis 使用 compose 服务名且带口令
#   7. 三机 compose（含 TLS 覆盖文件）配置可解析，受信反代地址固定为 10.77.0.10
#
# 用法：
#   bash deploy/scripts/three-node-preflight.sh
#   ENV_FILE=/path/to/deploy.env bash deploy/scripts/three-node-preflight.sh

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
ENV_FILE="${ENV_FILE:-$ROOT_DIR/deploy/.env}"
PASS_COUNT=0

info() { printf '[INFO] %s\n' "$*"; }
pass() { PASS_COUNT=$((PASS_COUNT + 1)); printf '[PASS] %s\n' "$*"; }
fail() { printf '[FAIL] %s\n' "$*" >&2; exit 1; }

[[ -f $ENV_FILE ]] || fail "缺少 $ENV_FILE，请参考 deploy/.env.example 创建"
if grep -q 'CHANGE_ME' "$ENV_FILE"; then
  fail "$ENV_FILE 中仍存在 CHANGE_ME 占位符，请填入真实值"
fi
pass "deploy/.env 已填写，无占位符"

if command -v git >/dev/null 2>&1 && git -C "$ROOT_DIR" rev-parse --git-dir >/dev/null 2>&1; then
  if git -C "$ROOT_DIR" ls-files --error-unmatch deploy/.env >/dev/null 2>&1; then
    fail "deploy/.env 被 Git 跟踪，必须从版本库移除并轮换其中口令"
  fi
  pass "deploy/.env 未被 Git 跟踪"
fi

if command -v stat >/dev/null 2>&1; then
  env_perm="$(stat -c '%a' "$ENV_FILE" 2>/dev/null || true)"
  if [[ -n $env_perm && $env_perm != "600" && $env_perm != "640" && $env_perm != "400" ]]; then
    info "警告：$ENV_FILE 权限为 $env_perm，建议执行 chmod 600 deploy/.env"
  fi
fi

set -a
# shellcheck disable=SC1090
. "$ENV_FILE"
set +a

for cmd in docker python3; do
  command -v "$cmd" >/dev/null 2>&1 || fail "未找到 $cmd"
done
docker compose version >/dev/null 2>&1 || fail "未找到 docker compose v2"

[[ ${GAMS_ENV:-} == "prod" ]] || fail "GAMS_ENV 必须是 prod，实际 [${GAMS_ENV:-未设置}]"
[[ ${GAMS_CORS_ORIGINS:-} != *"*"* ]] || fail "GAMS_CORS_ORIGINS 禁止包含通配符 *"
[[ ${GAMS_CAS_BASE_URL:-} == https://* ]] || fail "GAMS_CAS_BASE_URL 必须使用 https"
[[ ${GAMS_CAS_SERVICE:-} == https://* ]] || fail "GAMS_CAS_SERVICE 必须使用 https"
[[ ${GAMS_WEB_HOME_URL:-/} != http://* ]] || fail "GAMS_WEB_HOME_URL 不允许使用 http"

cors_origins=()
if [[ -n ${GAMS_CORS_ORIGINS:-} ]]; then
  IFS=',' read -r -a cors_origins <<< "$GAMS_CORS_ORIGINS"
fi
for origin in "${cors_origins[@]}"; do
  [[ $origin == https://* ]] || fail "生产 GAMS_CORS_ORIGINS 每个来源必须使用 https：$origin"
done
pass "生产 HTTPS、CAS 与 CORS 白名单约束通过"

: "${GAMS_APP_NODE_IP:?deploy/.env 缺少 GAMS_APP_NODE_IP}"
: "${GAMS_TLS_CERT_FILE:?deploy/.env 缺少 GAMS_TLS_CERT_FILE}"
: "${GAMS_TLS_KEY_FILE:?deploy/.env 缺少 GAMS_TLS_KEY_FILE}"

export GAMS_ENV GAMS_CORS_ORIGINS GAMS_CAS_BASE_URL GAMS_CAS_SERVICE GAMS_WEB_HOME_URL
export GAMS_DB_URL GAMS_DB_URL_MIGRATION GAMS_AUDIT_DB_URL GAMS_AUDIT_READ_DB_URL GAMS_REDIS_URL
export GAMS_PROD_MAIN_APP_PW GAMS_PROD_MAIN_DDL_PW GAMS_PROD_AUDIT_WRITER_PW \
  GAMS_PROD_AUDIT_READER_PW GAMS_PROD_REDIS_PW
export GAMS_APP_NODE_IP GAMS_MAIN_DB_BIND_IP GAMS_MAIN_DB_PORT GAMS_AUDIT_DB_BIND_IP GAMS_AUDIT_DB_PORT
export GAMS_MAIN_APP_CLIENT_HOST GAMS_MAIN_DDL_CLIENT_HOST \
  GAMS_AUDIT_WRITER_CLIENT_HOST GAMS_AUDIT_READER_CLIENT_HOST

python3 - <<'PY'
from __future__ import annotations

import ipaddress
import os
import sys
from urllib.parse import urlparse


def fail(message: str) -> None:
    print(f"[FAIL] {message}", file=sys.stderr)
    raise SystemExit(1)


def private_ip(name: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    raw = os.environ.get(name, "").strip()
    try:
        addr = ipaddress.ip_address(raw)
    except ValueError:
        fail(f"{name} 不是合法 IP 地址")
    if addr.is_loopback or addr.is_unspecified or addr.is_multicast or addr.is_link_local:
        fail(f"{name} 不允许使用回环、未指定、组播或链路本地地址")
    if not addr.is_private:
        fail(f"{name} 必须是内网地址")
    return addr


app_ip = private_ip("GAMS_APP_NODE_IP")
main_bind = private_ip("GAMS_MAIN_DB_BIND_IP")
audit_bind = private_ip("GAMS_AUDIT_DB_BIND_IP")
if main_bind == audit_bind:
    fail("主库节点与审计库节点绑定 IP 相同，三机部署必须物理分离")

try:
    main_port = int(os.environ.get("GAMS_MAIN_DB_PORT", "3306"))
    audit_port = int(os.environ.get("GAMS_AUDIT_DB_PORT", "3306"))
except ValueError:
    fail("数据库端口必须是数字")
if not (1 <= main_port <= 65535 and 1 <= audit_port <= 65535):
    fail("数据库端口必须在 1-65535 之间")


def parse_mysql(name: str, expected_user: str, pw_name: str):
    raw = os.environ.get(name, "")
    if "CHANGE_ME" in raw:
        fail(f"{name} 仍包含 CHANGE_ME 占位符")
    parsed = urlparse(raw)
    if parsed.scheme != "mysql+asyncmy" or not parsed.hostname or not parsed.username:
        fail(f"{name} 必须是合法的 mysql+asyncmy 连接串")
    if parsed.username != expected_user:
        fail(f"{name} 必须使用账号 {expected_user}")
    expected_pw = os.environ.get(pw_name, "")
    if not expected_pw or parsed.password != expected_pw:
        fail(f"{name} 的口令与 {pw_name} 不一致（不输出密码）")
    return parsed


main_app = parse_mysql("GAMS_DB_URL", "gams_app", "GAMS_PROD_MAIN_APP_PW")
main_ddl = parse_mysql("GAMS_DB_URL_MIGRATION", "gams_ddl", "GAMS_PROD_MAIN_DDL_PW")
audit_writer = parse_mysql("GAMS_AUDIT_DB_URL", "audit_writer", "GAMS_PROD_AUDIT_WRITER_PW")
audit_reader = parse_mysql("GAMS_AUDIT_READ_DB_URL", "audit_reader", "GAMS_PROD_AUDIT_READER_PW")

if main_app.hostname != str(main_bind) or main_ddl.hostname != str(main_bind):
    fail("GAMS_DB_URL / GAMS_DB_URL_MIGRATION 主机必须等于 GAMS_MAIN_DB_BIND_IP")
if audit_writer.hostname != str(audit_bind) or audit_reader.hostname != str(audit_bind):
    fail("GAMS_AUDIT_DB_URL / GAMS_AUDIT_READ_DB_URL 主机必须等于 GAMS_AUDIT_DB_BIND_IP")
if main_bind == audit_bind:
    fail("主库与审计库必须在不同节点")
if (main_app.port or 3306) != main_port or (main_ddl.port or 3306) != main_port:
    fail("主库连接串端口必须等于 GAMS_MAIN_DB_PORT")
if (audit_writer.port or 3306) != audit_port or (audit_reader.port or 3306) != audit_port:
    fail("审计库连接串端口必须等于 GAMS_AUDIT_DB_PORT")
if os.environ.get("GAMS_AUDIT_READ_DB_URL") == os.environ.get("GAMS_AUDIT_DB_URL"):
    fail("审计只读连接串不能复用只写连接串")
if audit_writer.username == audit_reader.username:
    fail("审计写入账号与只读账号必须分离")

redis_raw = os.environ.get("GAMS_REDIS_URL", "")
if "CHANGE_ME" in redis_raw:
    fail("GAMS_REDIS_URL 仍包含 CHANGE_ME 占位符")
redis = urlparse(redis_raw)
if redis.scheme not in {"redis", "rediss"} or redis.hostname != "redis":
    fail("GAMS_REDIS_URL 必须指向应用节点 compose 服务名 redis")
expected_redis_pw = os.environ.get("GAMS_PROD_REDIS_PW", "")
if not expected_redis_pw or redis.password != expected_redis_pw:
    fail("GAMS_REDIS_URL 的口令与 GAMS_PROD_REDIS_PW 不一致（不输出密码）")

for var in (
    "GAMS_MAIN_APP_CLIENT_HOST",
    "GAMS_MAIN_DDL_CLIENT_HOST",
    "GAMS_AUDIT_WRITER_CLIENT_HOST",
    "GAMS_AUDIT_READER_CLIENT_HOST",
):
    host = os.environ.get(var, "").strip()
    if host in {"", "%", "*", "0.0.0.0"}:
        fail(f"{var} 禁止使用通配符或空值，必须限定应用节点内网 IP")
    if host != str(app_ip):
        fail(f"{var} 必须等于应用节点内网 IP {app_ip}（最小来源限制）")

service = urlparse(os.environ.get("GAMS_CAS_SERVICE", ""))
if service.scheme != "https" or not service.netloc or service.path != "/auth/cas/callback":
    fail("GAMS_CAS_SERVICE 必须是 https://<域名>/auth/cas/callback")
web_home = os.environ.get("GAMS_WEB_HOME_URL", "/")
if web_home.startswith("https://"):
    home = urlparse(web_home)
    if home.netloc != service.netloc:
        fail("GAMS_WEB_HOME_URL 与 GAMS_CAS_SERVICE 必须使用同一域名")
else:
    if not web_home.startswith("/") or web_home.startswith("//"):
        fail("GAMS_WEB_HOME_URL 只允许 https 绝对地址或站内相对路径")

PY
pass "三机连接串、账号来源限制与物理隔离约束通过"

cert_file="${GAMS_TLS_CERT_FILE}"
key_file="${GAMS_TLS_KEY_FILE}"
[[ -f $cert_file && -r $cert_file ]] || fail "证书文件不存在或不可读：$cert_file"
[[ -f $key_file && -r $key_file ]] || fail "私钥文件不存在或不可读：$key_file"
if command -v openssl >/dev/null 2>&1; then
  openssl x509 -in "$cert_file" -noout -checkend 0 >/dev/null 2>&1 \
    || fail "TLS 证书已过期或格式非法"
  cert_pub="$(openssl x509 -in "$cert_file" -pubkey -noout 2>/dev/null || true)"
  key_pub="$(openssl pkey -in "$key_file" -pubout 2>/dev/null || true)"
  [[ -n $cert_pub && $cert_pub == "$key_pub" ]] || fail "TLS 证书与私钥不匹配"
  pass "TLS 证书未过期且与私钥匹配"
else
  pass "TLS 证书与私钥文件可读（宿主机无 openssl，跳过有效期与配对检查）"
fi

compose_main_db() {
  docker compose --env-file "$ENV_FILE" \
    -f "$ROOT_DIR/deploy/docker-compose.node-main-db.yml" "$@"
}
compose_audit_db() {
  docker compose --env-file "$ENV_FILE" \
    -f "$ROOT_DIR/deploy/docker-compose.node-audit-db.yml" "$@"
}
compose_app() {
  docker compose --env-file "$ENV_FILE" \
    -f "$ROOT_DIR/deploy/docker-compose.node-app.yml" \
    -f "$ROOT_DIR/deploy/docker-compose.node-app.tls.yml" "$@"
}

compose_main_db config -q || fail "主库节点 compose 配置解析失败"
compose_audit_db config -q || fail "审计库节点 compose 配置解析失败"
compose_app config -q || fail "应用节点 compose（含 TLS 覆盖）配置解析失败"
pass "三机 compose 编排与环境变量插值可解析"

resolved_app="$(compose_app config)"
resolved_forwarded="$(printf '%s\n' "$resolved_app" | grep -E 'GAMS_FORWARDED_ALLOW_IPS' | head -n 1 || true)"
[[ $resolved_forwarded == *"10.77.0.10"* ]] || fail "受信反代地址未固定为 10.77.0.10：$resolved_forwarded"
pass "受信反代来源固定为 Nginx 容器地址 10.77.0.10"

printf '\n========== 三机部署配置预检通过：%s 项 ==========\n' "$PASS_COUNT"
printf '下一步：主库节点启动 node-main-db，审计库节点启动 node-audit-db，\n'
printf '        应用节点叠加 TLS 覆盖文件启动 node-app，再执行 HTTPS 入口验收。\n'
