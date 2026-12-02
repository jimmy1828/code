-- 审计库升级脚本（已有 gams_audit 库执行一次；新库由 audit-init.sql 直接建好）
-- 变更：新增 outcome，区分「已发起（ATTEMPT）」与「变更已提交/数据已返回（SUCCESS）」。
-- 说明：audit_log 为只追加表，历史记录统一补为 SUCCESS；该 ALTER 仅需执行一次。

ALTER TABLE gams_audit.audit_log
  ADD COLUMN outcome VARCHAR(16) NOT NULL DEFAULT 'SUCCESS'
  COMMENT 'ATTEMPT / SUCCESS' AFTER action;