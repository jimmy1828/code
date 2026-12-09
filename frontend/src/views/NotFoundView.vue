<template>
  <div class="status-page">
    <el-result icon="info" title="404" sub-title="页面不存在">
      <template #extra>
        <router-link to="/">
          <el-button type="primary">返回首页</el-button>
        </router-link>
      </template>
    </el-result>
  </div>
</template>

<style scoped>
.status-page {
  height: 100vh;
  display: flex;
  align-items: center;
  justify-content: center;
}
</style>
