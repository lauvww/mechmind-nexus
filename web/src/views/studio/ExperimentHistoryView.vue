<script setup lang="ts">
/** 我的实验：进行中实验、已完成/已提交实验与历史实验记录。 */
import { computed, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import * as api from '@/api/experiments'
import type { ExperimentAttempt } from '@/api/experiments'
import ExperimentCurve from '@/components/ExperimentCurve.vue'
import { formatDateTime } from '@/utils/format'
import PageHeader from '@/components/ui/PageHeader.vue'
import EmptyState from '@/components/ui/EmptyState.vue'

const router = useRouter()
const loading = ref(false)
const attempts = ref<ExperimentAttempt[]>([])
const statusFilter = ref<'all' | 'in_progress' | 'submitted'>('all')
const detailVisible = ref(false)
const detailLoading = ref(false)
const detail = ref<Record<string, any> | null>(null)

const filtered = computed(() => {
  if (statusFilter.value === 'all') return attempts.value
  return attempts.value.filter((row) => row.status === statusFilter.value)
})
const inProgressCount = computed(() => attempts.value.filter((r) => r.status === 'in_progress').length)
const submittedCount = computed(() => attempts.value.filter((r) => r.status === 'submitted').length)

onMounted(load)
watch(statusFilter, load)

async function load(): Promise<void> {
  loading.value = true
  try {
    const params: Record<string, any> = {}
    if (statusFilter.value !== 'all') params.status = statusFilter.value
    const res = await api.listMyAttempts(params)
    attempts.value = res.attempts
  } catch {
    attempts.value = []
  } finally {
    loading.value = false
  }
}

function statusLabel(row: ExperimentAttempt): string {
  if (row.status === 'in_progress') return '进行中'
  if (row.teacher_score !== null) return '已完成'
  return '已提交 · 待评阅'
}

function statusType(row: ExperimentAttempt): 'warning' | 'success' | 'primary' {
  if (row.status === 'in_progress') return 'warning'
  if (row.teacher_score !== null) return 'success'
  return 'primary'
}

function continueAttempt(row: ExperimentAttempt): void {
  router.push({
    name: 'studio-experiment-run',
    params: { experimentId: String(row.experiment_id) },
    query: {
      attemptId: String(row.id),
      from: 'history',
      ...(row.teaching_task_id ? { taskId: String(row.teaching_task_id) } : {}),
    },
  })
}

function continueFromDetail(): void {
  if (detail.value) continueAttempt(detail.value as ExperimentAttempt)
}

function openDetail(row: ExperimentAttempt): void {
  detailVisible.value = true
  detailLoading.value = true
  detail.value = null
  void (async () => {
    try {
      detail.value = await api.getAttempt(row.id)
    } finally {
      detailLoading.value = false
    }
  })()
}

function curveData(row: Record<string, any> | null) {
  const curve = row?.result_json?.curve
  if (!curve || !Array.isArray(curve.points)) return null
  return curve
}

function paramEntries(d: Record<string, any>): Array<{ key: string; value: any }> {
  return Object.entries(d || {}).map(([key, value]) => ({ key, value }))
}

function answerText(value: any): string {
  if (value === null || value === undefined || value === '') return '（未作答）'
  return String(value)
}

function goCenter(): void {
  router.push({ name: 'studio-experiments' })
}
</script>

<template>
  <div class="mm-page history-page">
    <PageHeader
      eyebrow="三维教学"
      title="我的实验"
      subtitle="查看进行中的实验、已提交记录与教师评阅结果；历史记录按当时配置保存，不因定义更新而改变。"
    >
      <template #actions>
        <el-button @click="goCenter">返回虚拟实验目录</el-button>
      </template>
    </PageHeader>

    <div class="history-tabs">
      <button type="button" :class="{ active: statusFilter === 'all' }" @click="statusFilter = 'all'">
        全部记录 <span>{{ attempts.length }}</span>
      </button>
      <button type="button" :class="{ active: statusFilter === 'in_progress' }" @click="statusFilter = 'in_progress'">
        进行中 <span>{{ inProgressCount }}</span>
      </button>
      <button type="button" :class="{ active: statusFilter === 'submitted' }" @click="statusFilter = 'submitted'">
        已完成 / 已提交 <span>{{ submittedCount }}</span>
      </button>
    </div>

    <div v-loading="loading" class="history-list">
      <EmptyState
        v-if="!loading && !filtered.length"
        title="暂无实验记录"
        description="去虚拟实验目录选择一个实验，开始调节参数、运行机构并提交记录。"
        tone="empty"
      >
        <el-button type="primary" size="small" @click="goCenter">前往虚拟实验</el-button>
      </EmptyState>
      <div v-for="row in filtered" :key="row.id" class="attempt-card">
        <div class="attempt-main">
          <div class="attempt-badges">
            <el-tag size="small" :type="statusType(row)">{{ statusLabel(row) }}</el-tag>
            <el-tag size="small" effect="plain">记录 #{{ row.id }}</el-tag>
            <el-tag v-if="row.teaching_task_title" size="small" effect="plain" type="warning">
              教学任务：{{ row.teaching_task_title }}
            </el-tag>
          </div>
          <div class="attempt-title">{{ row.experiment_title }}</div>
          <div class="attempt-meta">
            <span>开始：{{ row.started_at ? formatDateTime(row.started_at) : '—' }}</span>
            <span>提交：{{ row.submitted_at ? formatDateTime(row.submitted_at) : '—' }}</span>
            <span>自动评分：{{ row.result_summary?.auto_score ?? '—' }}</span>
            <span v-if="row.teacher_score !== null">教师成绩：{{ row.teacher_score }}</span>
          </div>
          <div class="attempt-params">
            <span v-for="(value, key) in row.parameter_values || {}" :key="key" class="param-chip">
              {{ key }} = {{ value }}
            </span>
          </div>
        </div>
        <div class="attempt-actions">
          <el-button v-if="row.status === 'in_progress'" type="primary" size="small" @click="continueAttempt(row)">
            继续实验
          </el-button>
          <el-button size="small" @click="openDetail(row)">查看详情</el-button>
        </div>
      </div>
    </div>

    <el-drawer v-model="detailVisible" title="实验记录详情" size="760px">
      <div v-loading="detailLoading" class="detail-body">
        <template v-if="detail">
          <div class="detail-head">
            <div>
              <h3>{{ detail.experiment_title }}</h3>
              <div class="attempt-meta">
                <span>记录 #{{ detail.id }}</span>
                <span>状态：{{ detail.status === 'submitted' ? '已提交' : '进行中' }}</span>
                <span v-if="detail.status === 'in_progress'">
                  <el-button link type="primary" size="small" @click="continueFromDetail">继续实验</el-button>
                </span>
              </div>
            </div>
            <div class="detail-scores">
              <div class="score-box">
                <span>客观题自动评分</span>
                <b>{{ detail.score ?? '—' }}</b>
              </div>
              <div class="score-box teacher">
                <span>教师最终成绩</span>
                <b>{{ detail.teacher_score ?? '—' }}</b>
              </div>
            </div>
          </div>
          <el-alert
            v-if="detail.teacher_feedback"
            type="success"
            :closable="false"
            :title="`教师评语：${detail.teacher_feedback}`"
            style="margin-bottom: 12px"
          />

          <h4 class="detail-section">参数快照</h4>
          <div class="kv-grid">
            <div v-for="entry in paramEntries(detail.parameter_values)" :key="entry.key" class="kv">
              <span>{{ entry.key }}</span><b>{{ entry.value }}</b>
            </div>
          </div>

          <template v-if="curveData(detail)">
            <h4 class="detail-section">实验曲线（{{ curveData(detail).yLabel }} — {{ curveData(detail).xLabel }}）</h4>
            <ExperimentCurve
              :points="curveData(detail).points"
              :x-label="curveData(detail).xLabel"
              :y-label="curveData(detail).yLabel"
              :x-unit="curveData(detail).xUnit"
              :y-unit="curveData(detail).yUnit"
              :failed="curveData(detail).failed"
              :source="curveData(detail).source"
              :height="210"
            />
          </template>

          <h4 class="detail-section">实验预测</h4>
          <div v-if="!Object.keys(detail.prediction_answers || {}).length" class="empty-line">未填写</div>
          <div v-for="(value, key) in detail.prediction_answers || {}" :key="key" class="answer-row">
            <span class="answer-key">{{ key }}</span>
            <span>{{ answerText(value) }}</span>
          </div>

          <h4 class="detail-section">观察记录（{{ detail.observation_data?.entries?.length ?? 0 }} 条）</h4>
          <div v-if="!detail.observation_data?.entries?.length" class="empty-line">未保存观察记录</div>
          <div v-for="entry in detail.observation_data?.entries || []" :key="entry.index" class="obs-entry">
            <div><b>{{ entry.label || `观察 ${entry.index}` }}</b> · {{ entry.note }}</div>
            <div class="obs-meta">
              <span v-if="entry.angle !== null && entry.angle !== undefined">角度 {{ entry.angle }}°</span>
              <span v-for="(v, k) in entry.outputs || {}" :key="k">{{ k }}: {{ v }}</span>
            </div>
          </div>

          <h4 class="detail-section">实验分析</h4>
          <div v-if="!Object.keys(detail.analysis_answers || {}).length" class="empty-line">未填写</div>
          <div v-for="(value, key) in detail.analysis_answers || {}" :key="key" class="answer-row">
            <span class="answer-key">{{ key }}</span>
            <span>{{ answerText(value) }}</span>
          </div>

          <template v-if="detail.score_detail?.items?.length">
            <h4 class="detail-section">客观题自动比对明细</h4>
            <el-table :data="detail.score_detail.items" size="small" border>
              <el-table-column label="问题" prop="key" width="170" />
              <el-table-column label="作答" prop="given" width="120" />
              <el-table-column label="结果" width="90">
                <template #default="{ row }">
                  <el-tag v-if="row.correct === true" size="small" type="success">正确</el-tag>
                  <el-tag v-else-if="row.correct === false" size="small" type="danger">错误</el-tag>
                  <el-tag v-else size="small" type="info">教师评阅</el-tag>
                </template>
              </el-table-column>
              <el-table-column label="说明" prop="feedback" />
            </el-table>
          </template>
        </template>
      </div>
    </el-drawer>
  </div>
</template>

<style scoped>
.history-page {
  max-width: 1240px;
}

.history-tabs {
  display: flex;
  gap: 6px;
  margin-bottom: 12px;
}
.history-tabs button {
  border: 1px solid var(--mm-border);
  background: var(--mm-surface);
  padding: 6px 14px;
  border-radius: 999px;
  font-size: 12.5px;
  color: var(--mm-text-secondary);
  cursor: pointer;
}
.history-tabs button.active {
  background: var(--mm-primary);
  border-color: var(--mm-primary);
  color: var(--mm-surface);
}
.history-tabs span {
  opacity: 0.8;
  margin-left: 2px;
}
.history-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-height: 180px;
}
.attempt-card {
  display: flex;
  justify-content: space-between;
  gap: 16px;
  background: var(--mm-surface);
  border: 1px solid var(--mm-border);
  border-radius: 10px;
  padding: 14px 16px;
}
.attempt-badges {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 6px;
}
.attempt-title {
  font-size: 15px;
  font-weight: 700;
  color: var(--mm-text);
  margin-bottom: 4px;
}
.attempt-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 14px;
  font-size: 12px;
  color: var(--mm-text-muted);
}
.attempt-params {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 6px;
  margin-top: 8px;
}
.param-chip {
  font-size: 11px;
  padding: 2px 7px;
  border-radius: 5px;
  background: var(--mm-surface-subtle);
  color: var(--mm-text-secondary);
}
.attempt-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}
.detail-body {
  padding: 0 4px 24px;
}
.detail-head {
  display: flex;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 12px;
}
.detail-head h3 {
  margin: 0 0 6px;
}
.detail-scores {
  display: flex;
  gap: 8px;
}
.score-box {
  border: 1px solid var(--mm-info-border);
  background: var(--mm-primary-soft);
  border-radius: 8px;
  padding: 6px 12px;
  text-align: center;
  min-width: 110px;
}
.score-box.teacher {
  border-color: var(--mm-success-border);
  background: var(--mm-success-bg);
}
.score-box span {
  display: block;
  font-size: 10.5px;
  color: var(--mm-text-muted);
}
.score-box b {
  font-size: 18px;
  color: var(--mm-text);
}
.detail-section {
  margin: 16px 0 6px;
  font-size: 13px;
  color: var(--mm-text);
  border-left: 3px solid var(--mm-primary);
  padding-left: 8px;
}
.kv-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(160px, 1fr));
  gap: 6px;
}
.kv {
  background: var(--mm-surface-subtle);
  border: 1px solid var(--mm-border);
  border-radius: 6px;
  padding: 5px 8px;
  display: flex;
  flex-direction: column;
  font-size: 11.5px;
}
.kv span {
  color: var(--mm-text-muted);
}
.kv b {
  color: var(--mm-text);
}
.answer-row {
  display: flex;
  gap: 10px;
  font-size: 12.5px;
  padding: 5px 0;
  border-bottom: 1px dashed var(--mm-border);
}
.answer-key {
  min-width: 160px;
  color: var(--mm-text-muted);
  font-family: ui-monospace, monospace;
  font-size: 11.5px;
}
.empty-line {
  font-size: 12px;
  color: var(--mm-text-muted);
  padding: 4px 0;
}
.obs-entry {
  border: 1px solid var(--mm-border);
  border-radius: 6px;
  padding: 6px 8px;
  margin-bottom: 6px;
  font-size: 12.5px;
  background: var(--mm-surface-subtle);
}
.obs-meta {
  display: flex;
  gap: 4px 10px;
  flex-wrap: wrap;
  margin-top: 3px;
  font-size: 11px;
  color: var(--mm-text-muted);
}
</style>
