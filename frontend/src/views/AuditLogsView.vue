<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'

import { listAuditLogs } from '@/api/audit'
import { errorMessage } from '@/api/http'
import type { AuditLogPage } from '@/types'
import { AUDIT_ACTION_TEXT, AUDIT_OUTCOME_TEXT, ROLE_TEXT } from '@/utils/enums'

function toLocalIso(date: Date): string {
  const pad = (value: number): string => String(value).padStart(2, '0')
  return (
    `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}` +
    `T${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`
  )
}

const now = new Date()
const defaultRange: [string, string] = [
  toLocalIso(new Date(now.getTime() - 24 * 60 * 60 * 1000)),
  toLocalIso(now),
]

const form = reactive<{
  range: [string, string] | null
  user_id: string
  action: string
  outcome: string
  target_id: string
  grant_id: number | undefined
}>({
  range: [defaultRange[0], defaultRange[1]],
  user_id: '',
  action: '',
  outcome: '',
  target_id: '',
  grant_id: undefined,
})

const page = ref(1)
const size = ref(20)
const loading = ref(false)
const result = ref<AuditLogPage | null>(null)

async function load(resetPage = true): Promise<void> {
  if (!form.range || form.range.length !== 2) {
    ElMessage.warning('请选择查询时间范围')
    return
  }
  if (resetPage) {
    page.value = 1
  }
  loading.value = true
  try {
    const userId = form.user_id.trim()
    const targetId = form.target_id.trim()
    result.value = await listAuditLogs({
      start: form.range[0],
      end: form.range[1],
      user_id: userId ? userId : undefined,
      action: form.action ? form.action : undefined,
      outcome: form.outcome ? form.outcome : undefined,
      target_id: targetId ? targetId : undefined,
      grant_id: form.grant_id,
      page: page.value,
      size: size.value,
    })
  } catch (error) {
    ElMessage.error(errorMessage(error))
  } finally {
    loading.value = false
  }
}

function onPageChange(value: number): void {
  page.value = value
  void load(false)
}

function outcomeTagType(outcome: string): 'success' | 'warning' {
  return outcome === 'SUCCESS' ? 'success' : 'warning'
}

onMounted(() => {
  void load()
})
</script>

<template>
  <div class="page">
    <el-card shadow="never" class="page-card">
      <el-form class="query-form" label-width="auto" @submit.prevent>
        <el-form-item label="时间范围">
          <el-date-picker
            v-model="form.range"
            type="datetimerange"
            value-format="YYYY-MM-DDTHH:mm:ss"
            start-placeholder="开始时间"
            end-placeholder="结束时间"
            :clearable="false"
            style="width: 380px"
          />
        </el-form-item>
        <el-form-item label="操作人">
          <el-input
            v-model="form.user_id"
            placeholder="user_id"
            maxlength="64"
            clearable
            style="width: 160px"
            @keyup.enter="load()"
          />
        </el-form-item>
        <el-form-item label="操作类型">
          <el-select v-model="form.action" placeholder="全部" clearable style="width: 160px">
            <el-option
              v-for="(text, key) in AUDIT_ACTION_TEXT"
              :key="key"
              :value="key"
              :label="text"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="结果">
          <el-select v-model="form.outcome" placeholder="全部" clearable style="width: 120px">
            <el-option
              v-for="(text, key) in AUDIT_OUTCOME_TEXT"
              :key="key"
              :value="key"
              :label="text"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="对象标识">
          <el-input
            v-model="form.target_id"
            placeholder="target_id"
            maxlength="64"
            clearable
            style="width: 160px"
            @keyup.enter="load()"
          />
        </el-form-item>
        <el-form-item label="授权单号">
          <el-input-number v-model="form.grant_id" :min="1" :controls="false" style="width: 120px" />
        </el-form-item>
        <el-form-item>
          <el-button type="primary" :loading="loading" @click="load()">查询</el-button>
        </el-form-item>
      </el-form>
    </el-card>

    <el-card shadow="never" class="page-card">
      <div class="summary">
        <span>共 {{ result?.total ?? 0 }} 条审计记录</span>
        <span class="muted">仅展示审计元数据，不含业务数据内容；查询动作本身也会被审计</span>
      </div>

      <el-table v-loading="loading" :data="result?.items ?? []" border stripe>
        <el-table-column prop="occurred_at" label="发生时间" min-width="170" />
        <el-table-column prop="user_id" label="操作人" min-width="110" />
        <el-table-column label="角色" min-width="110">
          <template #default="{ row }">{{ ROLE_TEXT[row.user_role] ?? row.user_role }}</template>
        </el-table-column>
        <el-table-column label="操作类型" min-width="130">
          <template #default="{ row }">{{ AUDIT_ACTION_TEXT[row.action] ?? row.action }}</template>
        </el-table-column>
        <el-table-column label="结果" width="90">
          <template #default="{ row }">
            <el-tag :type="outcomeTagType(row.outcome)" size="small">
              {{ AUDIT_OUTCOME_TEXT[row.outcome] ?? row.outcome }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="对象" min-width="110">
          <template #default="{ row }">{{ row.target_id ?? '—' }}</template>
        </el-table-column>
        <el-table-column label="返回条数" width="100">
          <template #default="{ row }">{{ row.result_cnt ?? '—' }}</template>
        </el-table-column>
        <el-table-column label="授权单" width="90">
          <template #default="{ row }">{{ row.grant_id ?? '—' }}</template>
        </el-table-column>
        <el-table-column prop="client_ip" label="来源 IP" min-width="130" />
        <el-table-column label="查询条件" min-width="220">
          <template #default="{ row }">
            <span class="mono">{{ row.query_cond ?? '—' }}</span>
          </template>
        </el-table-column>
      </el-table>

      <el-pagination
        class="pager"
        background
        layout="total, prev, pager, next"
        :total="result?.total ?? 0"
        :current-page="result?.page ?? 1"
        :page-size="result?.size ?? size"
        @current-change="onPageChange"
      />
    </el-card>
  </div>
</template>

<style scoped>
.summary {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 12px;
  margin-bottom: 12px;
}

.muted {
  color: #909399;
  font-size: 12px;
}

.mono {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 12px;
  color: #606266;
}

.pager {
  margin-top: 16px;
  justify-content: flex-end;
}
</style>
