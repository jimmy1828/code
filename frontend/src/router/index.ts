import { createRouter, createWebHistory, type RouteRecordRaw } from 'vue-router'

import { useAuthStore } from '@/stores/auth'
import { AUDIT_READ_ROLES, OPS_READ_ROLES, POLICY_MANAGE_ROLES } from '@/utils/enums'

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
      { path: '', redirect: '/access' },
      {
        path: 'access',
        name: 'access',
        component: () => import('@/views/AccessRecordsView.vue'),
        meta: { title: '通行流水查询' },
      },
      {
        path: 'persons',
        name: 'persons',
        component: () => import('@/views/PersonsView.vue'),
        meta: { title: '人员查询' },
      },
      {
        path: 'diagnose',
        name: 'diagnose',
        component: () => import('@/views/DiagnoseView.vue'),
        meta: { title: '故障归属判定' },
      },
      {
        path: 'grants',
        name: 'grants',
        component: () => import('@/views/GrantsView.vue'),
        meta: { title: '授权单管理' },
      },
      {
        path: 'ops',
        name: 'ops',
        component: () => import('@/views/OpsView.vue'),
        meta: { title: '接入批次运维', roles: OPS_READ_ROLES },
      },
      {
        path: 'audit',
        name: 'audit',
        component: () => import('@/views/AuditLogsView.vue'),
        meta: { title: '审计日志', roles: AUDIT_READ_ROLES },
      },
      {
        path: 'policies',
        name: 'policies',
        component: () => import('@/views/PoliciesView.vue'),
        meta: { title: '访问策略', roles: POLICY_MANAGE_ROLES },
      },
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
  const roles = to.meta.roles as string[] | undefined
  if (roles && auth.user && !roles.includes(auth.user.role)) {
    return { name: 'forbidden' }
  }
  if (to.name === 'login' && auth.user) {
    return { name: 'access' }
  }
  return true
})

export default router
