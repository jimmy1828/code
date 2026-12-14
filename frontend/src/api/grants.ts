import type { GrantItem, GrantPage } from '@/types'

import { http } from './http'

const BASE = '/api/v1/admin/grants'

export interface GrantQuery {
  status?: number
  page: number
  size: number
}

export interface GrantApplyPayload {
  grant_type: number
  scope_dept: string[]
  valid_from: string
  valid_to: string
  max_rows?: number | null
  purpose?: string | null
}

export function listMyGrants(query: GrantQuery): Promise<GrantPage> {
  return http.get<GrantPage>(`${BASE}/mine`, {
    status: query.status,
    page: query.page,
    size: query.size,
  })
}

export function listPendingGrants(page: number, size: number): Promise<GrantPage> {
  return http.get<GrantPage>(`${BASE}/pending`, { page, size })
}

export function createGrant(payload: GrantApplyPayload): Promise<GrantItem> {
  return http.post<GrantItem>(BASE, payload)
}

export function approveGrant(grantId: number, note?: string): Promise<GrantItem> {
  return http.post<GrantItem>(`${BASE}/${grantId}/approve`, { note: note ?? null })
}

export function rejectGrant(grantId: number, note: string): Promise<GrantItem> {
  return http.post<GrantItem>(`${BASE}/${grantId}/reject`, { note })
}

export function getGrant(grantId: number): Promise<GrantItem> {
  return http.get<GrantItem>(`${BASE}/${grantId}`)
}

export function revokeGrant(grantId: number, reason: string): Promise<GrantItem> {
  return http.post<GrantItem>(`${BASE}/${grantId}/revoke`, { reason })
}

export function extendGrant(grantId: number, validTo: string): Promise<GrantItem> {
  return http.post<GrantItem>(`${BASE}/${grantId}/extend`, { valid_to: validTo })
}
