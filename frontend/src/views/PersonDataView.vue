<script setup lang="ts">
import { computed, ref } from 'vue'
import { ElMessageBox } from 'element-plus'
import type { UploadRequestOptions } from 'element-plus'
import 'element-plus/es/components/message-box/style/css'

import { errorMessage, saveFile } from '@/api/http'
import {
  applyPersonCleaning,
  exportPersons,
  importPersons,
  previewPersonCleaning,
  reconcilePersons,
  transformPersons,
  validatePersons,
} from '@/api/person'
import { useAuthStore } from '@/stores/auth'
import type {
  PersonCleaningReport,
  PersonImportResult,
  PersonReconcileReport,
  PersonTransformReport,
  PersonValidationReport,
} from '@/types'

const auth = useAuthStore()
// 三个门禁与后端能力码一一对应：导出 / 导入与清洗 / 巡检与对账
const canExport = computed(() => auth.can('person:export'))
const canImport = computed(() => auth.can('person:import'))
const canRead = computed(() => auth.can('person:read'))

// ---- 导出 ----
const exportDept = ref('')
const exportKeyword = ref('')
const exporting = ref(false)

async function submitExport(): Promise<void> {
  const dept = exportDept.value.trim()
  if (!dept) {
    ElMessage.warning('请填写部门编码')
    return
  }
  exporting.value = true
  try {
    // 服务端先写审计再吐数据：审计失败会返回 503 而非空文件
    const file = await exportPersons(dept, exportKeyword.value)
    saveFile(file, `persons_${dept}.csv`)
    ElMessage.success('导出成功，已开始下载')
  } catch (error) {
    ElMessage.error(errorMessage(error))
  } finally {
    exporting.value = false
  }
}

// ---- 导入 ----
const importing = ref(false)
const importResult = ref<PersonImportResult | null>(null)

async function submitImport({ file }: UploadRequestOptions): Promise<void> {
  importing.value = true
  importResult.value = null
  try {
    importResult.value = await importPersons(file)
    ElMessage.success(`导入完成：接收 ${importResult.value.total} 行`)
  } catch (error) {
    ElMessage.error(errorMessage(error))
  } finally {
    importing.value = false
  }
}

// ---- 清洗 ----
const cleanDept = ref('')
const cleaning = ref(false)
const applying = ref(false)
const cleanReport = ref<PersonCleaningReport | null>(null)

async function previewClean(): Promise<void> {
  cleaning.value = true
  cleanReport.value = null
  try {
    cleanReport.value = await previewPersonCleaning(cleanDept.value)
  } catch (error) {
    ElMessage.error(errorMessage(error))
  } finally {
    cleaning.value = false
  }
}

async function applyClean(): Promise<void> {
  try {
    await ElMessageBox.confirm(
      '清洗只修复可确定性字段（去空白、手机号与日期格式等），有问题的行整行跳过，是否继续？',
      '执行清洗',
      { type: 'warning' },
    )
  } catch {
    return
  }
  applying.value = true
  cleanReport.value = null
  try {
    cleanReport.value = await applyPersonCleaning(cleanDept.value)
    ElMessage.success(`清洗完成：更新 ${cleanReport.value.updated_persons} 人`)
  } catch (error) {
    ElMessage.error(errorMessage(error))
  } finally {
    applying.value = false
  }
}

// ---- 质量巡检 ----
const validatePage = ref(1)
const validateSize = ref(20)
const validating = ref(false)
const validation = ref<PersonValidationReport | null>(null)

async function loadValidation(resetPage = true): Promise<void> {
  if (resetPage) {
    validatePage.value = 1
  }
  validating.value = true
  try {
    validation.value = await validatePersons(validatePage.value, validateSize.value)
  } catch (error) {
    validation.value = null
    ElMessage.error(errorMessage(error))
  } finally {
    validating.value = false
  }
}

function onValidationPageChange(value: number): void {
  validatePage.value = value
  void loadValidation(false)
}

// ---- 源系统转换预览 ----
const transformSource = ref('dc_person')
const transforming = ref(false)
const transformReport = ref<PersonTransformReport | null>(null)

async function submitTransform({ file }: UploadRequestOptions): Promise<void> {
  transforming.value = true
  transformReport.value = null
  try {
    transformReport.value = await transformPersons(file, transformSource.value)
    ElMessage.success(`转换完成：可入库 ${transformReport.value.transformed} 行`)
  } catch (error) {
    ElMessage.error(errorMessage(error))
  } finally {
    transforming.value = false
  }
}

// ---- 全量对账 ----
const reconcileSource = ref('dc_person')
const reconciling = ref(false)
const reconcileReport = ref<PersonReconcileReport | null>(null)

