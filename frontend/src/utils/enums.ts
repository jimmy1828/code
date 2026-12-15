export const DIRECTION_TEXT: Record<number, string> = { 1: '进', 2: '出' }

export const AUTH_TYPE_TEXT: Record<number, string> = { 1: '人脸', 2: '刷卡', 3: '二维码' }

export const RESULT_TEXT: Record<number, string> = { 0: '成功', 1: '拒绝' }

export const PERSON_TYPE_TEXT: Record<number, string> = { 1: '学生', 2: '教职工', 3: '访客' }

export const PERSON_STATUS_TEXT: Record<number, string> = { 1: '在籍在职', 2: '离校离职', 3: '停用' }

export const ROLE_TEXT: Record<string, string> = {
  sys_admin: '系统管理员',
  security_admin: '保卫处管理员',
  audit_admin: '审计管理员',
  dept_admin: '部门管理员',
  building_admin: '楼栋管理员',
  viewer: '只读用户',
}

export const VERDICT_TEXT: Record<string, string> = {
  device: '设备/门点故障',
  ingestion: '接入链路故障',
  data_quality: '数据质量问题',
  none: '未发现异常',
  unknown: '证据不足',
}

export const VERDICT_TAG_TYPE: Record<string, 'success' | 'warning' | 'danger' | 'info'> = {
  device: 'danger',
  ingestion: 'warning',
  data_quality: 'warning',
  none: 'success',
  unknown: 'info',
}

export const CONFIDENCE_TEXT: Record<string, string> = {
  high: '高',
  medium: '中',
  low: '低',
}

export const GRANT_TYPE_TEXT: Record<number, string> = {
  1: '跨部门查询',
  2: '批量导出',
  3: '短时连续多人查询',
}

export const GRANT_STATUS_TEXT: Record<number, string> = {
  1: '待审批',
  2: '已通过',
  3: '已驳回',
  4: '已过期',
  5: '已用完',
  6: '已撤销',
}

export const GRANT_STATUS_TAG_TYPE: Record<number, 'success' | 'warning' | 'danger' | 'info'> = {
  1: 'warning',
  2: 'success',
  3: 'danger',
  4: 'info',
  5: 'info',
  6: 'danger',
}

export const BATCH_STATUS_TAG_TYPE: Record<number, 'success' | 'warning' | 'danger' | 'info'> = {
  1: 'info',
  2: 'warning',
  3: 'success',
  4: 'warning',
  5: 'success',
  6: 'danger',
}

export const QUEUE_STATUS_TEXT: Record<number, string> = {
  1: '待处理',
  2: '处理中',
  3: '已完成',
  4: '失败',
}

export const GRANT_APPROVER_ROLES = ['sys_admin', 'security_admin']

export const OPS_READ_ROLES = ['sys_admin', 'security_admin', 'audit_admin']

export const OPS_RETRY_ROLES = ['sys_admin', 'security_admin']

// 审计日志仅对审计管理员与系统管理员开放（与后端 AUDIT_VIEW_ROLES 保持一致）
export const AUDIT_READ_ROLES = ['audit_admin', 'sys_admin']

export const AUDIT_ACTION_TEXT: Record<string, string> = {
  QUERY: '数据查询',
  EXPORT: '批量导出',
  IMPORT: '数据导入',
  INGEST_RETRY: '接入重试',
  GRANT_APPLY: '授权单申请',
  GRANT_APPROVE: '授权单审批',
  GRANT_REJECT: '授权单驳回',
  GRANT_REVOKE: '授权单撤销',
  GRANT_EXTEND: '授权单延期',
  AUDIT_QUERY: '审计日志查询',
  POLICY_QUERY: '访问策略查询',
  POLICY_MANAGE: '访问策略维护',
  LOGIN: '登录',
  LOGOUT: '注销',
}

export const AUDIT_OUTCOME_TEXT: Record<string, string> = {
  ATTEMPT: '尝试',
  SUCCESS: '成功',
}

// 访问策略：可授权能力目录，与后端 app/auth/policy.py 的 CAPABILITIES 保持一致
export const POLICY_RESOURCE_TEXT: Record<string, string> = {
  person: '人员数据',
  access: '通行流水',
  diagnose: '故障判定',
  grants: '授权单',
  ops: '接入运维',
  audit: '审计日志',
  policy: '策略管理',
}

export const POLICY_ACTION_TEXT: Record<string, string> = {
  read: '查询',
  export: '导出',
  import: '导入',
  apply: '申请',
  approve: '审批',
  extend: '延期',
  revoke: '撤销',
  retry: '重试',
  manage: '维护',
}

export const POLICY_CAPABILITIES: Array<{ resource: string; action: string }> = [
  { resource: 'person', action: 'read' },
  { resource: 'person', action: 'export' },
  { resource: 'person', action: 'import' },
  { resource: 'access', action: 'read' },
  { resource: 'diagnose', action: 'read' },
  { resource: 'grants', action: 'read' },
  { resource: 'grants', action: 'apply' },
  { resource: 'grants', action: 'approve' },
  { resource: 'grants', action: 'extend' },
  { resource: 'grants', action: 'revoke' },
  { resource: 'ops', action: 'read' },
  { resource: 'ops', action: 'retry' },
  { resource: 'audit', action: 'read' },
  { resource: 'policy', action: 'read' },
  { resource: 'policy', action: 'manage' },
]

// 策略维护仅对系统管理员开放（后端另有 sys_admin 兜底能力，避免锁死）
export const POLICY_MANAGE_ROLES = ['sys_admin']

export function labelOf(map: Record<number, string>, value: number): string {
  return map[value] ?? String(value)
}

export function statusTagType(
  map: Record<number, 'success' | 'warning' | 'danger' | 'info'>,
  value: number,
): 'success' | 'warning' | 'danger' | 'info' {
  return map[value] ?? 'info'
}
