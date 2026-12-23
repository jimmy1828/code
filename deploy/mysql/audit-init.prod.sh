#!/usr/bin/env bash
# 审计库初始化（仅数据目录为空时由 MySQL 官方镜像执行）
# 规则：应用侧只使用 audit_writer（仅 INSERT）；审计查询使用 audit_reader（仅 SELECT）；
#       触发器阻断 UPDATE / DELETE，保证审计只追加、不可篡改。
# 口令一律来自环境变量，禁止在仓库中写死；口令不得包含单引号。
# 已有的审计库升级请使用 deploy/mysql/audit-migrate-*.sql，不得重跑本脚本。
(
set -euo pipefail

: "${MYSQL_ROOT_PASSWORD:?MYSQL_ROOT_PASSWORD 未设置}"
: "${GAMS_PROD_AUDIT_WRITER_PW:?GAMS_PROD_AUDIT_WRITER_PW 未设置}"
: "${GAMS_PROD_AUDIT_READER_PW:?GAMS_PROD_AUDIT_READER_PW 未设置}"
WRITER_CLIENT_HOST="${GAMS_AUDIT_WRITER_CLIENT_HOST:-%}"
READER_CLIENT_HOST="${GAMS_AUDIT_READER_CLIENT_HOST:-%}"
case "$WRITER_CLIENT_HOST" in
  *[!A-Za-z0-9.%:_-]*) echo "GAMS_AUDIT_WRITER_CLIENT_HOST 含非法字符" >&2; exit 1 ;;
esac
case "$READER_CLIENT_HOST" in
  *[!A-Za-z0-9.%:_-]*) echo "GAMS_AUDIT_READER_CLIENT_HOST 含非法字符" >&2; exit 1 ;;
esac

mysql --protocol=socket -uroot -p"${MYSQL_ROOT_PASSWORD}" <<SQL
CREATE DATABASE IF NOT EXISTS gams_audit
  DEFAULT CHARACTER SET utf8mb4
  COLLATE utf8mb4_0900_ai_ci;

USE gams_audit;

CREATE TABLE IF NOT EXISTS audit_log (
  id          BIGINT       NOT NULL AUTO_INCREMENT,
  user_id     VARCHAR(32)  NOT NULL,
  user_role   VARCHAR(32)  NOT NULL,
  action      VARCHAR(32)  NOT NULL COMMENT 'QUERY / VERIFY / EXPORT / TRACE / GRANT_*',
  outcome     VARCHAR(16)  NOT NULL DEFAULT 'SUCCESS' COMMENT 'ATTEMPT / SUCCESS',
  target_id   VARCHAR(32)  NULL,
  query_cond  VARCHAR(512) NULL COMMENT '查询条件摘要，禁止写入证件号/特征值',
  result_cnt  INT          NULL,
  purpose     VARCHAR(16)  NULL,
  grant_id    BIGINT       NULL,
  client_ip   VARCHAR(64)  NOT NULL,
  occurred_at DATETIME(3)  NOT NULL,
  PRIMARY KEY (id),
  KEY idx_user_time (user_id, occurred_at),
  KEY idx_target_time (target_id, occurred_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE USER IF NOT EXISTS 'audit_writer'@'${WRITER_CLIENT_HOST}' IDENTIFIED BY '${GAMS_PROD_AUDIT_WRITER_PW}';
GRANT INSERT ON gams_audit.audit_log TO 'audit_writer'@'${WRITER_CLIENT_HOST}';

CREATE USER IF NOT EXISTS 'audit_reader'@'${READER_CLIENT_HOST}' IDENTIFIED BY '${GAMS_PROD_AUDIT_READER_PW}';
GRANT SELECT ON gams_audit.audit_log TO 'audit_reader'@'${READER_CLIENT_HOST}';

FLUSH PRIVILEGES;

DELIMITER \$\$

CREATE TRIGGER trg_audit_log_no_update
BEFORE UPDATE ON audit_log
FOR EACH ROW
BEGIN
  SIGNAL SQLSTATE '45000'
    SET MESSAGE_TEXT = 'audit_log is append-only: UPDATE is forbidden';
END\$\$

CREATE TRIGGER trg_audit_log_no_delete
BEFORE DELETE ON audit_log
FOR EACH ROW
BEGIN
  SIGNAL SQLSTATE '45000'
    SET MESSAGE_TEXT = 'audit_log is append-only: DELETE is forbidden';
END\$\$

DELIMITER ;
SQL
)