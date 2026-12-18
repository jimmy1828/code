import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const { fetchMeMock } = vi.hoisted(() => ({ fetchMeMock: vi.fn() }))

vi.mock('@/api/auth', () => ({
  fetchMe: fetchMeMock,
  loginUrl: () => '/auth/login',
}))

// 守卫单测只关心跳转结果，把页面组件换成空壳，避免解析 element-plus/echarts 拖慢或干扰用例
vi.mock('@/layouts/MainLayout.vue', () => ({ default: { template: '<div />' } }))
vi.mock('@/views/LoginView.vue', () => ({ default: { template: '<div />' } }))
vi.mock('@/views/ForbiddenView.vue', () => ({ default: { template: '<div />' } }))
vi.mock('@/views/NotFoundView.vue', () => ({ default: { template: '<div />' } }))
vi.mock('@/views/AccessRecordsView.vue', () => ({ default: { template: '<div />' } }))
vi.mock('@/views/PersonsView.vue', () => ({ default: { template: '<div />' } }))
vi.mock('@/views/PersonDataView.vue', () => ({ default: { template: '<div />' } }))
vi.mock('@/views/DiagnoseView.vue', () => ({ default: { template: '<div />' } }))
vi.mock('@/views/GrantsView.vue', () => ({ default: { template: '<div />' } }))
vi.mock('@/views/OpsView.vue', () => ({ default: { template: '<div />' } }))
vi.mock('@/views/AuditLogsView.vue', () => ({ default: { template: '<div />' } }))
vi.mock('@/views/PoliciesView.vue', () => ({ default: { template: '<div />' } }))

import router, { menuRoutes } from '@/router'
import type { AuthUser } from '@/types'

function userWith(capabilities: string[], role = 'viewer'): AuthUser {
  return { user_id: 'U-e2e', role, dept_ids: ['D0101'], building_ids: ['B01'], capabilities }
}

const VIEWER_CAPS = ['access:read', 'person:read', 'diagnose:read', 'grants:read', 'grants:apply']
const ADMIN_CAPS = [
  'person:read',
  'person:consent',
  'person:export',
  'person:import',
  'access:read',
  'diagnose:read',
  'grants:read',
  'grants:apply',
  'grants:approve',
  'grants:extend',
  'grants:revoke',
  'ops:read',
  'ops:retry',
  'audit:read',
  'policy:read',
  'policy:manage',
]

describe('菜单能力码', () => {
  it('人员数据治理入口按 person:export 收窄（只读角色不展示）', () => {
    const caps = Object.fromEntries(menuRoutes.map((item) => [item.path, item.capability]))
    expect(caps['/persons']).toBe('person:read')
    expect(caps['/person-data']).toBe('person:export')
    expect(caps['/audit']).toBe('audit:read')
    expect(caps['/policies']).toBe('policy:manage')
  })

  it('viewer 可见菜单为 4 项，不含人员数据治理', () => {
    const visible = menuRoutes.filter((item) => VIEWER_CAPS.includes(item.capability)).map((item) => item.path)
    expect(visible).toEqual(['/access', '/persons', '/diagnose', '/grants'])
  })
})

describe('路由守卫', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    fetchMeMock.mockReset()
  })

  it('未登录访问受保护页跳登录页并带 redirect', async () => {
    fetchMeMock.mockRejectedValue(new Error('401'))

    await router.push('/persons')

    expect(router.currentRoute.value.name).toBe('login')
    expect(router.currentRoute.value.query.redirect).toBe('/persons')
  })

  it('未登录访问根路径直接落登录页，不带 redirect', async () => {
    fetchMeMock.mockRejectedValue(new Error('401'))

    await router.push('/')

    expect(router.currentRoute.value.name).toBe('login')
    expect(router.currentRoute.value.query.redirect).toBeUndefined()
  })

  it('viewer 根路径按能力落到通行流水，且可进人员查询', async () => {
    fetchMeMock.mockResolvedValue(userWith(VIEWER_CAPS))

    await router.push('/')
    expect(router.currentRoute.value.path).toBe('/access')

    await router.push('/persons')
    expect(router.currentRoute.value.path).toBe('/persons')
  })

  it('viewer 直连人员数据治理与审计页都落 403', async () => {
    fetchMeMock.mockResolvedValue(userWith(VIEWER_CAPS))

    await router.push('/person-data')
    expect(router.currentRoute.value.name).toBe('forbidden')
    expect(router.currentRoute.value.path).toBe('/403')

    await router.push('/audit')
    expect(router.currentRoute.value.name).toBe('forbidden')
  })

  it('sys_admin 可进人员数据治理与审计页', async () => {
    fetchMeMock.mockResolvedValue(userWith(ADMIN_CAPS, 'sys_admin'))

    await router.push('/person-data')
    expect(router.currentRoute.value.path).toBe('/person-data')

    await router.push('/audit')
    expect(router.currentRoute.value.path).toBe('/audit')
  })

  it('已登录访问登录页回落到首个可访问菜单', async () => {
    fetchMeMock.mockResolvedValue(userWith(ADMIN_CAPS, 'sys_admin'))

    await router.push('/login')

    expect(router.currentRoute.value.path).toBe('/access')
  })

  it('无任何能力的账号根路径落 403', async () => {
    fetchMeMock.mockResolvedValue(userWith([], 'viewer'))

    await router.push('/')

    expect(router.currentRoute.value.name).toBe('forbidden')
  })
})
