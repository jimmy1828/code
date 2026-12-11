<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessageBox } from 'element-plus'
import 'element-plus/es/components/message-box/style/css'

import { errorMessage } from '@/api/http'
import { listIngestBatches, retryIngestBatch } from '@/api/ops'
import { useAuthStore } from '@/stores/auth'
import type { IngestBatchItem, IngestBatchPage } from '@/types'
import {
  BATCH_STATUS_TAG_TYPE,
  OPS_RETRY_ROLES,
  QUEUE_STATUS_TEXT,
  labelOf,
  statusTagType,
} from '@/utils/enums'

const auth = useAuthStore()
const canRetry = computed(
  () => !!auth.user && OPS_RETRY_ROLES.includes(auth.user.role),
)

const form = reactive<{ source_system: string; dataset: string; status: number | undefined }>({
  source_system: '',
  dataset: '',
  status: undefined,
})
const page = ref(1)
const size = ref(20)
const loading = ref(false)
const result = ref<IngestBatchPage | null>(null)
const retryingId = ref<string | null>(null)

async function load(resetPage = true): Promise<void> {
  if (resetPage) {
    page.value = 1
  }
  loading.value = true
  try {
    const sourceSystem = form.source_system.trim()
    const dataset = form.dataset.trim()
    result.value = await listIngestBatches({
      source_system: sourceSystem ? sourceSystem : undefined,
      dataset: dataset ? dataset : undefined,
      status: form.status,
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

function canRetryRow(row: IngestBatchItem): boolean {
  return canRetry.value && row.queue.status === 4
}

async function retry(row: IngestBatchItem): Promise<void> {
  try {
    await ElMessageBox.confirm(`确认重试批次 ${row.batch_id}？`, '重试接入批次', {
      type: 'warning',
    })
  } catch {
    return
  }
  retryingId.value = row.batch_id
  try {
    await retryIngestBatch(row.batch_id)
    ElMessage.success('已重新入队，等待处理')
    await load(false)
  } catch (error) {
    ElMessage.error(errorMessage(error))
  } finally {
    retryingId.value = null
  }
}

onMounted(() => {
  void load()
})
</script>

<template>
  <div class="page">
    <el-card shadow="never" class="page-card">
      <el-form class="query-form" label-width="auto" @submit.prevent>
        <el-form-item label="来源系统">
          <el-input
            v-model="form.source_system"
            placeholder="source_system"
            maxlength="32"
            clearable
            style="width: 180px"
            @keyup.enter="load()"
          />
        </el-form-item>
        <el-form-item label="数据集">
          <el-input
            v-model="form.dataset"
            placeholder="dataset"
            maxlength="32"
            clearable
            style="width: 180px"
            @keyup.enter="load()"
          />
        </el-form-item>
        <el-form-item label="批次状态">
          <el-select
            v-model="form.status"
            placeholder="全部状态"
            clearable
            style="width: 140px"
            @change="load()"
          >
            <el-option :value="1" label="待校验" />
            <el-option :value="2" label="校验中" />
            <el-option :value="3" label="校验通过" />
            <el-option :value="4" label="入库中" />
            <el-option :value="5" label="完成" />
            <el-option :value="6" label="整批拒收" />
          </el-select>
        </el-form-item>
        <el-form-item>
          <el-button type="primary" :loading="loading" @click="load()">查询</el-button>
        </el-form-item>
      </el-form>
    </el-card>

    <el-card shadow="never" class="page-card">
      <div class="summary">
        <span>共 {{ result?.total ?? 0 }} 个批次</span>
        <span class="muted">仅队列状态为「失败」的批次可重试</span>
      </div>

      <el-table v-loading="loading" :data="result?.items ?? []" border stripe>
        <el-table-column type="expand">
          <template #default="{ row }">
            <div class="expand">
              <div><span class="muted">拒收原因：</span>{{ row.reject_reason ?? '—' }}</div>
              <div>
                <span class="muted">队列错误类型：</span>{{ row.queue.last_error_type ?? '—' }}
              </div>
            </div>
          </template>
        </el-table-column>
        <el-table-column prop="batch_id" label="批次标识" min-width="190" />
        <el-table-column prop="source_system" label="来源系统" min-width="120" />
        <el-table-column prop="dataset" label="数据集" min-width="120" />
        <el-table-column prop="declared_count" label="声明数" width="90" />
        <el-table-column prop="received_count" label="接收数" width="90" />
        <el-table-column prop="accepted_count" label="入库数" width="90" />
        <el-table-column prop="rejected_count" label="拒收数" width="90" />
        <el-table-column label="状态" width="110">
          <template #default="{ row }">
            <el-tag :type="statusTagType(BATCH_STATUS_TAG_TYPE, row.status)" size="small">
              {{ row.status_text }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="队列" width="120">
          <template #default="{ row }">
            <template v-if="row.queue.status != null">
              <el-tag :type="row.queue.status === 4 ? 'danger' : 'info'" size="small">
                {{ labelOf(QUEUE_STATUS_TEXT, row.queue.status) }}
              </el-tag>
              <span class="retry-count">重试 {{ row.queue.retry_count ?? 0 }}</span>
            </template>
            <span v-else class="muted">—</span>
          </template>
        </el-table-column>
        <el-table-column prop="started_at" label="开始时间" min-width="170" />
        <el-table-column label="完成时间" min-width="170">
          <template #default="{ row }">{{ row.finished_at ?? '—' }}</template>
        </el-table-column>
        <el-table-column label="操作" width="100" fixed="right">
          <template #default="{ row }">
            <el-button
              v-if="canRetryRow(row as IngestBatchItem)"
              size="small"
              type="warning"
              :loading="retryingId === row.batch_id"
              @click="retry(row as IngestBatchItem)"
            >
              重试
            </el-button>
            <span v-else class="muted">—</span>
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

.expand {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 4px 24px;
}

.retry-count {
  margin-left: 6px;
  color: #909399;
  font-size: 12px;
}

.pager {
  margin-top: 16px;
  justify-content: flex-end;
}
</style>
