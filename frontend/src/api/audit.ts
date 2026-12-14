import type { AuditLogPage } from '@/types'

import { http } from './http'

const BASE = '/api/v1/audit/logs'

export interface AuditLogQuery {
  start: string
  end: string
  user_id?: string
  action?: string
  outcome?: string
  target_id?: string
  grant_id?: number
  page: number
  size: number
}

export function listAuditLogs(query: AuditLogQuery): Promise<AuditLogPage> {
  return http.get<AuditLogPage>(BASE, {
    start: query.start,
    end: query.end,
    user_id: query.user_id,
    action: query.action,
    outcome: query.outcome,
    target_id: query.target_id,
    grant_id: query.grant_id,
    page: query.page,
    size: query.size,
  })
}
