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

export function labelOf(map: Record<number, string>, value: number): string {
  return map[value] ?? String(value)
}
