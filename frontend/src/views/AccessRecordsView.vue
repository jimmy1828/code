<script setup lang="ts">
import { computed, reactive, ref } from 'vue'

import { queryByGateKeyword, queryByPersonKeyword } from '@/api/access'
import { errorMessage } from '@/api/http'
import type { AccessResult } from '@/types'
import { AUTH_TYPE_TEXT, DIRECTION_TEXT, RESULT_TEXT, labelOf } from '@/utils/enums'

type Mode = 'person' | 'gate'

const mode = ref<Mode>('person')
const page = ref(1)
const loading = ref(false)
const result = ref<AccessResult | null>(null)
const searched = ref(false)

function pad(value: number): string {
  return String(value).padStart(2, '0')
}

function formatLocal(date: Date): string {
  return (
    `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}` +
    `T${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`
  )
}

function defaultRange(): [string, string] {
  const end = new Date()
  const start = new Date(end.getTime() - 24 * 3600 * 1000)
  return [formatLocal(start), formatLocal(end)]
}

const form = reactive<{ target: string; range: [string, string] | null; size: number }>({
  target: '',
  range: defaultRange(),
  size: 20,
})

const personNameMap = computed<Map<string, string>>(() => {
  const map = new Map<string, string>()
  for (const item of result.value?.persons ?? []) {
    map.set(item.person_id, item.name)
  }
  return map
})

async function search(resetPage = true): Promise<void> {
  const target = form.target.trim()
  if (!target) {
    ElMessage.warning(
      mode.value === 'person' ? '请输入人员ID、姓名、工号或单位名' : '请输入门点ID或名称',
    )
    return
  }
  if (!form.range) {
    ElMessage.warning('请选择时间范围')
    return
  }
  if (resetPage) {
    page.value = 1
  }
  loading.value = true
  try {
    const query = { start: form.range[0], end: form.range[1], page: page.value, size: form.size }
    result.value =
      mode.value === 'person'
        ? await queryByPersonKeyword(target, query)
        : await queryByGateKeyword(target, query)
    searched.value = true
  } catch (error) {
    result.value = null
    ElMessage.error(errorMessage(error))
  } finally {
    loading.value = false
  }
}

function onModeChange(): void {
  form.target = ''
  result.value = null
  searched.value = false
}

function onPageChange(value: number): void {
  page.value = value
  void search(false)
}
</script>

<template>
  <div class="page">
    <el-card shadow="never" class="page-card">
      <el-radio-group v-model="mode" @change="onModeChange">
        <el-radio-button value="person">按人员查询</el-radio-button>
        <el-radio-button value="gate">按门点查询</el-radio-button>
      </el-radio-group>

      <el-form class="query-form" label-width="auto" style="margin-top: 16px">
        <el-form-item :label="mode === 'person' ? '人员信息' : '门点信息'">
          <el-input
            v-model="form.target"
            :placeholder="mode === 'person' ? '人员ID / 姓名 / 工号 / 单位名' : '门点ID / 名称'"
            clearable
            style="width: 260px"
            @keyup.enter="search()"
          />
        </el-form-item>
        <el-form-item label="时间范围">
          <el-date-picker
            v-model="form.range"
            type="datetimerange"
            value-format="YYYY-MM-DDTHH:mm:ss"
            start-placeholder="开始时间"
            end-placeholder="结束时间"
            :clearable="false"
          />
        </el-form-item>
        <el-form-item label="每页条数">
          <el-select v-model="form.size" style="width: 100px">
            <el-option :value="20" label="20" />
            <el-option :value="50" label="50" />
            <el-option :value="100" label="100" />
          </el-select>
        </el-form-item>
        <el-form-item>
          <el-button type="primary" :loading="loading" @click="search()">查询</el-button>
        </el-form-item>
      </el-form>
    </el-card>

    <el-card v-if="result" shadow="never" class="page-card">
      <div class="summary">
        <span>共 {{ result.total }} 条</span>
        <el-tag v-if="result.person" type="info" effect="plain">
          人员：{{ result.person.name }}（{{ result.person.person_id }}）
        </el-tag>
        <template v-if="result.persons && result.persons.length">
          <el-tag type="info" effect="plain">匹配人员：{{ result.persons.length }} 人</el-tag>
          <el-tag
            v-for="item in result.persons.slice(0, 5)"
            :key="item.person_id"
            type="info"
            effect="plain"
          >
            {{ item.name }}（{{ item.person_id }}）
          </el-tag>
          <el-tag v-if="result.persons.length > 5" type="info" effect="plain">
            等 {{ result.persons.length }} 人
          </el-tag>
        </template>
        <el-tag v-if="result.gate" type="info" effect="plain">
          门点：{{ result.gate.gate_name }}（{{ result.gate.gate_id }}，楼栋 {{ result.gate.building_id }}）
        </el-tag>
        <template v-if="result.gates && result.gates.length">
          <el-tag type="info" effect="plain">匹配门点：{{ result.gates.length }} 个</el-tag>
          <el-tag
            v-for="item in result.gates.slice(0, 5)"
            :key="item.gate_id"
            type="info"
            effect="plain"
          >
            {{ item.gate_name }}（{{ item.gate_id }}，楼栋 {{ item.building_id }}）
          </el-tag>
          <el-tag v-if="result.gates.length > 5" type="info" effect="plain">
            等 {{ result.gates.length }} 个
          </el-tag>
        </template>
        <el-tag v-if="result.grant_id" type="warning" effect="plain">
          使用授权单 #{{ result.grant_id }}
        </el-tag>
      </div>

      <el-table v-loading="loading" :data="result.items" border stripe>
        <el-table-column prop="person_id" label="人员标识" min-width="130" />
        <el-table-column label="姓名" min-width="100">
          <template #default="{ row }">{{ personNameMap.get(row.person_id) ?? '—' }}</template>
        </el-table-column>
        <el-table-column prop="gate_id" label="门点标识" min-width="120" />
        <el-table-column prop="gate_name" label="门点名称" min-width="140">
          <template #default="{ row }">{{ row.gate_name ?? '—' }}</template>
        </el-table-column>
        <el-table-column prop="access_time" label="通行时间" min-width="170" />
        <el-table-column label="方向" width="80">
          <template #default="{ row }">{{ labelOf(DIRECTION_TEXT, row.direction) }}</template>
        </el-table-column>
        <el-table-column label="认证方式" width="100">
          <template #default="{ row }">{{ labelOf(AUTH_TYPE_TEXT, row.auth_type) }}</template>
        </el-table-column>
        <el-table-column label="结果" width="90">
          <template #default="{ row }">
            <el-tag :type="row.result === 0 ? 'success' : 'danger'" size="small">
              {{ labelOf(RESULT_TEXT, row.result) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="device_id" label="设备" min-width="110">
          <template #default="{ row }">{{ row.device_id ?? '—' }}</template>
        </el-table-column>
        <el-table-column prop="source_system" label="来源系统" min-width="110" />
      </el-table>

      <el-pagination
        class="pager"
        background
        layout="total, prev, pager, next"
        :total="result.total"
        :current-page="result.page"
        :page-size="result.size"
        @current-change="onPageChange"
      />
    </el-card>

    <el-empty v-else-if="searched && !loading" description="暂无数据" />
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

.pager {
  margin-top: 16px;
  justify-content: flex-end;
}
</style>
