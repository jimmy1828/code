<script setup lang="ts">
import { computed, ref } from 'vue'

import { errorMessage } from '@/api/http'
import {
  getPersonDetail,
  getPersonFace,
  listPersonConsents,
  searchPersons,
} from '@/api/person'
import { useAuthStore } from '@/stores/auth'
import type { PersonConsentPage, PersonFace, PersonItem, PersonPage } from '@/types'
import { PERSON_STATUS_TEXT, PERSON_TYPE_TEXT, labelOf } from '@/utils/enums'

const auth = useAuthStore()
// 同意凭证属合规数据，联网门禁只问能力码，服务端仍按 person:consent 判定
const canConsent = computed(() => auth.can('person:consent'))

const keyword = ref('')
const page = ref(1)
const size = ref(20)
const loading = ref(false)
const result = ref<PersonPage | null>(null)
const searched = ref(false)

async function search(resetPage = true): Promise<void> {
  const text = keyword.value.trim()
  if (text.length < 2) {
    ElMessage.warning('请输入姓名、学号、工号或卡号，至少 2 个字符')
    return
  }
  if (resetPage) {
    page.value = 1
  }
  loading.value = true
  try {
    result.value = await searchPersons({ keyword: text, page: page.value, size: size.value })
    searched.value = true
  } catch (error) {
    result.value = null
    ElMessage.error(errorMessage(error))
  } finally {
    loading.value = false
  }
}

function onPageChange(value: number): void {
  page.value = value
  void search(false)
}

function statusTagType(status: number): 'success' | 'info' | 'danger' {
  if (status === 1) return 'success'
  if (status === 2) return 'info'
  return 'danger'
}

// ---- 详情 / 人脸状态 / 同意凭证 ----
const detailVisible = ref(false)
const detailLoading = ref(false)
const detail = ref<PersonItem | null>(null)
const face = ref<PersonFace | null>(null)

const consents = ref<PersonConsentPage | null>(null)
const consentPage = ref(1)
const consentSize = 10
const consentLoading = ref(false)

async function openDetail(row: PersonItem): Promise<void> {
  detail.value = row
  face.value = null
  consents.value = null
  consentPage.value = 1
  detailVisible.value = true
  detailLoading.value = true
  try {
    detail.value = await getPersonDetail(row.person_id)
  } catch (error) {
    ElMessage.error(errorMessage(error))
    detailVisible.value = false
    return
  } finally {
    detailLoading.value = false
  }
  try {
    face.value = await getPersonFace(row.person_id)
  } catch (error) {
    face.value = null
    ElMessage.error(errorMessage(error))
  }
  if (canConsent.value) {
    await loadConsents()
  }
}

async function loadConsents(): Promise<void> {
  const person = detail.value
  if (!person || !canConsent.value) {
    return
  }
  consentLoading.value = true
  try {
    consents.value = await listPersonConsents(person.person_id, consentPage.value, consentSize)
  } catch (error) {
    consents.value = null
    ElMessage.error(errorMessage(error))
  } finally {
    consentLoading.value = false
  }
}

function onConsentPageChange(value: number): void {
  consentPage.value = value
  void loadConsents()
}
</script>

