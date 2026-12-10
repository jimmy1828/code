<script setup lang="ts">
import { BarChart } from 'echarts/charts'
import { GridComponent, TooltipComponent } from 'echarts/components'
import * as echarts from 'echarts/core'
import { CanvasRenderer } from 'echarts/renderers'
import { nextTick, onBeforeUnmount, ref } from 'vue'

import { diagnoseAttribution } from '@/api/diagnose'
import { errorMessage } from '@/api/http'
import type { DiagnoseResult } from '@/types'
import { CONFIDENCE_TEXT, VERDICT_TAG_TYPE, VERDICT_TEXT } from '@/utils/enums'

// 按需注册：只引入柱状图、坐标系、提示框与 Canvas 渲染器
echarts.use([BarChart, GridComponent, TooltipComponent, CanvasRenderer])

const gateId = ref('')
const result = ref<DiagnoseResult | null>(null)
const loading = ref(false)
const chartRef = ref<HTMLDivElement | null>(null)
let chart: ReturnType<typeof echarts.init> | null = null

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

const range = ref<[string, string] | null>(defaultRange())

async function search(): Promise<void> {
  const gate = gateId.value.trim()
  if (!gate) {
    ElMessage.warning('请输入门点标识')
    return
  }
  if (!range.value) {
    ElMessage.warning('请选择时间范围')
    return
  }
  loading.value = true
  try {
    result.value = await diagnoseAttribution({
      gate_id: gate,
      start: range.value[0],
      end: range.value[1],
    })
    await nextTick()
    if (result.value.reconcile.batch_count > 0) {
      renderChart()
    } else {
      disposeChart()
    }
  } catch (error) {
    result.value = null
    disposeChart()
    ElMessage.error(errorMessage(error))
  } finally {
    loading.value = false
  }
}

function renderChart(): void {
  if (!result.value || !chartRef.value) {
    return
  }
  if (!chart) {
    chart = echarts.init(chartRef.value)
  }
  const reconcile = result.value.reconcile
  chart.setOption({
    tooltip: { trigger: 'axis' },
    grid: { left: 56, right: 24, top: 36, bottom: 32 },
    xAxis: { type: 'category', data: ['声明条数', '入库条数', '差异条数'] },
    yAxis: { type: 'value', minInterval: 1 },
    series: [
      {
        type: 'bar',
        barMaxWidth: 56,
        label: { show: true, position: 'top' },
        data: [
          { value: reconcile.declared_total, itemStyle: { color: '#409eff' } },
          { value: reconcile.accepted_total, itemStyle: { color: '#67c23a' } },
          { value: reconcile.diff, itemStyle: { color: reconcile.alert ? '#f56c6c' : '#e6a23c' } },
        ],
      },
    ],
  })
  chart.resize()
}

function disposeChart(): void {
  chart?.dispose()
  chart = null
}

function handleResize(): void {
  chart?.resize()
}

window.addEventListener('resize', handleResize)
onBeforeUnmount(() => {
  window.removeEventListener('resize', handleResize)
  disposeChart()
})

function lagText(value: number | null): string {
  return value === null ? '无样本' : `${value} 秒`
}

function avgLagText(value: number | null): string {
  return value === null ? '无样本' : `${value.toFixed(1)} 秒`
}
</script>

