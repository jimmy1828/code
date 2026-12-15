<script setup lang="ts">
import { computed } from 'vue'
import { useRoute } from 'vue-router'

import { useAuthStore } from '@/stores/auth'
import { AUDIT_READ_ROLES, OPS_READ_ROLES, POLICY_MANAGE_ROLES, ROLE_TEXT } from '@/utils/enums'

const auth = useAuthStore()
const route = useRoute()

const activeMenu = computed(() => route.path)
const roleText = computed(() => (auth.user ? (ROLE_TEXT[auth.user.role] ?? auth.user.role) : ''))
const menus = computed(() => {
  const items = [
    { path: '/access', label: '通行流水查询' },
    { path: '/persons', label: '人员查询' },
    { path: '/diagnose', label: '故障归属判定' },
    { path: '/grants', label: '授权单管理' },
  ]
  if (auth.user && OPS_READ_ROLES.includes(auth.user.role)) {
    items.push({ path: '/ops', label: '接入批次运维' })
  }
  if (auth.user && AUDIT_READ_ROLES.includes(auth.user.role)) {
    items.push({ path: '/audit', label: '审计日志' })
  }
  if (auth.user && POLICY_MANAGE_ROLES.includes(auth.user.role)) {
    items.push({ path: '/policies', label: '访问策略' })
  }
  return items
})

function logout(): void {
  // 后端注销是 POST 且 302 到 CAS logout，用表单提交让浏览器自然跟随跳转
  const form = document.createElement('form')
  form.method = 'POST'
  form.action = '/auth/logout'
  document.body.appendChild(form)
  form.submit()
}
</script>

<template>
  <el-container class="layout">
    <el-aside width="220px" class="aside">
      <div class="brand">门禁信息管理系统</div>
      <el-menu :default-active="activeMenu" router class="menu">
        <el-menu-item v-for="item in menus" :key="item.path" :index="item.path">
          {{ item.label }}
        </el-menu-item>
      </el-menu>
    </el-aside>
    <el-container>
      <el-header class="header">
        <span class="title">高校门禁信息综合管理系统</span>
        <div class="user">
          <el-tag v-if="roleText" size="small" effect="plain">{{ roleText }}</el-tag>
          <span class="user-id">{{ auth.user?.user_id }}</span>
          <el-button link type="primary" @click="logout">注销</el-button>
        </div>
      </el-header>
      <el-main class="main">
        <router-view />
      </el-main>
    </el-container>
  </el-container>
</template>

<style scoped>
.layout {
  height: 100vh;
}

.aside {
  background-color: #1f2d3d;
  display: flex;
  flex-direction: column;
}

.brand {
  height: 60px;
  display: flex;
  align-items: center;
  justify-content: center;
  color: #fff;
  font-size: 16px;
  font-weight: 600;
  letter-spacing: 1px;
}

.menu {
  border-right: none;
  background-color: transparent;
}

.menu :deep(.el-menu-item) {
  color: #c0c4cc;
}

.menu :deep(.el-menu-item.is-active) {
  color: #fff;
  background-color: #409eff;
}

.header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  background-color: #fff;
  border-bottom: 1px solid #e4e7ed;
}

.title {
  font-size: 16px;
  font-weight: 600;
}

.user {
  display: flex;
  align-items: center;
  gap: 12px;
}

.user-id {
  color: #606266;
}

.main {
  background-color: #f5f7fa;
  overflow: auto;
}
</style>
