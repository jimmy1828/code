<template>
  <div class="status-page">
    <el-result icon="warning" title="403" sub-title="无权访问该页面或数据范围不足">
      <template #extra>
        <router-link to="/access">
          <el-button type="primary">返回通行流水查询</el-button>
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
