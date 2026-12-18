<script setup lang="ts">
/** 学习路径：有序步骤与当前步骤突出；任务完成以真实接口为准。 */
import { computed, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import * as mech from '@/api/mechmind'
import PageHeader from '@/components/ui/PageHeader.vue'
import EmptyState from '@/components/ui/EmptyState.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import StatusBadge from '@/components/ui/StatusBadge.vue'
import type { LearningPath, LearningPathStep } from '@/api/types'

const route = useRoute()
const router = useRouter()
const courseUuid = computed(() => String(route.params.courseUuid))

const path = ref<LearningPath | null>(null)
const loading = ref(false)
const loadError = ref('')
const generating = ref(false)
const goal = ref('')
const reason = ref('')
const stepLoading = ref<number | null>(null)

const ACTION_LABEL: Record<string, string> = {
  learn: '学习',
  practice: '练习',
  review: '复习',
  assess: '测评',
}
const ACTION_TONE: Record<string, 'primary' | 'success' | 'warning' | 'info'> = {
  learn: 'primary',
  practice: 'success',
  review: 'warning',
  assess: 'info',
}

onMounted(load)

async function load(): Promise<void> {
  loading.value = true
  loadError.value = ''
  try {
    const result = await mech.currentPath(courseUuid.value)
    path.value = result.path
  } catch (error) {
    loadError.value = (error as Error).message || '学习路径暂时无法加载。'
  } finally {
    loading.value = false
  }
}

function readableReason(text: string): string {
  if (/LLM|模型|知识库|检索|画像|降级|规则|索引/i.test(text)) {
    return '暂时无法生成个性化路径，请稍后重试，或先补充学习情况。'
  }
  return text
}

async function generate(): Promise<void> {
  generating.value = true
  reason.value = ''
  try {
    const result = await mech.generatePath(courseUuid.value, goal.value)
    if (result.reason) {
      reason.value = readableReason(result.reason)
      ElMessage.warning(reason.value)
    }
    await load()
  } catch (error) {
    reason.value = (error as Error).message || '路径暂时无法生成，请稍后重试。'
  } finally {
    generating.value = false
  }
}

async function complete(step: LearningPathStep): Promise<void> {
  stepLoading.value = step.id
  try {
    await mech.completeStep(step.id)
    await load()
  } catch (error) {
    ElMessage.error((error as Error).message || '标记完成失败，请稍后重试。')
  } finally {
    stepLoading.value = null
  }
}

function pathStatusLabel(status: string): string {
  if (status === 'completed') return '已完成'
  if (status === 'archived') return '已归档'
  return '进行中'
}

const progress = computed(() => {
  if (!path.value || !path.value.total_steps) return 0
  return Math.round((path.value.completed_steps / path.value.total_steps) * 100)
})

const currentStep = computed(() => path.value?.steps.find((step) => step.status !== 'completed') ?? null)

function goBack(): void {
  void router.push({ name: 'learn-course', params: { courseUuid: courseUuid.value } })
}

function openStep(step: LearningPathStep): void {
  void router.push({
    name: 'learn-chapter',
    params: { courseUuid: courseUuid.value, kpId: String(step.kp_id) },
  })
}
</script>

<template>
  <div class="mm-page path-page">
    <PageHeader
      eyebrow="学习路径"
      title="学习路径"
      subtitle="根据当前学习进度与掌握情况安排章节顺序；完成状态由学习记录决定。"
    >
      <template #actions>
        <el-button @click="goBack">← 返回课程</el-button>
      </template>
    </PageHeader>

    <section class="path-goal-card">
      <div class="goal-input-row">
        <el-input
          v-model="goal"
          placeholder="本次目标（可选），例如：两周内掌握连杆机构分析"
          clearable
          @keyup.enter="generate"
        />
        <el-button type="primary" :loading="generating" @click="generate">生成路径</el-button>
      </div>
      <p class="mm-muted goal-hint">重新生成不会删除学习记录；已有路径会按最新接口结果展示。</p>
      <div v-if="reason" class="inline-warning" role="alert">{{ reason }}</div>
    </section>

    <ErrorState
      v-if="loadError && !path"
      title="学习路径暂时无法加载"
      :message="loadError"
      @retry="load"
    />

    <div v-else-if="loading && !path" class="path-skeleton">
      <el-skeleton :rows="5" animated />
    </div>

    <EmptyState
      v-else-if="!path"
      title="还没有学习路径"
      description="生成一条按章节组织的学习顺序，为你标出当前要完成的步骤。"
      tone="empty"
    >
      <el-button type="primary" :loading="generating" @click="generate">立即生成</el-button>
    </EmptyState>

    <template v-else>
      <section class="path-summary">
        <div class="summary-main">
          <div class="summary-heading">
            <h2>{{ path.goal || '个性化学习路径' }}</h2>
            <StatusBadge
              :label="pathStatusLabel(path.status)"
              :tone="path.status === 'completed' ? 'success' : 'primary'"
              size="small"
            />
            <StatusBadge v-if="path.degraded" label="基础规则排序" tone="warning" size="small" />
          </div>
          <p v-if="path.rationale" class="summary-rationale">{{ path.rationale }}</p>
        </div>
        <div class="summary-progress">
          <div class="progress-top">
            <span>已完成</span>
            <b class="mm-num">{{ path.completed_steps }} / {{ path.total_steps }} 步</b>
          </div>
          <div
            class="progress-track"
            role="progressbar"
            :aria-valuenow="progress"
            aria-valuemin="0"
            aria-valuemax="100"
            :aria-label="`路径完成 ${progress}%`"
          >
            <div class="progress-fill" :style="{ width: `${progress}%` }" />
          </div>
          <div class="mm-muted progress-sub">{{ progress }}%</div>
        </div>
      </section>

      <section class="steps" aria-label="学习步骤">
        <article
          v-for="step in path.steps"
          :key="step.id"
          class="step-row"
          :class="{
            done: step.status === 'completed',
            current: currentStep?.id === step.id,
          }"
        >
          <div class="step-index mm-mono">{{ String(step.order_index).padStart(2, '0') }}</div>
          <div class="step-body">
            <div class="step-title-row">
              <StatusBadge
                :label="ACTION_LABEL[step.action] ?? step.action"
                :tone="ACTION_TONE[step.action] ?? 'info'"
                size="small"
              />
              <button type="button" class="step-title" @click="openStep(step)">
                {{ step.kp_title }}
              </button>
              <span class="mm-muted step-time">{{ step.est_minutes }} 分钟</span>
              <span v-if="currentStep?.id === step.id" class="current-tag">当前步骤</span>
            </div>
            <p v-if="step.reason" class="step-reason">{{ step.reason }}</p>
            <div class="step-meta">
              <span class="mm-muted">{{ step.kp_code }}</span>
              <StatusBadge
                :label="step.status === 'completed' ? '已完成' : '待完成'"
                :tone="step.status === 'completed' ? 'success' : 'neutral'"
                size="small"
              />
            </div>
          </div>
          <div class="step-actions">
            <el-button size="small" @click="openStep(step)">进入章节</el-button>
            <el-button
              v-if="step.status !== 'completed'"
              size="small"
              type="primary"
              plain
              :loading="stepLoading === step.id"
              @click="complete(step)"
            >
              标记完成
            </el-button>
          </div>
        </article>
      </section>
    </template>
  </div>
