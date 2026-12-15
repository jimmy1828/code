<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'

import {
  approveGrant,
  createGrant,
  extendGrant,
  getGrant,
  listMyGrants,
  listPendingGrants,
  rejectGrant,
  revokeGrant,
} from '@/api/grants'
import { errorMessage } from '@/api/http'
import { useAuthStore } from '@/stores/auth'
import type { GrantItem, GrantPage } from '@/types'
import {
  GRANT_STATUS_TAG_TYPE,
  GRANT_STATUS_TEXT,
  GRANT_TYPE_TEXT,
  labelOf,
  statusTagType,
} from '@/utils/enums'

const auth = useAuthStore()
// 审批/延期/撤销/申请按钮显隐统一问能力码，与后端 Casbin 策略保持一致
const canApprove = computed(() => auth.can('grants:approve'))
const canApply = computed(() => auth.can('grants:apply'))

// ---- 我的授权单 ----
const mineStatus = ref<number | undefined>(undefined)
const minePage = ref(1)
const mineSize = ref(20)
const mineLoading = ref(false)
const mine = ref<GrantPage | null>(null)

async function loadMine(resetPage = true): Promise<void> {
  if (resetPage) {
    minePage.value = 1
  }
  mineLoading.value = true
  try {
    mine.value = await listMyGrants({
      status: mineStatus.value,
      page: minePage.value,
      size: mineSize.value,
    })
  } catch (error) {
    ElMessage.error(errorMessage(error))
  } finally {
    mineLoading.value = false
  }
}

function onMinePageChange(value: number): void {
  minePage.value = value
  void loadMine(false)
}

// ---- 待审批 ----
const pendingPage = ref(1)
const pendingSize = ref(20)
const pendingLoading = ref(false)
const pending = ref<GrantPage | null>(null)

async function loadPending(resetPage = true): Promise<void> {
  if (!canApprove.value) {
    return
  }
  if (resetPage) {
    pendingPage.value = 1
  }
  pendingLoading.value = true
  try {
    pending.value = await listPendingGrants(pendingPage.value, pendingSize.value)
  } catch (error) {
    ElMessage.error(errorMessage(error))
  } finally {
    pendingLoading.value = false
  }
}

function onPendingPageChange(value: number): void {
  pendingPage.value = value
  void loadPending(false)
}

// ---- 申请 ----
const applyVisible = ref(false)
const applying = ref(false)
const applyForm = reactive<{
  grant_type: number
  scope_dept: string[]
  range: [string, string] | null
  max_rows: number | null
  purpose: string
}>({
  grant_type: 1,
  scope_dept: [],
  range: null,
  max_rows: null,
  purpose: '',
})

function openApply(): void {
  applyForm.grant_type = 1
  applyForm.scope_dept = []
  applyForm.range = null
  applyForm.max_rows = null
  applyForm.purpose = ''
  applyVisible.value = true
}

const MAX_VALID_DAYS = 90

function disabledValidDate(date: Date): boolean {
  const start = new Date()
  start.setHours(0, 0, 0, 0)
  const end = new Date(start)
  end.setDate(end.getDate() + MAX_VALID_DAYS)
  return date.getTime() < start.getTime() || date.getTime() > end.getTime()
}

async function submitApply(): Promise<void> {
  if (applyForm.scope_dept.length === 0) {
    ElMessage.warning('请至少填写一个授权范围编码')
    return
  }
  if (!applyForm.range) {
    ElMessage.warning('请选择生效时间范围')
    return
  }
  const [validFrom, validTo] = applyForm.range
  const spanMs = new Date(validTo).getTime() - new Date(validFrom).getTime()
  if (spanMs <= 0) {
    ElMessage.warning('生效截止时间必须晚于开始时间')
    return
  }
  if (spanMs > MAX_VALID_DAYS * 24 * 3600 * 1000) {
    ElMessage.warning(`授权有效期不得超过 ${MAX_VALID_DAYS} 天`)
    return
  }
  applying.value = true
  try {
    const purpose = applyForm.purpose.trim()
    await createGrant({
      grant_type: applyForm.grant_type,
      scope_dept: applyForm.scope_dept,
      valid_from: validFrom,
      valid_to: validTo,
      max_rows: applyForm.max_rows,
      purpose: purpose ? purpose : null,
    })
    ElMessage.success('授权单已提交，等待审批')
    applyVisible.value = false
    await loadMine()
  } catch (error) {
    ElMessage.error(errorMessage(error))
  } finally {
    applying.value = false
  }
}

