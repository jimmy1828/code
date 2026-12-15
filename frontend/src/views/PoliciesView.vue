<script setup lang="ts">
import { ElMessageBox } from 'element-plus'
import { computed, onMounted, reactive, ref } from 'vue'

import { errorMessage } from '@/api/http'
import { createPolicy, listPolicies, removePolicy } from '@/api/policies'
import type { PolicyItem } from '@/types'
import {
  POLICY_ACTION_TEXT,
  POLICY_CAPABILITIES,
  POLICY_RESOURCE_TEXT,
  ROLE_TEXT,
} from '@/utils/enums'

const loading = ref(false)
const policies = ref<PolicyItem[]>([])
const roleFilter = ref<string | undefined>(undefined)

const roleOptions = Object.keys(ROLE_TEXT)

const filtered = computed(() =>
  roleFilter.value ? policies.value.filter((item) => item.role === roleFilter.value) : policies.value,
)

function roleLabel(role: string): string {
  return ROLE_TEXT[role] ?? role
}

function resourceLabel(resource: string): string {
  return POLICY_RESOURCE_TEXT[resource] ?? resource
}

function actionLabel(action: string): string {
  return POLICY_ACTION_TEXT[action] ?? action
}

async function load(): Promise<void> {
  loading.value = true
  try {
    const page = await listPolicies()
    policies.value = page.items
  } catch (error) {
    ElMessage.error(errorMessage(error))
  } finally {
    loading.value = false
  }
}

const addVisible = ref(false)
const adding = ref(false)
const form = reactive<{ role: string; resource: string; action: string }>({
  role: 'viewer',
  resource: 'person',
  action: 'read',
})

const resourceOptions = Object.keys(POLICY_RESOURCE_TEXT)
const actionOptions = computed(() =>
  POLICY_CAPABILITIES.filter((item) => item.resource === form.resource),
)

function openAdd(): void {
  form.role = 'viewer'
  form.resource = 'person'
  form.action = 'read'
  addVisible.value = true
}

function onResourceChange(): void {
  form.action = actionOptions.value[0]?.action ?? ''
}

async function submitAdd(): Promise<void> {
  if (!form.role || !form.resource || !form.action) {
    ElMessage.warning('请选择角色与能力')
    return
  }
  adding.value = true
  try {
    await createPolicy({ role: form.role, resource: form.resource, action: form.action })
    ElMessage.success('已新增授权策略')
    addVisible.value = false
    await load()
  } catch (error) {
    ElMessage.error(errorMessage(error))
  } finally {
    adding.value = false
  }
}

const removing = ref<string | null>(null)

function rowKey(item: PolicyItem): string {
  return `${item.role}:${item.resource}:${item.action}`
}

async function onRemove(item: PolicyItem): Promise<void> {
  const label = `${roleLabel(item.role)} · ${resourceLabel(item.resource)} / ${actionLabel(item.action)}`
  try {
    await ElMessageBox.confirm(`确认删除该授权策略？\n${label}`, '删除授权策略', {
      type: 'warning',
    })
  } catch {
    return
  }
  removing.value = rowKey(item)
  try {
    await removePolicy({ role: item.role, resource: item.resource, action: item.action })
    ElMessage.success('已删除授权策略')
    await load()
  } catch (error) {
    ElMessage.error(errorMessage(error))
  } finally {
    removing.value = null
  }
}

onMounted(() => {
  void load()
})
</script>

<template>
  <div class="page">
    <el-card shadow="never" class="page-card">
      <div class="summary">
        <span class="section-title">访问策略</span>
        <el-select
          v-model="roleFilter"
          placeholder="全部角色"
          clearable
          style="width: 160px"
        >
          <el-option v-for="role in roleOptions" :key="role" :value="role" :label="roleLabel(role)" />
        </el-select>
        <el-button type="primary" @click="openAdd">新增授权</el-button>
        <el-button :loading="loading" @click="load()">刷新</el-button>
      </div>
      <p class="muted">
        策略只决定角色对某类能力的授权，具体数据范围仍由 service 层的 ABAC 判定；所有查询与变更均写入审计。
        系统管理员具备兜底能力，删除其策略不会导致系统无法维护。
      </p>

      <el-table v-loading="loading" :data="filtered" border stripe :row-key="rowKey">
        <el-table-column label="角色" min-width="160">
          <template #default="{ row }">
            <el-tag size="small" effect="plain">{{ roleLabel(row.role) }}</el-tag>
            <span class="code">{{ row.role }}</span>
          </template>
        </el-table-column>
        <el-table-column label="资源" min-width="140">
          <template #default="{ row }">{{ resourceLabel(row.resource) }}</template>
        </el-table-column>
        <el-table-column label="动作" min-width="120">
          <template #default="{ row }">{{ actionLabel(row.action) }}</template>
        </el-table-column>
        <el-table-column label="策略键" min-width="200">
          <template #default="{ row }">{{ row.role }} / {{ row.resource }} / {{ row.action }}</template>
        </el-table-column>
        <el-table-column label="操作" width="100" fixed="right">
          <template #default="{ row }">
            <el-button
              size="small"
              link
              type="danger"
              :loading="removing === rowKey(row as PolicyItem)"
              @click="onRemove(row as PolicyItem)"
            >
              删除
            </el-button>
          </template>
        </el-table-column>
      </el-table>

      <p class="muted">共 {{ filtered.length }} 条</p>
    </el-card>

    <el-dialog v-model="addVisible" title="新增授权策略" width="480px">
      <el-form label-width="90px">
        <el-form-item label="角色">
          <el-select v-model="form.role" style="width: 100%">
            <el-option v-for="role in roleOptions" :key="role" :value="role" :label="roleLabel(role)" />
          </el-select>
        </el-form-item>
        <el-form-item label="资源">
          <el-select v-model="form.resource" style="width: 100%" @change="onResourceChange">
            <el-option
              v-for="resource in resourceOptions"
              :key="resource"
              :value="resource"
              :label="resourceLabel(resource)"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="动作">
          <el-select v-model="form.action" style="width: 100%">
            <el-option
              v-for="item in actionOptions"
              :key="item.action"
              :value="item.action"
              :label="actionLabel(item.action)"
            />
          </el-select>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="addVisible = false">取消</el-button>
        <el-button type="primary" :loading="adding" @click="submitAdd">确认新增</el-button>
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

.code {
  margin-left: 8px;
  color: #909399;
  font-size: 12px;
}
</style>
