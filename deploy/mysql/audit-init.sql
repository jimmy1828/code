-- 审计库初始化（独立实例 3307，docker-entrypoint-initdb.d 首次启动执行）
-- 规则：应用侧只使用 audit_writer（仅 INSERT）；审计查询使用 audit_reader（仅 SELECT）；
--       触发器阻断 UPDATE / DELETE，保证审计只追加、不可篡改。
-- 注意：以下口令仅用于本地开发，生产口令由部署时注入，不得提交仓库。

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

CREATE USER IF NOT EXISTS 'audit_writer'@'%' IDENTIFIED BY 'dev_writer_pw';
GRANT INSERT ON gams_audit.audit_log TO 'audit_writer'@'%';

CREATE USER IF NOT EXISTS 'audit_reader'@'%' IDENTIFIED BY 'dev_reader_pw';
GRANT SELECT ON gams_audit.audit_log TO 'audit_reader'@'%';

FLUSH PRIVILEGES;

DELIMITER $$

CREATE TRIGGER trg_audit_log_no_update
BEFORE UPDATE ON audit_log
FOR EACH ROW
BEGIN
  SIGNAL SQLSTATE '45000'
    SET MESSAGE_TEXT = 'audit_log is append-only: UPDATE is forbidden';
END$$

CREATE TRIGGER trg_audit_log_no_delete
BEFORE DELETE ON audit_log
FOR EACH ROW
BEGIN
  SIGNAL SQLSTATE '45000'
    SET MESSAGE_TEXT = 'audit_log is append-only: DELETE is forbidden';
END$$

DELIMITER ;
