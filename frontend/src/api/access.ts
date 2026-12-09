import type { AccessResult } from '@/types'

import { http } from './http'

export interface AccessQuery {
  start: string
  end: string
  page: number
  size: number
}

export function queryByPerson(personId: string, query: AccessQuery): Promise<AccessResult> {
  return http.get<AccessResult>(
    `/api/v1/access/records/by-person/${encodeURIComponent(personId)}`,
    { ...query },
  )
}

export function queryByGate(gateId: string, query: AccessQuery): Promise<AccessResult> {
  return http.get<AccessResult>(
    `/api/v1/access/records/by-gate/${encodeURIComponent(gateId)}`,
    { ...query },
  )
}