// ---- 审批 ----
const decisionVisible = ref(false)
const decisionBusy = ref(false)
const decision = reactive<{ action: 'approve' | 'reject'; row: GrantItem | null; note: string }>({
  action: 'approve',
  row: null,
  note: '',
})

function openDecision(row: GrantItem, action: 'approve' | 'reject'): void {
  decision.row = row
  decision.action = action
  decision.note = ''
  decisionVisible.value = true
}

async function submitDecision(): Promise<void> {
  const row = decision.row
  if (!row) {
    return
  }
  const note = decision.note.trim()
  if (decision.action === 'reject' && !note) {
    ElMessage.warning('请填写驳回原因')
    return
  }
  decisionBusy.value = true
  try {
    if (decision.action === 'approve') {
      await approveGrant(row.grant_id, note || undefined)
      ElMessage.success(`授权单 #${row.grant_id} 已通过`)
    } else {
      await rejectGrant(row.grant_id, note)
      ElMessage.success(`授权单 #${row.grant_id} 已驳回`)
    }
    decisionVisible.value = false
    await loadPending(false)
    if (pendingPage.value > 1 && (pending.value?.items.length ?? 0) === 0) {
      pendingPage.value -= 1
      await loadPending(false)
    }
  } catch (error) {
    ElMessage.error(errorMessage(error))
  } finally {
    decisionBusy.value = false
  }
}

onMounted(() => {
  void loadMine()
  void loadPending()
})

// ---- 详情 / 撤销 / 延期 ----
const detailVisible = ref(false)
const detailLoading = ref(false)
const detail = ref<GrantItem | null>(null)
const lookupId = ref<number | undefined>(undefined)

async function openDetail(grantId: number): Promise<void> {
  detailLoading.value = true
  try {
    detail.value = await getGrant(grantId)
    detailVisible.value = true
  } catch (error) {
    ElMessage.error(errorMessage(error))
  } finally {
    detailLoading.value = false
  }
}

function lookup(): void {
  if (!lookupId.value) {
    ElMessage.warning('请输入授权单编号')
    return
  }
  void openDetail(lookupId.value)
}

const canRevoke = computed(() => {
  const row = detail.value
  if (!row || row.status !== 2 || !auth.user) {
    return false
  }
  return row.applicant_id === auth.user.user_id || auth.can('grants:revoke')
})
const canExtend = computed(() => auth.can('grants:extend') && detail.value?.status === 2)

const revokeVisible = ref(false)
const revoking = ref(false)
const revokeReason = ref('')

function openRevoke(): void {
  revokeReason.value = ''
  revokeVisible.value = true
}

async function submitRevoke(): Promise<void> {
  const row = detail.value
  if (!row) {
    return
  }
  const reason = revokeReason.value.trim()
  if (!reason) {
    ElMessage.warning('请填写撤销原因')
    return
  }
  revoking.value = true
  try {
    detail.value = await revokeGrant(row.grant_id, reason)
    ElMessage.success(`授权单 #${row.grant_id} 已撤销`)
    revokeVisible.value = false
    await loadMine(false)
  } catch (error) {
    ElMessage.error(errorMessage(error))
  } finally {
    revoking.value = false
  }
}

const extendVisible = ref(false)
const extending = ref(false)
const extendTo = ref<string | null>(null)

function openExtend(): void {
  const current = detail.value?.valid_to
  extendTo.value = current ? current.replace(' ', 'T') : null
  extendVisible.value = true
}

