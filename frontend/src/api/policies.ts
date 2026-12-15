import type { PolicyItem, PolicyList } from '@/types'

import { http } from './http'

const BASE = '/api/v1/auth/policies'

export interface PolicyPayload {
  role: string
  resource: string
  action: string
}

export function listPolicies(): Promise<PolicyList> {
  return http.get<PolicyList>(BASE)
}

export function createPolicy(payload: PolicyPayload): Promise<PolicyItem> {
  return http.post<PolicyItem>(BASE, payload)
}

// 删除用 POST（CORS 白名单只放行 GET/POST）
export function removePolicy(payload: PolicyPayload): Promise<PolicyItem> {
  return http.post<PolicyItem>(`${BASE}/remove`, payload)
}
