import { createRouter, createWebHistory, type RouteRecordRaw } from 'vue-router'

import { useAuthStore } from '@/stores/auth'

declare module 'vue-router' {
  interface RouteMeta {
    title?: string
    requiresAuth?: boolean
    /** 界面门禁能力码（后端 /auth/me 下发），服务端仍按自身判定为准 */
    capability?: string
  }
}

export interface MenuRoute {
  path: string
  title: string
  capability: string
  /** 路由组件；菜单项必须直接可挂载，不接受重定向记录 */
  component: NonNullable<RouteRecordRaw['component']>
}

// 菜单、路由、面包屑的唯一来源：菜单由本数组按能力过滤生成
export const menuRoutes: MenuRoute[] = [
  {
    path: '/access',
    title: '通行流水查询',
    capability: 'access:read',
    component: () => import('@/views/AccessRecordsView.vue'),
  },
  {
    path: '/persons',
    title: '人员查询',
    capability: 'person:read',
    component: () => import('@/views/PersonsView.vue'),
  },
  {
    path: '/person-data',
    title: '人员数据治理',
    // 该页主体是导出/导入/清洗，只读角色不展示入口；页内区块仍按各自能力码二次收窄
    capability: 'person:export',
    component: () => import('@/views/PersonDataView.vue'),
  },
  {
    path: '/diagnose',
    title: '故障归属判定',
    capability: 'diagnose:read',
    component: () => import('@/views/DiagnoseView.vue'),
  },
  {
    path: '/grants',
    title: '授权单管理',
    capability: 'grants:read',
    component: () => import('@/views/GrantsView.vue'),
  },
  {
    path: '/ops',
    title: '接入批次运维',
    capability: 'ops:read',
    component: () => import('@/views/OpsView.vue'),
  },
  {
    path: '/audit',
    title: '审计日志',
    capability: 'audit:read',
    component: () => import('@/views/AuditLogsView.vue'),
  },
  {
    path: '/policies',
    title: '访问策略',
    capability: 'policy:manage',
    component: () => import('@/views/PoliciesView.vue'),
  },
]

const routes: RouteRecordRaw[] = [
  {
    path: '/login',
    name: 'login',
    component: () => import('@/views/LoginView.vue'),
  },
  {
    path: '/',
    component: () => import('@/layouts/MainLayout.vue'),
    meta: { requiresAuth: true },
    children: [
      // '/' 不设静态重定向：由守卫按能力挑选第一个可访问菜单，避免落进 403
      ...menuRoutes.map(
        (item): RouteRecordRaw => ({
          path: item.path,
          name: item.path.slice(1),
          component: item.component,
          meta: { title: item.title, capability: item.capability },
        }),
      ),
    ],
  },
  {
    path: '/403',
    name: 'forbidden',
    component: () => import('@/views/ForbiddenView.vue'),
  },
  {
    path: '/:pathMatch(.*)*',
    name: 'not-found',
    component: () => import('@/views/NotFoundView.vue'),
  },
]

const router = createRouter({
  history: createWebHistory(),
  routes,
})

router.beforeEach(async (to) => {
  const auth = useAuthStore()
  await auth.ensureLoaded()

  if (to.meta.requiresAuth && !auth.user) {
    return {
      name: 'login',
      query: to.fullPath && to.fullPath !== '/' ? { redirect: to.fullPath } : undefined,
    }
  }
  // 首页按能力动态落位，避免角色没有 access:read 时落进 403
  if (to.path === '/') {
    const first = menuRoutes.find((item) => auth.can(item.capability))
    return first ? { path: first.path } : { name: 'forbidden' }
  }
  if (to.meta.capability && auth.user && !auth.can(to.meta.capability)) {
    return { name: 'forbidden' }
  }
  if (to.name === 'login' && auth.user) {
    return { path: '/' }
  }
  return true
})

export default router