async function submitExtend(): Promise<void> {
  const row = detail.value
  if (!row) {
    return
  }
  if (!extendTo.value) {
    ElMessage.warning('请选择延期后的截止时间')
    return
  }
  extending.value = true
  try {
    detail.value = await extendGrant(row.grant_id, extendTo.value)
    ElMessage.success(`授权单 #${row.grant_id} 已延期`)
    extendVisible.value = false
    await loadMine(false)
  } catch (error) {
    ElMessage.error(errorMessage(error))
  } finally {
    extending.value = false
  }
}
</script>

<template>
  <div class="page">
    <el-card shadow="never" class="page-card">
      <div class="summary">
        <span class="section-title">我的授权单</span>
        <el-select
          v-model="mineStatus"
          placeholder="全部状态"
          clearable
          style="width: 140px"
          @change="loadMine()"
        >
          <el-option :value="1" :label="GRANT_STATUS_TEXT[1]" />
          <el-option :value="2" :label="GRANT_STATUS_TEXT[2]" />
          <el-option :value="3" :label="GRANT_STATUS_TEXT[3]" />
          <el-option :value="6" :label="GRANT_STATUS_TEXT[6]" />
        </el-select>
        <el-button v-if="canApply" type="primary" @click="openApply">申请授权单</el-button>
        <el-input-number
          v-model="lookupId"
          :min="1"
          :controls="false"
          placeholder="授权单编号"
          style="width: 130px"
        />
        <el-button :loading="detailLoading" @click="lookup">按编号查看</el-button>
      </div>
      <p class="muted">
        跨部门查询、批量导出、短时连续多人查询均需先取得有效授权单，审批通过后按授权范围放行。
      </p>

      <el-table v-loading="mineLoading" :data="mine?.items ?? []" border stripe>
        <el-table-column prop="grant_id" label="编号" width="80" />
        <el-table-column label="类型" min-width="140">
          <template #default="{ row }">{{ labelOf(GRANT_TYPE_TEXT, row.grant_type) }}</template>
        </el-table-column>
        <el-table-column label="授权范围" min-width="160">
          <template #default="{ row }">
            <el-tag
              v-for="dept in row.scope_dept"
              :key="dept"
              size="small"
              effect="plain"
              class="dept-tag"
            >
              {{ dept }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="100">
          <template #default="{ row }">
            <el-tag :type="statusTagType(GRANT_STATUS_TAG_TYPE, row.status)" size="small">
              {{ labelOf(GRANT_STATUS_TEXT, row.status) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="生效时间" min-width="180">
          <template #default="{ row }">{{ row.valid_from }} ~ {{ row.valid_to }}</template>
        </el-table-column>
        <el-table-column prop="max_rows" label="条数上限" width="100">
          <template #default="{ row }">{{ row.max_rows ?? '—' }}</template>
        </el-table-column>
        <el-table-column prop="purpose" label="用途" width="110">
          <template #default="{ row }">{{ row.purpose ?? '—' }}</template>
        </el-table-column>
        <el-table-column prop="approver_id" label="审批人" width="110">
          <template #default="{ row }">{{ row.approver_id ?? '—' }}</template>
        </el-table-column>
        <el-table-column prop="decision_note" label="审批意见" min-width="140">
          <template #default="{ row }">{{ row.decision_note ?? '—' }}</template>
        </el-table-column>
        <el-table-column prop="created_at" label="提交时间" min-width="170" />
        <el-table-column label="操作" width="90" fixed="right">
          <template #default="{ row }">
            <el-button size="small" link type="primary" @click="openDetail(row.grant_id)">
              详情
            </el-button>
          </template>
        </el-table-column>
      </el-table>

      <el-pagination
        class="pager"
        background
        layout="total, prev, pager, next"
        :total="mine?.total ?? 0"
        :current-page="mine?.page ?? 1"
        :page-size="mine?.size ?? mineSize"
        @current-change="onMinePageChange"
      />
    </el-card>

    <el-card v-if="canApprove" shadow="never" class="page-card">
      <div class="summary">
        <span class="section-title">待审批</span>
        <el-button size="small" :loading="pendingLoading" @click="loadPending()">刷新</el-button>
      </div>

      <el-table v-loading="pendingLoading" :data="pending?.items ?? []" border stripe>
        <el-table-column prop="grant_id" label="编号" width="80" />
        <el-table-column prop="applicant_id" label="申请人" width="120" />
        <el-table-column label="类型" min-width="140">
          <template #default="{ row }">{{ labelOf(GRANT_TYPE_TEXT, row.grant_type) }}</template>
        </el-table-column>
        <el-table-column label="授权范围" min-width="160">
          <template #default="{ row }">
            <el-tag
              v-for="dept in row.scope_dept"
              :key="dept"
              size="small"
              effect="plain"
              class="dept-tag"
            >
              {{ dept }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="生效时间" min-width="180">
          <template #default="{ row }">{{ row.valid_from }} ~ {{ row.valid_to }}</template>
        </el-table-column>
        <el-table-column prop="max_rows" label="条数上限" width="100">
          <template #default="{ row }">{{ row.max_rows ?? '—' }}</template>
        </el-table-column>
        <el-table-column prop="purpose" label="用途" width="110">
          <template #default="{ row }">{{ row.purpose ?? '—' }}</template>
        </el-table-column>
        <el-table-column prop="created_at" label="提交时间" min-width="170" />
        <el-table-column label="操作" width="160" fixed="right">
          <template #default="{ row }">
            <template v-if="row.applicant_id !== auth.user?.user_id">
              <el-button size="small" type="success" @click="openDecision(row as GrantItem, 'approve')">
                通过
              </el-button>
              <el-button size="small" type="danger" @click="openDecision(row as GrantItem, 'reject')">
                驳回
              </el-button>
            </template>
            <span v-else class="muted">本人提交</span>
          </template>
        </el-table-column>
      </el-table>

      <el-pagination
        class="pager"
        background
        layout="total, prev, pager, next"
        :total="pending?.total ?? 0"
        :current-page="pending?.page ?? 1"
        :page-size="pending?.size ?? pendingSize"
        @current-change="onPendingPageChange"
      />
    </el-card>

    <el-dialog v-model="applyVisible" title="申请授权单" width="560px">
      <el-form label-width="100px">
        <el-form-item label="授权类型">
          <el-select v-model="applyForm.grant_type" style="width: 100%">
            <el-option
              v-for="(text, value) in GRANT_TYPE_TEXT"
              :key="value"
              :value="Number(value)"
              :label="text"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="授权范围">
          <el-select
            v-model="applyForm.scope_dept"
            multiple
            filterable
            allow-create
            default-first-option
            placeholder="输入部门编码后回车，如 D01"
            style="width: 100%"
          />
        </el-form-item>
        <el-form-item label="生效时间">
          <el-date-picker
            v-model="applyForm.range"
            type="datetimerange"
            value-format="YYYY-MM-DDTHH:mm:ss"
            :disabled-date="disabledValidDate"
            start-placeholder="开始时间"
            end-placeholder="截止时间"
            style="width: 100%"
          />
        </el-form-item>
        <el-form-item label="条数上限">
          <el-input-number
            v-model="applyForm.max_rows"
            :min="1"
            :max="100000"
            placeholder="可选"
            style="width: 180px"
          />
        </el-form-item>
        <el-form-item label="用途编码">
          <el-input v-model="applyForm.purpose" maxlength="16" show-word-limit placeholder="可选" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="applyVisible = false">取消</el-button>
        <el-button type="primary" :loading="applying" @click="submitApply">提交</el-button>
      </template>
    </el-dialog>

    <el-dialog
      v-model="decisionVisible"
      :title="decision.action === 'approve' ? '通过授权单' : '驳回授权单'"
      width="480px"
    >
      <p class="muted">
        授权单 #{{ decision.row?.grant_id }}（申请人 {{ decision.row?.applicant_id }}）
      </p>
      <el-input
        v-model="decision.note"
        type="textarea"
        :rows="3"
        maxlength="255"
        show-word-limit
        :placeholder="decision.action === 'reject' ? '请填写驳回原因（必填）' : '审批意见（可选）'"
      />
      <template #footer>
        <el-button @click="decisionVisible = false">取消</el-button>
        <el-button
          :type="decision.action === 'approve' ? 'success' : 'danger'"
          :loading="decisionBusy"
          @click="submitDecision"
        >
          确认{{ decision.action === 'approve' ? '通过' : '驳回' }}
        </el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="detailVisible" title="授权单详情" width="640px">
      <el-descriptions v-if="detail" :column="2" border size="small">
        <el-descriptions-item label="编号">{{ detail.grant_id }}</el-descriptions-item>
        <el-descriptions-item label="状态">
          <el-tag :type="statusTagType(GRANT_STATUS_TAG_TYPE, detail.status)" size="small">
            {{ labelOf(GRANT_STATUS_TEXT, detail.status) }}
          </el-tag>
        </el-descriptions-item>
        <el-descriptions-item label="类型">
          {{ labelOf(GRANT_TYPE_TEXT, detail.grant_type) }}
        </el-descriptions-item>
        <el-descriptions-item label="申请人">{{ detail.applicant_id }}</el-descriptions-item>
        <el-descriptions-item label="审批人">{{ detail.approver_id ?? '—' }}</el-descriptions-item>
        <el-descriptions-item label="条数上限">{{ detail.max_rows ?? '—' }}</el-descriptions-item>
        <el-descriptions-item label="授权范围" :span="2">
          <el-tag
            v-for="dept in detail.scope_dept"
            :key="dept"
            size="small"
            effect="plain"
            class="dept-tag"
          >
            {{ dept }}
          </el-tag>
        </el-descriptions-item>
        <el-descriptions-item label="生效时间" :span="2">
          {{ detail.valid_from }} ~ {{ detail.valid_to }}
        </el-descriptions-item>
        <el-descriptions-item label="用途">{{ detail.purpose ?? '—' }}</el-descriptions-item>
        <el-descriptions-item label="提交时间">{{ detail.created_at }}</el-descriptions-item>
        <el-descriptions-item label="审批时间">{{ detail.decided_at ?? '—' }}</el-descriptions-item>
        <el-descriptions-item label="审批意见">
          {{ detail.decision_note ?? '—' }}
        </el-descriptions-item>
        <el-descriptions-item label="撤销时间">{{ detail.revoked_at ?? '—' }}</el-descriptions-item>
        <el-descriptions-item label="撤销人">{{ detail.revoked_by ?? '—' }}</el-descriptions-item>
        <el-descriptions-item label="撤销原因" :span="2">
          {{ detail.revoke_reason ?? '—' }}
        </el-descriptions-item>
      </el-descriptions>
      <template #footer>
        <el-button @click="detailVisible = false">关闭</el-button>
        <el-button v-if="canExtend" type="warning" @click="openExtend">延期</el-button>
        <el-button v-if="canRevoke" type="danger" @click="openRevoke">撤销</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="revokeVisible" title="撤销授权单" width="480px">
      <p class="muted">
        撤销后授权单立即失效，且不可恢复；操作会写入审计（fail-closed）。
      </p>
      <el-input
        v-model="revokeReason"
        type="textarea"
        :rows="3"
        maxlength="255"
        show-word-limit
        placeholder="请填写撤销原因（必填）"
      />
      <template #footer>
        <el-button @click="revokeVisible = false">取消</el-button>
        <el-button type="danger" :loading="revoking" @click="submitRevoke">确认撤销</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="extendVisible" title="延期授权单" width="480px">
      <p class="muted">
        延期只能延后不能缩短，延长后总有效期仍不得超过 {{ MAX_VALID_DAYS }} 天。
      </p>
      <el-date-picker
        v-model="extendTo"
        type="datetime"
        value-format="YYYY-MM-DDTHH:mm:ss"
        placeholder="延期后的截止时间"
        style="width: 100%"
      />
      <template #footer>
        <el-button @click="extendVisible = false">取消</el-button>
        <el-button type="warning" :loading="extending" @click="submitExtend">确认延期</el-button>
      </template>
    </el-dialog>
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

.section-title {
  font-size: 15px;
  font-weight: 600;
}

.dept-tag {
  margin-right: 4px;
}

.pager {
  margin-top: 16px;
  justify-content: flex-end;
}
</style>
