<script setup lang="ts">
import { useRoute } from 'vue-router'

import { loginUrl } from '@/api/auth'

const route = useRoute()

function login(): void {
  // 由后端跳转 CAS，回调建立会话 Cookie 后再回到本系统
  window.location.assign(loginUrl())
}
</script>

<template>
  <div class="login-page">
    <el-card class="login-card" shadow="always">
      <h1>高校门禁信息综合管理系统</h1>
      <p class="muted">请通过学校统一身份认证登录后使用。</p>
      <el-button type="primary" size="large" @click="login">统一身份认证登录</el-button>
      <p v-if="route.query.redirect" class="muted">登录成功后请返回原页面。</p>
    </el-card>
  </div>
</template>

<style scoped>
.login-page {
  height: 100vh;
  display: flex;
  align-items: center;
  justify-content: center;
  background: linear-gradient(135deg, #1f2d3d 0%, #3a5169 100%);
}

.login-card {
  width: 420px;
  text-align: center;
  padding: 16px 8px;
}

.login-card h1 {
  font-size: 20px;
  margin: 8px 0 12px;
}

.login-card .el-button {
  width: 100%;
  margin-top: 8px;
}
</style>