</template>

<style scoped>
.path-goal-card,
.path-summary {
  background: var(--mm-surface);
  border: 1px solid var(--mm-border);
  border-radius: var(--mm-radius-panel);
  padding: 16px 18px;
  margin-bottom: 16px;
}

.goal-input-row {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

.goal-input-row .el-input {
  flex: 1;
  min-width: 240px;
}

.goal-hint {
  margin: 8px 0 0;
  font-size: 12px;
}

.inline-warning {
  margin-top: 10px;
  padding: 8px 10px;
  border-radius: 6px;
  border: 1px solid var(--mm-warning-border);
  background: var(--mm-warning-bg);
  color: var(--mm-warning);
  font-size: 12.5px;
}

.path-summary {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 24px;
  flex-wrap: wrap;
}

.summary-main {
  flex: 1;
  min-width: 220px;
}

.summary-heading {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.summary-heading h2 {
  margin: 0;
  font-size: 16px;
  font-weight: 600;
}

.summary-rationale {
  margin: 6px 0 0;
  color: var(--mm-text-secondary);
  font-size: 13px;
  line-height: 1.65;
}

.summary-progress {
  width: 240px;
  flex: none;
}

.progress-top {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  font-size: 12.5px;
  color: var(--mm-text-secondary);
  margin-bottom: 6px;
}

.progress-top b {
  color: var(--mm-text);
}

.progress-track {
  height: 7px;
  background: var(--mm-surface-subtle);
  border-radius: 4px;
  overflow: hidden;
}

.progress-fill {
  height: 100%;
  background: var(--mm-primary);
  border-radius: 4px;
}

.progress-sub {
  margin-top: 4px;
  font-size: 11.5px;
  text-align: right;
}

.steps {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.step-row {
  display: flex;
  align-items: flex-start;
  gap: 14px;
  padding: 14px 16px;
  background: var(--mm-surface);
  border: 1px solid var(--mm-border);
  border-radius: var(--mm-radius-panel);
}

.step-row.current {
  border-color: var(--mm-selected-border);
  box-shadow: inset 3px 0 0 var(--mm-primary);
}

.step-row.done {
  background: var(--mm-hover-bg);
}

.step-index {
  flex: none;
  width: 30px;
  color: var(--mm-text-muted);
  font-size: 12.5px;
  font-weight: 600;
  padding-top: 2px;
}

.step-body {
  flex: 1;
  min-width: 0;
}

.step-title-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.step-title {
  border: none;
  background: transparent;
  padding: 0;
  font-size: 14px;
  font-weight: 600;
  color: var(--mm-text);
  cursor: pointer;
  text-align: left;
}

.step-title:hover {
  color: var(--mm-primary);
  text-decoration: underline;
}

.step-time {
  font-size: 12px;
}

.current-tag {
  font-size: 11.5px;
  font-weight: 600;
  color: var(--mm-primary);
}

.step-reason {
  margin: 5px 0 0;
  color: var(--mm-text-secondary);
  font-size: 12.5px;
  line-height: 1.6;
}

.step-meta {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 6px;
  font-size: 12px;
}

.step-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  flex: none;
}

.path-skeleton {
  padding: 20px;
  background: var(--mm-surface);
  border: 1px solid var(--mm-border);
  border-radius: var(--mm-radius-panel);
}

@media (max-width: 760px) {
  .step-row {
    flex-wrap: wrap;
  }
  .step-actions {
    margin-left: 44px;
  }
  .summary-progress {
    width: 100%;
  }
}
</style>