async function submitReconcile({ file }: UploadRequestOptions): Promise<void> {
  reconciling.value = true
  reconcileReport.value = null
  try {
    reconcileReport.value = await reconcilePersons(file, reconcileSource.value)
    const report = reconcileReport.value
    if (report.alert) {
      ElMessage.warning(`差异率 ${(report.diff_ratio * 100).toFixed(3)}%，已超过告警阈值`)
    } else {
      ElMessage.success('对账通过，差异率在阈值内')
    }
  } catch (error) {
    ElMessage.error(errorMessage(error))
  } finally {
    reconciling.value = false
  }
}
</script>

<template>
  <div class="page">
    <el-card v-if="canExport" shadow="never" class="page-card">
      <div class="block-title">批量导出</div>
      <el-form class="query-form" label-width="auto" @submit.prevent>
        <el-form-item label="部门编码">
          <el-input v-model="exportDept" placeholder="必填，如 D0101" style="width: 180px" />
        </el-form-item>
        <el-form-item label="关键词">
          <el-input v-model="exportKeyword" placeholder="可选，姓名/学号/工号" style="width: 200px" />
        </el-form-item>
        <el-form-item>
          <el-button type="primary" :loading="exporting" @click="submitExport">导出 CSV</el-button>
        </el-form-item>
      </el-form>
      <p class="muted">
        导出需有效 EXPORT 授权单，响应先写审计再吐数据；文件不落盘，姓名按数据范围脱敏。
      </p>
    </el-card>

    <el-card v-if="canImport" shadow="never" class="page-card">
      <div class="block-title">人员主数据导入</div>
      <el-upload :show-file-list="false" accept=".csv" :http-request="submitImport">
        <el-button type="primary" :loading="importing">上传并导入</el-button>
      </el-upload>
      <p class="muted">
        契约 12 列（person_id / student_no / staff_no / cert_hash / name / dept_id / dept_name /
        person_type / status / source_system / created_at / updated_at），UTF-8，≤50 MB、≤5 万行。
      </p>
      <el-descriptions v-if="importResult" :column="3" border size="small">
        <el-descriptions-item label="接收行数">{{ importResult.total }}</el-descriptions-item>
        <el-descriptions-item label="写入行数">{{ importResult.written }}</el-descriptions-item>
        <el-descriptions-item label="数据集">{{ importResult.dataset }}</el-descriptions-item>
      </el-descriptions>
    </el-card>

    <el-card v-if="canImport" shadow="never" class="page-card">
      <div class="block-title">数据清洗</div>
      <el-form class="query-form" label-width="auto" @submit.prevent>
        <el-form-item label="部门编码">
          <el-input v-model="cleanDept" placeholder="可选，留空清洗全部" style="width: 200px" />
        </el-form-item>
        <el-form-item>
          <el-button :loading="cleaning" @click="previewClean">预览</el-button>
          <el-button type="primary" :loading="applying" @click="applyClean">执行清洗</el-button>
        </el-form-item>
      </el-form>
      <p class="muted">预览只读；执行会整批事务更新，问题行跳过，报告只含标识、列名与计数。</p>

      <template v-if="cleanReport">
        <el-descriptions :column="3" border size="small">
          <el-descriptions-item label="扫描行数">{{ cleanReport.scanned }}</el-descriptions-item>
          <el-descriptions-item label="可修复人数">
            {{ cleanReport.cleanable_persons }}
          </el-descriptions-item>
          <el-descriptions-item label="可修复字段">
            {{ cleanReport.cleanable_fields }}
          </el-descriptions-item>
          <el-descriptions-item label="已更新人数">
            {{ cleanReport.updated_persons }}
          </el-descriptions-item>
          <el-descriptions-item label="跳过人数">
            {{ cleanReport.skipped_persons }}
          </el-descriptions-item>
          <el-descriptions-item label="问题数">{{ cleanReport.issue_count }}</el-descriptions-item>
        </el-descriptions>
        <p class="muted">
          模式：{{ cleanReport.applied ? '已执行' : '仅预览' }}；
          <span v-if="cleanReport.changes_truncated">变更清单已截断；</span>
          <span v-if="cleanReport.issues_truncated">问题清单已截断。</span>
        </p>
        <el-table :data="cleanReport.changes" border size="small">
          <el-table-column prop="person_id" label="人员标识" min-width="130" />
          <el-table-column prop="field" label="字段" width="120" />
          <el-table-column prop="action_label" label="处理动作" min-width="140" />
        </el-table>
        <el-table :data="cleanReport.issues" border size="small" class="sub-table">
          <el-table-column prop="person_id" label="人员标识" min-width="130" />
          <el-table-column prop="field" label="字段" width="120" />
          <el-table-column prop="reason" label="不可自动修复原因" min-width="200" />
        </el-table>
      </template>
    </el-card>

    <el-card v-if="canRead" shadow="never" class="page-card">
      <div class="block-title">数据质量巡检</div>
      <el-button :loading="validating" @click="loadValidation()">开始巡检</el-button>
      <p class="muted">按当前数据范围扫描，跨部门不因授权单扩大；超出扫描上限需按部门分批。</p>

      <template v-if="validation">
        <el-descriptions :column="3" border size="small">
          <el-descriptions-item label="扫描人数">{{ validation.scanned }}</el-descriptions-item>
          <el-descriptions-item label="不合规人数">
            {{ validation.invalid_persons }}
          </el-descriptions-item>
          <el-descriptions-item label="问题条数">{{ validation.issue_count }}</el-descriptions-item>
        </el-descriptions>
        <el-table :data="validation.issues" border size="small" class="sub-table">
          <el-table-column prop="person_id" label="人员标识" min-width="130" />
          <el-table-column prop="field" label="字段" width="120" />
          <el-table-column prop="reason" label="问题" min-width="200" />
          <el-table-column prop="severity" label="级别" width="90" />
        </el-table>
        <el-pagination
          class="pager"
          background
          layout="total, prev, pager, next"
          :total="validation.issue_count"
          :current-page="validation.page"
          :page-size="validation.size"
          @current-change="onValidationPageChange"
        />
      </template>
    </el-card>

    <el-card v-if="canImport" shadow="never" class="page-card">
      <div class="block-title">源系统转换预览</div>
      <el-form class="query-form" label-width="auto" @submit.prevent>
        <el-form-item label="来源系统">
          <el-input v-model="transformSource" placeholder="缺省 dc_person" style="width: 180px" />
        </el-form-item>
        <el-form-item>
          <el-upload :show-file-list="false" accept=".csv" :http-request="submitTransform">
            <el-button type="primary" :loading="transforming">上传并预览</el-button>
          </el-upload>
        </el-form-item>
      </el-form>
      <p class="muted">只读预览：返回契约化行数与问题清单，不落库，也不回显任何字段原值。</p>

      <template v-if="transformReport">
        <el-descriptions :column="4" border size="small">
          <el-descriptions-item label="总行数">
            {{ transformReport.total_rows }}
          </el-descriptions-item>
          <el-descriptions-item label="可转换">
            {{ transformReport.transformed }}
          </el-descriptions-item>
          <el-descriptions-item label="跳过">{{ transformReport.skipped }}</el-descriptions-item>
          <el-descriptions-item label="问题数">
            {{ transformReport.issue_count }}
          </el-descriptions-item>
        </el-descriptions>
        <el-table :data="transformReport.issues" border size="small" class="sub-table">
          <el-table-column prop="line" label="行号" width="90" />
          <el-table-column prop="field" label="字段" width="140" />
          <el-table-column prop="reason" label="原因" min-width="220" />
        </el-table>
      </template>
    </el-card>

    <el-card v-if="canRead" shadow="never" class="page-card">
      <div class="block-title">全量对账</div>
      <el-form class="query-form" label-width="auto" @submit.prevent>
        <el-form-item label="来源系统">
          <el-input v-model="reconcileSource" placeholder="缺省 dc_person" style="width: 180px" />
        </el-form-item>
        <el-form-item>
          <el-upload :show-file-list="false" accept=".csv" :http-request="submitReconcile">
            <el-button type="primary" :loading="reconciling">上传快照并对账</el-button>
          </el-upload>
        </el-form-item>
      </el-form>
      <p class="muted">对账只比对条数，不读取、不回显任何人员字段；差异率超过阈值即告警。</p>

      <el-descriptions v-if="reconcileReport" :column="3" border size="small">
        <el-descriptions-item label="申报条数">
          {{ reconcileReport.declared_rows }}
        </el-descriptions-item>
        <el-descriptions-item label="库内条数">{{ reconcileReport.db_rows }}</el-descriptions-item>
        <el-descriptions-item label="差异条数">{{ reconcileReport.diff }}</el-descriptions-item>
        <el-descriptions-item label="差异率">
          {{ (reconcileReport.diff_ratio * 100).toFixed(3) }}%
        </el-descriptions-item>
        <el-descriptions-item label="告警阈值">
          {{ (reconcileReport.threshold * 100).toFixed(3) }}%
        </el-descriptions-item>
        <el-descriptions-item label="结论">
          <el-tag :type="reconcileReport.alert ? 'danger' : 'success'" size="small">
            {{ reconcileReport.alert ? '超阈值告警' : '正常' }}
          </el-tag>
        </el-descriptions-item>
      </el-descriptions>
    </el-card>

    <el-empty v-if="!canRead && !canExport && !canImport" description="当前角色无人员数据治理权限" />
  </div>
</template>

<style scoped>
.block-title {
  margin-bottom: 12px;
  font-weight: 600;
}

.sub-table {
  margin-top: 12px;
}

.pager {
  margin-top: 16px;
  justify-content: flex-end;
}
</style>
