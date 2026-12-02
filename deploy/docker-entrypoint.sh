#!/bin/sh
# 生产入口：无参数时启动 API；带参数时直接执行（供迁移等一次性任务复用同一镜像）。
# 必须显式声明受信反代地址，否则 uvicorn 不会采用 X-Forwarded-For，审计 client_ip 会记为 Nginx 地址。
set -eu

if [ "$#" -gt 0 ]; then
  exec "$@"
fi

: "${GAMS_FORWARDED_ALLOW_IPS:?生产环境必须设置 GAMS_FORWARDED_ALLOW_IPS（Nginx 容器固定 IP 或网段）}"

case "$GAMS_FORWARDED_ALLOW_IPS" in
  *\**)
    echo "GAMS_FORWARDED_ALLOW_IPS 禁止使用 *，必须指定明确的受信代理地址或网段" >&2
    exit 1
    ;;
esac

exec uvicorn app.main:app \
  --host 0.0.0.0 \
  --port 8000 \
  --proxy-headers \
  --forwarded-allow-ips "$GAMS_FORWARDED_ALLOW_IPS" \
  --no-server-header