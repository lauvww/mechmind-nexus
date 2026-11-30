<script setup lang="ts">
/** 归档路径不会自动换到新路径，界面上要能看出它已归档 */
function pathStatusLabel(status: string): string {
  if (status === 'completed') return '已完成'
  if (status === 'archived') return '已归档'
  return '进行中'
}

/**
 * 学习路径：生成、查看当前路径、逐步完成。
 *
 * 界面刻意展示"为什么这样排"（rationale）与每步的预计时长，
 * 让路径不是黑盒——这也是 A3 对"可解释"的隐性要求。
 */
import { computed, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import * as mech from '@/api/mechmind'
import { useCourseStore } from '@/stores/course'
import type { LearningPath, LearningPathStep } from '@/api/types'

const route = useRoute()
const router = useRouter()
const store = useCourseStore()
const courseUuid = computed(() => String(route.params.courseUuid))

function backToCourse(): void {
  router.push({ name: 'course-detail', params: { courseUuid: courseUuid.value } })
}

const path = ref<LearningPath | null>(null)
const loading = ref(false)
const generating = ref(false)
const goal = ref('')
const reason = ref('')

onMounted(async () => {
  await store.loadCourse(courseUuid.value)
  await load()
})

async function load(): Promise<void> {
  loading.value = true
  try {
    const result = await mech.currentPath(courseUuid.value)
    path.value = result.path
  } finally {
    loading.value = false
  }
}

async function generate(): Promise<void> {
  generating.value = true
  reason.value = ''
  try {
    const result = await mech.generatePath(courseUuid.value, goal.value)
    if (result.reason) {
      reason.value = readableReason(result.reason)
      ElMessage.warning(reason.value)
    } else {
      ElMessage.success('学习路径已生成')
    }
    await load()
  } finally {
    generating.value = false
  }
}

async function complete(step: LearningPathStep): Promise<void> {
  await mech.completeStep(step.id)
  ElMessage.success('已标记完成')
  await load()
}

const progress = computed(() => {
  if (!path.value || !path.value.total_steps) return 0
  return Math.round((path.value.completed_steps / path.value.total_steps) * 100)
})

const ACTION_LABEL: Record<string, string> = {
  learn: '学习',
  practice: '练习',
  review: '复习',
  assess: '测评',
}
const ACTION_TYPE: Record<string, string> = {
  learn: 'primary',
  practice: 'success',
  review: 'warning',
  assess: 'danger',
}

/** 失败原因里不展示模型、检索等实现细节。 */
function readableReason(text: string): string {
  if (/LLM|模型|知识库|检索|画像|降级|规则|索引/i.test(text)) {
    return '暂时无法生成个性化路径，请稍后重试，或先补充学习情况。'
  }
  return text
}
</script>

<template>
  <div class="mm-page">
    <div class="mm-page-title">
      <div class="title-row">
        <h2>学习路径</h2>
        <span class="mm-muted sub-inline">根据你的学习情况和知识点掌握程度安排学习顺序</span>
        <el-button text size="small" class="back-link" @click="backToCourse">← 返回课程</el-button>
      </div>
    </div>

    <el-card shadow="never" class="block">
      <div class="gen-row">
        <el-input v-model="goal" placeholder="本次目标（可选），例如：两周内掌握机械臂结构" clearable />
        <el-button type="primary" :loading="generating" @click="generate">生成路径</el-button>
      </div>
      <el-alert
        v-if="reason"
        type="warning"
        :closable="false"
        show-icon
        :title="reason"
        class="reason"
      />
    </el-card>

    <el-skeleton v-if="loading && !path" :rows="4" animated />

    <el-empty v-else-if="!path" description="还没有学习路径，先生成一条">
      <el-button type="primary" :loading="generating" @click="generate">立即生成</el-button>
    </el-empty>

    <template v-else>
      <el-card shadow="never" class="block">
        <div class="path-head">
          <div>
            <div class="path-goal">{{ path.goal || '个性化学习路径' }}</div>
            <div class="mm-muted rationale">{{ path.rationale }}</div>
          </div>
          <div class="progress">
            <el-progress type="circle" :percentage="progress" :width="72" />
          </div>
        </div>
        <div class="tags">
          <el-tag size="small" effect="plain">{{ pathStatusLabel(path.status) }}</el-tag>
          <span class="mm-muted">共 {{ path.total_steps }} 步，已完成 {{ path.completed_steps }} 步</span>
        </div>
      </el-card>

      <div class="steps">
        <div
          v-for="step in path.steps"
          :key="step.id"
          class="step"
          :class="{ done: step.status === 'completed' }"
        >
          <div class="step-index">{{ step.order_index }}</div>
          <div class="step-body">
            <div class="step-head">
              <el-tag size="small" :type="(ACTION_TYPE[step.action] as any) ?? 'info'" effect="plain">
                {{ ACTION_LABEL[step.action] ?? step.action }}
              </el-tag>
              <span class="step-title">{{ step.kp_code }} {{ step.kp_title }}</span>
              <span class="mm-muted">{{ step.est_minutes }} 分钟</span>
            </div>
            <div v-if="step.reason" class="mm-muted step-reason">{{ step.reason }}</div>
          </div>
          <div class="step-action">
            <el-tag v-if="step.status === 'completed'" type="success" size="small" effect="plain">已完成</el-tag>
            <el-button v-else size="small" @click="complete(step)">标记完成</el-button>
          </div>
        </div>
      </div>
    </template>
  </div>
</template>

<style scoped>
.title-row {
  display: flex;
  align-items: baseline;
  gap: 10px;
  flex-wrap: wrap;
}

.sub-inline {
  font-size: 12.5px;
}

.back-link {
  margin-left: 2px;
}

.block {
  margin-bottom: 16px;
  border-radius: var(--mm-radius);
}

.gen-row {
  display: flex;
  gap: 10px;
}

.reason {
  margin-top: 10px;
}

.path-head {
  display: flex;
  justify-content: space-between;
  gap: 16px;
}

.path-goal {
  font-size: 16px;
  font-weight: 600;
}

.rationale {
  font-size: 13px;
  margin-top: 4px;
}

.tags {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 10px;
  flex-wrap: wrap;
}

.steps {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.step {
  display: flex;
  align-items: center;
  gap: 14px;
  background: #fff;
  border: 1px solid var(--mm-border);
  border-radius: var(--mm-radius);
  padding: 14px 16px;
}

.step.done {
  opacity: 0.65;
  background: #fafbfc;
}

.step-index {
  flex: 0 0 32px;
  height: 32px;
  border-radius: 50%;
  background: #eef2ff;
  color: #3730a3;
  display: flex;
  align-items: center;
  justify-content: center;
  font-weight: 600;
}

.step-body {
  flex: 1;
}

.step-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.step-title {
  font-weight: 500;
}

.step-reason {
  font-size: 12px;
  margin-top: 4px;
}

.step-action {
  flex: 0 0 auto;
}
</style>
