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
}

export const GRANT_STATUS_TAG_TYPE: Record<number, 'success' | 'warning' | 'danger' | 'info'> = {
  1: 'warning',
  2: 'success',
  3: 'danger',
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

export function labelOf(map: Record<number, string>, value: number): string {
  return map[value] ?? String(value)
}

export function statusTagType(
  map: Record<number, 'success' | 'warning' | 'danger' | 'info'>,
  value: number,
): 'success' | 'warning' | 'danger' | 'info' {
  return map[value] ?? 'info'
}
