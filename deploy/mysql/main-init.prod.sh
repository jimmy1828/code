#!/usr/bin/env bash
# 主库初始化（仅数据目录为空时由 MySQL 官方镜像执行）
# gams_app：应用账号，仅 DML；gams_ddl：迁移账号，额外具备 DDL 权限。
# 口令一律来自环境变量，禁止在仓库中写死；口令不得包含单引号。
(
set -euo pipefail

: "${MYSQL_ROOT_PASSWORD:?MYSQL_ROOT_PASSWORD 未设置}"
: "${GAMS_PROD_MAIN_APP_PW:?GAMS_PROD_MAIN_APP_PW 未设置}"
: "${GAMS_PROD_MAIN_DDL_PW:?GAMS_PROD_MAIN_DDL_PW 未设置}"
APP_CLIENT_HOST="${GAMS_MAIN_APP_CLIENT_HOST:-%}"
DDL_CLIENT_HOST="${GAMS_MAIN_DDL_CLIENT_HOST:-%}"
case "$APP_CLIENT_HOST" in
  *[!A-Za-z0-9.%:_-]*) echo "GAMS_MAIN_APP_CLIENT_HOST 含非法字符" >&2; exit 1 ;;
esac
case "$DDL_CLIENT_HOST" in
  *[!A-Za-z0-9.%:_-]*) echo "GAMS_MAIN_DDL_CLIENT_HOST 含非法字符" >&2; exit 1 ;;
esac

mysql --protocol=socket -uroot -p"${MYSQL_ROOT_PASSWORD}" <<SQL
CREATE USER IF NOT EXISTS 'gams_app'@'${APP_CLIENT_HOST}' IDENTIFIED BY '${GAMS_PROD_MAIN_APP_PW}';
GRANT SELECT, INSERT, UPDATE, DELETE ON gams.* TO 'gams_app'@'${APP_CLIENT_HOST}';

CREATE USER IF NOT EXISTS 'gams_ddl'@'${DDL_CLIENT_HOST}' IDENTIFIED BY '${GAMS_PROD_MAIN_DDL_PW}';
GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, DROP, INDEX, REFERENCES ON gams.* TO 'gams_ddl'@'${DDL_CLIENT_HOST}';

FLUSH PRIVILEGES;
SQL
)