<template>
  <div class="page">
    <el-card shadow="never" class="page-card">
      <el-form class="query-form" label-width="auto" @submit.prevent>
        <el-form-item label="门点标识">
          <el-input
            v-model="gateId"
            placeholder="gate_id，例如 LIB-MAIN"
            clearable
            style="width: 220px"
            @keyup.enter="search()"
          />
        </el-form-item>
        <el-form-item label="时间窗口">
          <el-date-picker
            v-model="range"
            type="datetimerange"
            value-format="YYYY-MM-DDTHH:mm:ss"
            start-placeholder="开始时间"
            end-placeholder="结束时间"
            :clearable="false"
          />
        </el-form-item>
        <el-form-item>
          <el-button type="primary" :loading="loading" @click="search()">判定</el-button>
        </el-form-item>
      </el-form>
      <p class="muted">查询跨度上限 90 天；判定结果基于门点状态、入库时延与接入对账证据。</p>
    </el-card>

    <template v-if="result">
      <el-card shadow="never" class="page-card">
        <div class="verdict-head">
          <el-tag :type="VERDICT_TAG_TYPE[result.verdict.code] ?? 'info'" size="large">
            {{ VERDICT_TEXT[result.verdict.code] ?? result.verdict.code }}
          </el-tag>
          <span class="verdict-text">{{ result.verdict.text }}</span>
          <el-tag type="info" effect="plain" size="small">
            置信度：{{ CONFIDENCE_TEXT[result.verdict.confidence] ?? result.verdict.confidence }}
          </el-tag>
          <el-tag v-if="result.grant_id" type="warning" effect="plain" size="small">
            使用授权单 #{{ result.grant_id }}
          </el-tag>
        </div>
        <ul class="evidence-list">
          <li v-for="(item, index) in result.verdict.evidence" :key="index">{{ item }}</li>
        </ul>
      </el-card>

      <el-card shadow="never" class="page-card">
        <el-descriptions title="门点快照" :column="3" border>
          <el-descriptions-item label="门点标识">{{ result.gate.gate_id }}</el-descriptions-item>
          <el-descriptions-item label="门点名称">{{ result.gate.gate_name }}</el-descriptions-item>
          <el-descriptions-item label="所属楼栋">{{ result.gate.building_id }}</el-descriptions-item>
          <el-descriptions-item label="状态">{{ result.gate.status_text }}</el-descriptions-item>
          <el-descriptions-item label="方向模式">
            {{ result.gate.direction_mode_text }}
          </el-descriptions-item>
          <el-descriptions-item label="主设备">
            {{ result.gate.device_id ?? '未登记' }}
          </el-descriptions-item>
        </el-descriptions>

        <el-descriptions title="窗口聚合" :column="4" border style="margin-top: 20px">
          <el-descriptions-item label="通行流水">
            {{ result.window.record_count }} 条
          </el-descriptions-item>
          <el-descriptions-item label="方向冲突">
            {{ result.window.direction_conflict_count }} 条
          </el-descriptions-item>
          <el-descriptions-item label="最大入库时延">
            {{ lagText(result.window.max_ingest_lag_seconds) }}
          </el-descriptions-item>
          <el-descriptions-item label="平均入库时延">
            {{ avgLagText(result.window.avg_ingest_lag_seconds) }}
          </el-descriptions-item>
        </el-descriptions>
      </el-card>

      <el-card shadow="never" class="page-card">
        <template #header>
          <div class="reconcile-head">
            <span>接入对账</span>
            <el-tag v-if="result.reconcile.alert" type="danger" size="small">差异超阈值</el-tag>
            <el-tag v-else type="success" size="small">差异正常</el-tag>
          </div>
        </template>

        <el-descriptions v-if="result.reconcile.batch_count > 0" :column="4" border>
          <el-descriptions-item label="批次数">
            {{ result.reconcile.batch_count }}
          </el-descriptions-item>
          <el-descriptions-item label="声明条数">
            {{ result.reconcile.declared_total }}
          </el-descriptions-item>
          <el-descriptions-item label="入库条数">
            {{ result.reconcile.accepted_total }}
          </el-descriptions-item>
          <el-descriptions-item label="差异">
            {{ result.reconcile.diff }}（{{ (result.reconcile.diff_ratio * 100).toFixed(4) }}%）
          </el-descriptions-item>
        </el-descriptions>

        <div v-if="result.reconcile.batch_count > 0" ref="chartRef" class="chart-box" />
        <el-empty v-else description="窗口内无接入批次" :image-size="80" />
      </el-card>
    </template>
  </div>
</template>

<style scoped>
.verdict-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 12px;
}

.verdict-text {
  font-size: 15px;
  font-weight: 500;
}

.evidence-list {
  margin: 16px 0 0;
  padding-left: 20px;
  color: #606266;
  line-height: 1.9;
}

.reconcile-head {
  display: flex;
  align-items: center;
  gap: 12px;
}
</style>
