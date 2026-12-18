import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const { fetchMeMock } = vi.hoisted(() => ({ fetchMeMock: vi.fn() }))

vi.mock('@/api/auth', () => ({
  fetchMe: fetchMeMock,
  loginUrl: () => '/auth/login',
}))

import { useAuthStore } from '@/stores/auth'
import type { AuthUser } from '@/types'

const adminUser: AuthUser = {
  user_id: 'U-admin',
  role: 'sys_admin',
  dept_ids: ['D0101', 'D0102'],
  building_ids: ['B01', 'B02'],
  capabilities: ['person:read', 'person:export', 'audit:read'],
}

describe('auth store', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    fetchMeMock.mockReset()
  })

  it('初始未加载且任何能力都不可用', () => {
    const auth = useAuthStore()
    expect(auth.user).toBeNull()
    expect(auth.resolved).toBe(false)
    expect(auth.can('person:read')).toBe(false)
  })

  it('ensureLoaded 成功时写入用户并只拉取一次 /auth/me', async () => {
    fetchMeMock.mockResolvedValue(adminUser)
    const auth = useAuthStore()

    await auth.ensureLoaded()
    await auth.ensureLoaded()

    expect(fetchMeMock).toHaveBeenCalledTimes(1)
    expect(auth.resolved).toBe(true)
    expect(auth.user).toEqual(adminUser)
    expect(auth.can('person:read')).toBe(true)
    expect(auth.can('person:consent')).toBe(false)
  })

  it('ensureLoaded 失败时视为未登录且不再重复请求', async () => {
    fetchMeMock.mockRejectedValue(new Error('401'))
    const auth = useAuthStore()

    await auth.ensureLoaded()
    await auth.ensureLoaded()

    expect(fetchMeMock).toHaveBeenCalledTimes(1)
    expect(auth.resolved).toBe(true)
    expect(auth.user).toBeNull()
    expect(auth.can('person:read')).toBe(false)
  })

  it('clear 清空用户并标记已解析，不触发重复请求', async () => {
    fetchMeMock.mockResolvedValue(adminUser)
    const auth = useAuthStore()
    await auth.ensureLoaded()

    auth.clear()
    expect(auth.user).toBeNull()
    expect(auth.resolved).toBe(true)
    expect(auth.can('audit:read')).toBe(false)

    await auth.ensureLoaded()
    expect(fetchMeMock).toHaveBeenCalledTimes(1)
    expect(auth.user).toBeNull()
  })
})