<template>
  <div class="page">
    <el-card shadow="never" class="page-card">
      <el-form class="query-form" label-width="auto" @submit.prevent>
        <el-form-item label="关键词">
          <el-input
            v-model="keyword"
            placeholder="姓名 / 学号 / 工号 / 卡号"
            clearable
            style="width: 280px"
            @keyup.enter="search()"
          />
        </el-form-item>
        <el-form-item>
          <el-button type="primary" :loading="loading" @click="search()">查询</el-button>
        </el-form-item>
      </el-form>
      <p class="muted">
        姓名按角色与数据范围脱敏：无权限时为「张*」形式；跨部门查询需有效授权单。
      </p>
    </el-card>

    <el-card v-if="result" shadow="never" class="page-card">
      <div class="summary">
        <span>共 {{ result.total }} 条</span>
        <el-tag v-if="result.grant_id" type="warning" effect="plain">
          使用授权单 #{{ result.grant_id }}
        </el-tag>
      </div>

      <el-table v-loading="loading" :data="result.items" border stripe>
        <el-table-column prop="person_id" label="人员标识" min-width="130" />
        <el-table-column prop="name" label="姓名" min-width="100" />
        <el-table-column prop="student_no" label="学号" min-width="120">
          <template #default="{ row }">{{ row.student_no ?? '—' }}</template>
        </el-table-column>
        <el-table-column prop="staff_no" label="工号" min-width="120">
          <template #default="{ row }">{{ row.staff_no ?? '—' }}</template>
        </el-table-column>
        <el-table-column prop="dept_name" label="部门" min-width="150">
          <template #default="{ row }">{{ row.dept_name ?? row.dept_id }}</template>
        </el-table-column>
        <el-table-column label="人员类型" width="100">
          <template #default="{ row }">{{ labelOf(PERSON_TYPE_TEXT, row.person_type) }}</template>
        </el-table-column>
        <el-table-column label="状态" width="110">
          <template #default="{ row }">
            <el-tag :type="statusTagType(row.status)" size="small">
              {{ labelOf(PERSON_STATUS_TEXT, row.status) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="source_system" label="来源系统" min-width="110" />
        <el-table-column prop="updated_at" label="更新时间" min-width="170" />
        <el-table-column label="操作" width="90" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" @click="openDetail(row as PersonItem)">详情</el-button>
          </template>
        </el-table-column>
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

    <el-drawer v-model="detailVisible" title="人员详情" size="600px">
      <div v-loading="detailLoading">
        <el-descriptions v-if="detail" :column="2" border>
          <el-descriptions-item label="姓名">{{ detail.name }}</el-descriptions-item>
          <el-descriptions-item label="人员标识">{{ detail.person_id }}</el-descriptions-item>
          <el-descriptions-item label="学号">{{ detail.student_no ?? '—' }}</el-descriptions-item>
          <el-descriptions-item label="工号">{{ detail.staff_no ?? '—' }}</el-descriptions-item>
          <el-descriptions-item label="部门">
            {{ detail.dept_name ?? detail.dept_id }}
          </el-descriptions-item>
          <el-descriptions-item label="人员类型">
            {{ labelOf(PERSON_TYPE_TEXT, detail.person_type) }}
          </el-descriptions-item>
          <el-descriptions-item label="状态">
            <el-tag :type="statusTagType(detail.status)" size="small">
              {{ labelOf(PERSON_STATUS_TEXT, detail.status) }}
            </el-tag>
          </el-descriptions-item>
          <el-descriptions-item label="来源系统">{{ detail.source_system }}</el-descriptions-item>
          <el-descriptions-item label="更新时间" :span="2">
            {{ detail.updated_at }}
          </el-descriptions-item>
        </el-descriptions>

        <div class="block-title">人脸特征状态</div>
        <el-descriptions v-if="face" :column="2" border>
          <el-descriptions-item label="记录">
            <el-tag :type="face.has_record ? 'success' : 'info'" size="small">
              {{ face.has_record ? '有记录' : '无记录' }}
            </el-tag>
          </el-descriptions-item>
          <el-descriptions-item label="下发状态">{{ face.status_label }}</el-descriptions-item>
          <el-descriptions-item label="特征版本">
            {{ face.feature_version ?? '—' }}
          </el-descriptions-item>
          <el-descriptions-item label="采集日期">{{ face.captured_at ?? '—' }}</el-descriptions-item>
          <el-descriptions-item label="来源系统">
            {{ face.source_system ?? '—' }}
          </el-descriptions-item>
          <el-descriptions-item label="更新">
            {{ face.updated_at ?? '—' }}
          </el-descriptions-item>
        </el-descriptions>
        <el-empty v-else description="人脸状态不可用" :image-size="48" />

        <div class="block-title">同意凭证</div>
        <template v-if="canConsent">
          <div class="summary">
            <span class="muted">共 {{ consents?.total ?? 0 }} 条</span>
            <el-tag v-if="consents?.grant_id" type="warning" effect="plain">
              使用授权单 #{{ consents.grant_id }}
            </el-tag>
          </div>
          <el-table v-loading="consentLoading" :data="consents?.items ?? []" border size="small">
            <el-table-column prop="purpose_label" label="用途" min-width="110" />
            <el-table-column label="状态" width="90">
              <template #default="{ row }">
                <el-tag :type="row.active ? 'success' : 'info'" size="small">
                  {{ row.active ? '有效' : '已撤回' }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column prop="consent_at" label="签署时间" min-width="160" />
            <el-table-column label="撤回时间" min-width="160">
              <template #default="{ row }">{{ row.withdraw_at ?? '—' }}</template>
            </el-table-column>
            <el-table-column prop="evidence_ref" label="证据引用" min-width="140" />
          </el-table>
          <el-pagination
            class="pager"
            background
            layout="prev, pager, next"
            :total="consents?.total ?? 0"
            :current-page="consentPage"
            :page-size="consentSize"
            @current-change="onConsentPageChange"
          />
        </template>
        <p v-else class="muted">当前角色无权查看同意凭证（需 person:consent 能力）。</p>
      </div>
    </el-drawer>
  </div>
</template>

<style scoped>
.summary {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 12px;
}

.pager {
  margin-top: 16px;
  justify-content: flex-end;
}

.block-title {
  margin: 20px 0 10px;
  font-weight: 600;
}
</style>
