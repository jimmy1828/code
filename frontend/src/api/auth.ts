import type { AuthUser } from '@/types'

import { http } from './http'

export function fetchMe(): Promise<AuthUser> {
  return http.get<AuthUser>('/auth/me')
}

export function loginUrl(): string {
  return '/auth/login'
}
