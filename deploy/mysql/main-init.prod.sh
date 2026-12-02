#!/usr/bin/env bash
# 主库初始化（仅数据目录为空时由 MySQL 官方镜像执行）
# gams_app：应用账号，仅 DML；gams_ddl：迁移账号，额外具备 DDL 权限。
# 口令一律来自环境变量，禁止在仓库中写死；口令不得包含单引号。
(
set -euo pipefail

: "${MYSQL_ROOT_PASSWORD:?MYSQL_ROOT_PASSWORD 未设置}"
: "${GAMS_PROD_MAIN_APP_PW:?GAMS_PROD_MAIN_APP_PW 未设置}"
: "${GAMS_PROD_MAIN_DDL_PW:?GAMS_PROD_MAIN_DDL_PW 未设置}"

mysql --protocol=socket -uroot -p"${MYSQL_ROOT_PASSWORD}" <<SQL
CREATE USER IF NOT EXISTS 'gams_app'@'%' IDENTIFIED BY '${GAMS_PROD_MAIN_APP_PW}';
GRANT SELECT, INSERT, UPDATE, DELETE ON gams.* TO 'gams_app'@'%';

CREATE USER IF NOT EXISTS 'gams_ddl'@'%' IDENTIFIED BY '${GAMS_PROD_MAIN_DDL_PW}';
GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, DROP, INDEX, REFERENCES ON gams.* TO 'gams_ddl'@'%';

FLUSH PRIVILEGES;
SQL
)