#!/bin/sh
# 等待远端主库可连接后再执行迁移（跨机部署时 migrate 无法依赖本机 mysql-main 容器）
set -eu

: "${GAMS_DB_URL_MIGRATION:?GAMS_DB_URL_MIGRATION 未设置}"
timeout="${GAMS_DB_WAIT_TIMEOUT_SECONDS:-180}"

python3 - "$GAMS_DB_URL_MIGRATION" "$timeout" <<'PY'
import socket
import sys
import time
from urllib.parse import urlparse

url, timeout = sys.argv[1], float(sys.argv[2])
parsed = urlparse(url)
host = parsed.hostname
port = parsed.port or 3306
if not host:
    print("[migrate] GAMS_DB_URL_MIGRATION 缺少主机名", file=sys.stderr)
    sys.exit(1)

deadline = time.monotonic() + timeout
while True:
    try:
        with socket.create_connection((host, port), timeout=3):
            print(f"[migrate] 主库 {host}:{port} 已就绪")
            break
    except OSError as exc:
        if time.monotonic() >= deadline:
            print(f"[migrate] 等待主库 {host}:{port} 超时：{exc}", file=sys.stderr)
            sys.exit(1)
        time.sleep(2)
PY

exec "$@"
