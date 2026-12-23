import type { AccessResult } from '@/types'

import { http } from './http'

export interface AccessQuery {
  start: string
  end: string
  page: number
  size: number
}

export function queryByPersonKeyword(
  keyword: string,
  query: AccessQuery,
): Promise<AccessResult> {
  return http.post<AccessResult>('/api/v1/access/records/person-search', {
    keyword,
    ...query,
  })
}

export function queryByGate(gateId: string, query: AccessQuery): Promise<AccessResult> {
  return http.get<AccessResult>(
    `/api/v1/access/records/by-gate/${encodeURIComponent(gateId)}`,
    { ...query },
  )
}
