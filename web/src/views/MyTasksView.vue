<script setup lang="ts">
/**
 * 学生「我的任务」中心：只展示自己实际加入教学班的任务。
 * 三类任务分别进入章节学习 / 测验作答 / 工程作业提交页面。
 */
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import { ElMessage } from 'element-plus'
import * as api from '@/api/teaching'
import * as mech from '@/api/mechmind'
import QuizQuestionInput from '@/components/QuizQuestionInput.vue'
import PageHeader from '@/components/ui/PageHeader.vue'
import EmptyState from '@/components/ui/EmptyState.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import StatusBadge from '@/components/ui/StatusBadge.vue'
import { formatDateTime } from '@/utils/format'
import {
  QUESTION_TYPE_LABELS,
  STUDENT_TASK_STATUS_LABELS,
  TASK_TYPE_LABELS,
  percent,
  statusTagType,
  taskTypeLabel,
  fromLocalInput,
} from '@/utils/teaching'
import type { StudentTask, Submission } from '@/api/teaching'

const auth = useAuthStore()
const route = useRoute()
const router = useRouter()
const isStudent = computed(() => auth.user?.role === 'student')
const taskId = computed<number | null>(() => {
  if (route.name !== 'learn-task-detail') return null
  const id = Number(route.params.taskId)
  return Number.isInteger(id) && id > 0 ? id : null
})

const activeStatus = ref('all')
const tasks = ref<StudentTask[]>([])
const loading = ref(false)
const joining = ref(false)
const joinDialog = ref(false)
const joinCode = ref('')

const detailVisible = ref(false)
const detailTask = ref<StudentTask | null>(null)
const detailLoading = ref(false)
const actionLoading = ref(false)

// 测验作答
const quizAnswers = reactive<Record<number, string>>({})
const quizResult = ref<Record<string, any> | null>(null)

// 作业提交
const assignmentText = ref('')
const attachmentRefs = ref<string[]>([])
const uploading = ref(false)
const fileInput = ref<HTMLInputElement | null>(null)

const STATUS_TABS = [
  { label: '全部任务', value: 'all' },
  { label: '待完成', value: 'pending' },
  { label: '进行中', value: 'in_progress' },
  { label: '待批改', value: 'submitted' },
  { label: '已完成', value: 'completed' },
]

const detailError = ref('')

onMounted(loadInitial)
watch(taskId, () => void loadInitial())

async function loadInitial(): Promise<void> {
  if (!isStudent.value) return
  if (taskId.value) await loadTask(taskId.value)
  else await loadTasks()
}

async function loadTasks(): Promise<void> {
  loading.value = true
  try {
    tasks.value = await api.listMyTasks({
      status: activeStatus.value === 'all' ? undefined : activeStatus.value,
    })
  } catch {
    tasks.value = []
  } finally {
    loading.value = false
  }
}

function openJoin(): void {
  joinCode.value = ''
  joinDialog.value = true
}

async function submitJoin(): Promise<void> {
  if (!joinCode.value.trim()) {
    ElMessage.warning('请输入教学班邀请码')
    return
  }
  joining.value = true
  try {
    const offering = await api.joinOffering(joinCode.value.trim())
    ElMessage.success(`已加入教学班：${offering.name}`)
    joinDialog.value = false
    await loadTasks()
  } catch {
    // 拦截器已提示
  } finally {
    joining.value = false
  }
}

function openTask(task: StudentTask): void {
  void router.push({ name: 'learn-task-detail', params: { taskId: String(task.id) } })
}

async function loadTask(id: number): Promise<void> {
  detailLoading.value = true
  detailError.value = ''
  detailTask.value = null
  quizResult.value = null
  assignmentText.value = ''
  attachmentRefs.value = []
  Object.keys(quizAnswers).forEach((key) => delete quizAnswers[Number(key)])
  try {
    const detail = await api.getMyTask(id)
    detailTask.value = detail
    // 进入任务时开始任务（未到开始时间/已截止由后端拒绝，不打断查看）
    if (detail.student_status === 'pending' && detail.status === 'published') {
      try {
        const started = await api.startMyTask(detail.id)
        detailTask.value = {
          ...detail,
          ...started,
          questions: detail.questions,
          submissions: detail.submissions,
          rubric_json: detail.rubric_json,
        }
      } catch {
        // 未到开始时间或已截止：保持只读查看
      }
    }
  } catch (error) {
    detailError.value = (error as Error).message || '任务详情暂时无法加载。'
  } finally {
    detailLoading.value = false
  }
}

function backToList(): void {
  void router.push({ name: 'learn-tasks' })
}

function reloadCurrent(): void {
  if (taskId.value) void loadTask(taskId.value)
}

async function loadTasksQuiet(): Promise<void> {
  try {
    tasks.value = await api.listMyTasks({
      status: activeStatus.value === 'all' ? undefined : activeStatus.value,
    })
  } catch {
    // 保留当前列表
  }
}

function reloadDetail(): void {
  if (detailTask.value) {
    void refreshDetail(detailTask.value.id)
  }
}

async function refreshDetail(taskId: number): Promise<void> {
  try {
    detailTask.value = await api.getMyTask(taskId)
    await loadTasksQuiet()
  } catch {
    // ignore
  }
}

function enterExperiment(): void {
  const task = detailTask.value
  if (!task || task.task_type !== 'experiment' || !task.experiment_id) return
  router.push({
    name: 'studio-experiment-run',
    params: { experimentId: String(task.experiment_id) },
    query: { taskId: String(task.id), from: 'task' },
  })
}

function goChapter(): void {
  if (!detailTask.value?.knowledge_point_id || !detailTask.value.course_uuid) return
  router.push({
    name: 'learn-chapter',
    params: {
      courseUuid: detailTask.value.course_uuid,
      kpId: String(detailTask.value.knowledge_point_id),
    },
  })
}

async function completeChapter(): Promise<void> {
  if (!detailTask.value) return
  actionLoading.value = true
  try {
    const updated = await api.completeMyTask(detailTask.value.id)
    detailTask.value = { ...detailTask.value, ...updated }
    ElMessage.success('章节学习任务已完成')
    await loadTasksQuiet()
  } finally {
    actionLoading.value = false
  }
}

async function submitQuiz(): Promise<void> {
  const task = detailTask.value
  if (!task || !task.questions?.length) return
  const missing = task.questions.filter((item) => !(quizAnswers[item.quiz_item_id] ?? '').trim())
  if (missing.length) {
    ElMessage.warning(`还有 ${missing.length} 题未作答，已定位到第一道未答题。`)
    document.getElementById(`task-q-${missing[0].quiz_item_id}`)?.scrollIntoView({ behavior: 'smooth', block: 'center' })
    return
  }
  actionLoading.value = true
  try {
    const result = await mech.submitAttempt({
      course_uuid: task.course_uuid,
      task_id: task.id,
      answers: task.questions.map((item) => ({
        quiz_item_id: item.quiz_item_id,
        answer: quizAnswers[item.quiz_item_id] ?? '',
      })),
    })
    quizResult.value = result
    ElMessage.success('测验已提交并完成批改，错题已自动归档到错题本')
    await refreshDetail(task.id)
  } finally {
    actionLoading.value = false
  }
}

function triggerUpload(): void {
  fileInput.value?.click()
}

async function onFilesPicked(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement
  const files = Array.from(input.files ?? [])
  input.value = ''
  if (!files.length) return
  uploading.value = true
  try {
    for (const file of files) {
      const uploaded = await mech.uploadMedia(file)
      attachmentRefs.value.push(uploaded.media_uuid)
    }
    ElMessage.success('附件已上传')
  } catch {
    // 拦截器已提示
  } finally {
    uploading.value = false
  }
}

function removeAttachment(index: number): void {
  attachmentRefs.value.splice(index, 1)
}

async function submitAssignment(): Promise<void> {
  if (!detailTask.value) return
  if (!assignmentText.value.trim() && !attachmentRefs.value.length) {
    ElMessage.warning('请填写文字答案或上传附件')
    return
  }
  actionLoading.value = true
  try {
    await api.submitAssignmentTask(detailTask.value.id, {
      answer_text: assignmentText.value.trim(),
      attachment_refs: attachmentRefs.value,
    })
    ElMessage.success('作业已提交，等待教师批改')
    assignmentText.value = ''
    attachmentRefs.value = []
    await refreshDetail(detailTask.value.id)
  } finally {
    actionLoading.value = false
  }
}

const canSubmitAssignment = computed(() => {
  const task = detailTask.value
  if (!task || task.task_type !== 'assignment') return false
  if (task.status !== 'published') return false
  if (task.overdue) return false
  if (task.start_at && new Date(task.start_at).getTime() > Date.now()) return false
  if (task.submission_count > 0 && !task.allow_resubmission) return false
  if (task.max_attempts > 0 && task.submission_count >= task.max_attempts) return false
  return true
})

const canAttemptQuiz = computed(() => {
  const task = detailTask.value
  if (!task || task.task_type !== 'quiz') return false
  if (task.status !== 'published') return false
  if (task.overdue) return false
  if (task.start_at && new Date(task.start_at).getTime() > Date.now()) return false
  if (task.max_attempts > 0 && task.submission_count >= task.max_attempts) return false
  return true
})

const canCompleteChapter = computed(() => {
  const task = detailTask.value
  if (!task || task.task_type !== 'chapter') return false
  if (task.student_status === 'completed') return false
  if (task.status !== 'published') return false
  if (task.overdue) return false
  if (task.start_at && new Date(task.start_at).getTime() > Date.now()) return false
  return true
})

function quizDetailFor(quizItemId: number): Record<string, any> | undefined {
  const details = (quizResult.value?.details ?? []) as Array<Record<string, any>>
  return details.find((row) => row.quiz_item_id === quizItemId)
}

const latestSubmission = computed<Submission | null>(() => detailTask.value?.submissions?.[0] ?? null)

const assignmentUnavailableReason = computed(() => {
  const task = detailTask.value
  if (!task || task.task_type !== 'assignment' || canSubmitAssignment.value) return ''
  if (task.status !== 'published') return '任务已关闭或未发布，不能提交'
  if (task.overdue) return '已超过截止时间，不能提交'
  if (task.start_at && new Date(task.start_at).getTime() > Date.now()) return '任务尚未开始'
  if (task.max_attempts > 0 && task.submission_count >= task.max_attempts) return '已达到最大提交次数'
  if (task.submission_count > 0 && !task.allow_resubmission) return '该作业不允许重复提交'
  return ''
})
</script>

<template>
  <div v-if="!isStudent" class="mm-page">
    <PageHeader
      eyebrow="学习"
      title="我的任务"
      subtitle="教学任务按学生账号显示当前加入教学班的任务。"
    />
    <EmptyState
      title="当前账号不是学生"
      description="教师与管理员请在「教学工作台」查看和管理教学班任务。"
      tone="select"
    >
      <el-button type="primary" @click="router.push({ name: auth.isTeacher ? 'teach' : 'learn-courses' })">
        {{ auth.isTeacher ? '前往教学工作台' : '前往课程目录' }}
      </el-button>
    </EmptyState>
  </div>
  <template v-else-if="!taskId">
  <div class="mm-page">
    <PageHeader
      eyebrow="学习"
      title="我的任务"
      subtitle="来自你已加入教学班的章节学习、测验、工程作业与虚拟实验；只显示当前账号的任务。"
    >
      <template #actions>
        <el-button type="primary" plain @click="openJoin">使用邀请码加入教学班</el-button>
      </template>
    </PageHeader>

    <div class="tabs-card panel-section">
      <el-radio-group v-model="activeStatus" @change="loadTasks">
        <el-radio-button v-for="tab in STATUS_TABS" :key="tab.value" :value="tab.value">
          {{ tab.label }}
        </el-radio-button>
      </el-radio-group>
      <span class="task-count">{{ tasks.length }} 项</span>
    </div>

    <div v-loading="loading">
      <EmptyState
        v-if="!tasks.length && !loading"
        title="当前分类下没有教学任务"
        description="可通过邀请码加入教学班；加入后老师发布的任务会显示在这里。"
        tone="empty"
      />
      <div v-else class="task-grid">
        <div v-for="task in tasks" :key="task.id" class="task-card" @click="openTask(task)">
          <div class="task-head">
            <el-tag size="small" effect="plain" :type="task.task_type === 'chapter' ? 'success' : task.task_type === 'quiz' ? 'warning' : 'primary'">
              {{ TASK_TYPE_LABELS[task.task_type] ?? task.task_type }}
            </el-tag>
            <el-tag size="small" :type="statusTagType(task.student_status)" effect="plain">
              {{ STUDENT_TASK_STATUS_LABELS[task.student_status] ?? task.student_status }}
            </el-tag>
            <el-tag v-if="task.overdue" size="small" type="danger" effect="plain">已逾期</el-tag>
          </div>
          <div class="task-title">{{ task.title }}</div>
          <div class="task-meta">
            <div><span class="mm-muted">课程：</span>{{ task.course_name }}</div>
            <div><span class="mm-muted">教学班：</span>{{ task.offering_name }}</div>
            <div>
              <span class="mm-muted">任课教师：</span>{{ task.teacher_names.join('、') || '—' }}
            </div>
            <div>
              <span class="mm-muted">截止时间：</span>{{ formatDateTime(task.due_at) }}
            </div>
          </div>
          <div v-if="task.final_score !== undefined && task.final_score !== null" class="task-score">
            成绩：{{ task.final_score }} / {{ task.total_points }}
          </div>
          <div class="task-foot">
            <span v-if="task.knowledge_point_title" class="mm-muted small">
              知识点：{{ task.knowledge_point_title }}
            </span>
            <span v-else-if="task.question_count" class="mm-muted small">{{ task.question_count }} 题</span>
            <span class="link-text">查看任务 →</span>
          </div>
        </div>
      </div>
    </div>

    <!-- 邀请码加入教学班 -->
    <el-dialog v-model="joinDialog" title="使用邀请码加入教学班" width="460px">
      <el-input v-model="joinCode" placeholder="请输入教师提供的教学班邀请码" maxlength="64" @keyup.enter="submitJoin" />
      <template #footer>
        <el-button @click="joinDialog = false">取消</el-button>
        <el-button type="primary" :loading="joining" @click="submitJoin">加入</el-button>
      </template>
    </el-dialog>
  </div>
  </template>

  <div v-else class="mm-page task-detail-page">
    <PageHeader
      eyebrow="任务详情"
      :title="detailTask?.title ?? '任务详情'"
      :subtitle="detailTask ? `${detailTask.course_name} · ${detailTask.offering_name} · ${detailTask.teacher_names.join('、') || '任课教师'}` : '正在读取任务信息'"
    >
      <template #actions>
        <el-button @click="backToList">← 返回我的任务</el-button>
        <el-button @click="reloadCurrent">刷新</el-button>
      </template>
    </PageHeader>

    <ErrorState
      v-if="detailError && !detailTask"
      title="任务详情暂时无法加载"
      :message="detailError"
      @retry="reloadCurrent"
    />

    <div v-loading="detailLoading" class="detail-body">

        <template v-if="detailTask">
          <div class="detail-tags">
            <el-tag size="small" effect="plain">{{ taskTypeLabel(detailTask.task_type) }}</el-tag>
            <el-tag size="small" :type="statusTagType(detailTask.student_status)" effect="plain">
              {{ STUDENT_TASK_STATUS_LABELS[detailTask.student_status] ?? detailTask.student_status }}
            </el-tag>
            <el-tag v-if="detailTask.overdue" size="small" type="danger" effect="plain">已逾期</el-tag>
            <span class="mm-muted small">
              {{ detailTask.course_name }} · {{ detailTask.offering_name }} ·
              {{ detailTask.teacher_names.join('、') }}
            </span>
          </div>
          <p v-if="detailTask.description" class="task-desc">{{ detailTask.description }}</p>
          <div class="detail-meta">
            <span>开始：{{ formatDateTime(detailTask.start_at) }}</span>
            <span>截止：{{ formatDateTime(detailTask.due_at) }}</span>
            <span v-if="detailTask.task_type !== 'chapter'">满分：{{ detailTask.total_points }}</span>
          </div>

          <!-- 章节学习 -->
          <template v-if="detailTask.task_type === 'chapter'">
            <div class="chapter-box">
              <div class="mm-muted small">目标知识点</div>
              <b>{{ detailTask.knowledge_point_title || '未关联知识点' }}</b>
              <div v-if="detailTask.knowledge_point_id" class="mm-muted small">
                可在章节学习工作区阅读正文、查看资源并自行完成后回到这里提交任务
              </div>
            </div>
            <div class="action-row">
              <el-button v-if="detailTask.knowledge_point_id" type="primary" plain @click="goChapter">
                进入章节学习
              </el-button>
              <el-button
                v-if="canCompleteChapter"
                type="primary"
                :loading="actionLoading"
                @click="completeChapter"
              >
                完成本章任务
              </el-button>
              <el-tag v-if="detailTask.student_status === 'completed'" type="success" effect="plain">
                已完成该任务 · {{ formatDateTime(detailTask.completed_at) }}
              </el-tag>
            </div>
          </template>

          <!-- 练习测评 -->
          <template v-else-if="detailTask.task_type === 'quiz'">
            <div v-if="detailTask.student_status === 'completed' && detailTask.final_score !== null" class="result-banner">
              已完成 · 任务得分 {{ detailTask.final_score }} / {{ detailTask.total_points }}
              <span class="mm-muted">（提交 {{ detailTask.submission_count }} 次）</span>
            </div>
            <template v-if="canAttemptQuiz">
              <div v-if="detailTask.questions?.length">
                <div class="sub-title">作答（共 {{ detailTask.questions.length }} 题）</div>
                <div
                  v-for="(item, index) in detailTask.questions"
                  :id="`task-q-${item.quiz_item_id}`"
                  :key="item.quiz_item_id"
                  class="task-question"
                >
                  <QuizQuestionInput
                    :item="{
                      id: item.quiz_item_id,
                      question_type: item.question_type ?? 'single_choice',
                      stem: item.stem ?? '',
                      options: item.options ?? [],
                    }"
                    :index="index"
                    :model-value="quizAnswers[item.quiz_item_id] ?? ''"
                    @update:model-value="quizAnswers[item.quiz_item_id] = $event"
                  />
                </div>
                <div class="action-row">
                  <el-button type="primary" :loading="actionLoading" @click="submitQuiz">提交测验</el-button>
                  <span class="mm-muted small">
                    提交后立即批改并自动归档错题；允许作答 {{ detailTask.max_attempts || '不限' }} 次，已提交
                    {{ detailTask.submission_count }} 次
                  </span>
                </div>
              </div>
            </template>
            <el-alert
              v-else-if="detailTask.status !== 'published'"
              type="info"
              :closable="false"
              :title="detailTask.status === 'closed' ? '该测验任务已关闭' : '该测验任务不可作答'"
            />
            <el-alert
              v-else-if="!detailTask.overdue"
              type="info"
              :closable="false"
              title="已达到该任务允许的最大作答次数"
            />

            <!-- 本次提交批改结果 -->
            <template v-if="quizResult">
              <div class="sub-title">本次批改结果</div>
              <div class="result-banner">
                得分率 {{ percent(Number(quizResult.score ?? 0), 1) }} · 任务折算分
                {{ quizResult.final_score ?? quizResult.submission?.final_score ?? '—' }} /
                {{ detailTask.total_points }}
                <el-tag v-if="quizResult.degraded" size="small" type="warning" effect="plain">
                  部分题目为参考评分
                </el-tag>
              </div>
              <div
                v-for="item in detailTask.questions ?? []"
                :key="item.quiz_item_id"
                class="quiz-detail-row"
              >
                <div class="quiz-detail-stem">{{ item.stem }}</div>
                <template v-if="quizDetailFor(item.quiz_item_id)">
                  <el-tag
                    size="small"
                    :type="quizDetailFor(item.quiz_item_id)!.correct ? 'success' : 'danger'"
                    effect="plain"
                  >
                    {{ quizDetailFor(item.quiz_item_id)!.correct ? '正确' : '错误' }}
                    · {{ percent(quizDetailFor(item.quiz_item_id)!.score) }}
                  </el-tag>
                  <span class="mm-muted small">
                    你的答案：{{ quizDetailFor(item.quiz_item_id)!.answer || '未作答' }}
                  </span>
                  <div v-if="quizDetailFor(item.quiz_item_id)!.feedback" class="mm-muted small">
                    {{ quizDetailFor(item.quiz_item_id)!.feedback }}
                  </div>
                  <div v-if="quizDetailFor(item.quiz_item_id)!.explanation" class="mm-muted small">
                    解析：{{ quizDetailFor(item.quiz_item_id)!.explanation }}
                  </div>
                </template>
              </div>
              <el-button text type="primary" size="small" @click="router.push({ name: 'learn-mistakes' })">
                查看错题本 →
              </el-button>
            </template>
          </template>

          <!-- 虚拟实验 -->
          <template v-else-if="detailTask.task_type === 'experiment'">
            <div class="chapter-box">
              <div class="mm-muted small">关联虚拟实验</div>
              <b>{{ detailTask.experiment?.title || detailTask.experiment_title || '未关联' }}</b>
              <div class="mm-muted small" style="margin-top: 4px">
                {{ detailTask.experiment?.goal || '在实验工作区中调节参数、运行机构、采集真实曲线并提交实验报告。' }}
              </div>
              <div v-if="detailTask.experiment" class="mm-muted small" style="margin-top: 4px">
                实验类型：{{ detailTask.experiment.experiment_title || detailTask.experiment.experiment_type }}
              </div>
            </div>
            <template v-if="detailTask.rubric_json?.length">
              <div class="sub-title">评分标准（满分 {{ detailTask.total_points }}）</div>
              <el-table :data="detailTask.rubric_json" size="small">
                <el-table-column prop="name" label="评分要点" min-width="140" />
                <el-table-column prop="points" label="分值" width="80" />
                <el-table-column prop="description" label="评价说明" min-width="220" />
              </el-table>
            </template>
            <div class="sub-title">我的实验记录（{{ detailTask.experiment_attempts?.length ?? 0 }}）</div>
            <el-empty v-if="!detailTask.experiment_attempts?.length" description="还没有实验记录" :image-size="50" />
            <div v-for="item in detailTask.experiment_attempts ?? []" :key="item.id" class="submission-card">
              <div class="submission-head">
                <b>记录 #{{ item.id }} · {{ item.status === 'submitted' ? '已提交' : '进行中' }}</b>
                <span class="mm-muted small">
                  开始 {{ formatDateTime(item.started_at) }}
                  <template v-if="item.submitted_at"> · 提交 {{ formatDateTime(item.submitted_at) }}</template>
                  <template v-if="item.score !== null && item.score !== undefined"> · 自动评分 {{ item.score }}</template>
                  <template v-if="item.teacher_score !== null && item.teacher_score !== undefined"> · 教师成绩 {{ item.teacher_score }}</template>
                </span>
              </div>
            </div>
            <div class="action-row">
              <el-button
                type="primary"
                :disabled="detailTask.status !== 'published' || detailTask.overdue"
                @click="enterExperiment"
              >
                {{ detailTask.experiment_attempts?.some((a) => a.status === 'in_progress') ? '继续虚拟实验' : '进入虚拟实验室' }}
              </el-button>
              <span class="mm-muted small">
                每次提交生成独立实验记录并自动关联本教学任务；允许提交 {{ detailTask.max_attempts || '不限' }} 次
              </span>
            </div>
          </template>

          <!-- 工程作业 -->
          <template v-else-if="detailTask.task_type === 'assignment'">
            <template v-if="detailTask.rubric_json?.length">
              <div class="sub-title">评分标准（满分 {{ detailTask.total_points }}）</div>
              <el-table :data="detailTask.rubric_json" size="small">
                <el-table-column prop="name" label="评分要点" min-width="140" />
                <el-table-column prop="points" label="分值" width="80" />
                <el-table-column prop="description" label="评价说明" min-width="180" />
                <el-table-column prop="key_condition" label="关键正确条件" min-width="180" />
              </el-table>
            </template>

            <template v-if="latestSubmission && latestSubmission.grading_status === 'graded'">
              <div class="sub-title">教师批改结果</div>
              <div class="result-banner graded">
                最终成绩 {{ latestSubmission.final_score }} / {{ detailTask.total_points }}
                <span class="mm-muted">
                  · 第 {{ latestSubmission.submission_no }} 次提交 · 批改时间
                  {{ formatDateTime(latestSubmission.graded_at) }}
                </span>
              </div>
              <p v-if="latestSubmission.teacher_feedback" class="teacher-feedback">
                {{ latestSubmission.teacher_feedback }}
              </p>
              <el-table
                v-if="latestSubmission.teacher_grade?.criteria?.length"
                :data="latestSubmission.teacher_grade.criteria as Array<Record<string, any>>"
                size="small"
              >
                <el-table-column prop="name" label="评分要点" min-width="130" />
                <el-table-column label="得分率" width="90">
                  <template #default="{ row }">{{ percent(row.score_ratio, 1) }}</template>
                </el-table-column>
                <el-table-column prop="comment" label="评价" min-width="180" />
              </el-table>
            </template>

            <div class="sub-title">我的提交记录（{{ detailTask.submissions?.length ?? 0 }}）</div>
            <el-empty v-if="!detailTask.submissions?.length" description="还没有提交记录" :image-size="50" />
            <div v-for="sub in detailTask.submissions ?? []" :key="sub.id" class="submission-card">
              <div class="submission-head">
                <span>第 {{ sub.submission_no }} 次提交 · {{ formatDateTime(sub.submitted_at) }}</span>
                <el-tag size="small" :type="sub.grading_status === 'graded' ? 'success' : 'warning'" effect="plain">
                  {{ sub.grading_status === 'graded' ? '已批改' : '待批改' }}
                </el-tag>
              </div>
              <div v-if="sub.answer_text" class="submission-text">{{ sub.answer_text }}</div>
              <div v-if="sub.attachments?.length" class="attachments">
                <a
                  v-for="file in sub.attachments"
                  :key="file.media_uuid"
                  :href="file.url"
                  target="_blank"
                  rel="noopener noreferrer"
                  class="attachment-link"
                >
                  {{ file.filename }}
                </a>
              </div>
              <div v-if="sub.grading_status === 'graded'" class="mm-muted small">
                最终成绩：{{ sub.final_score }} / {{ detailTask.total_points }}
                <template v-if="sub.teacher_feedback"> · 反馈：{{ sub.teacher_feedback }}</template>
              </div>
            </div>

            <template v-if="canSubmitAssignment">
              <div class="sub-title">提交作业</div>
              <el-input
                v-model="assignmentText"
                type="textarea"
                :rows="4"
                maxlength="20000"
                placeholder="输入文字答案，或上传附件（两者至少填一项）"
              />
              <div class="upload-row">
                <input ref="fileInput" type="file" multiple class="hidden-input" @change="onFilesPicked" />
                <el-button size="small" :loading="uploading" @click="triggerUpload">上传附件</el-button>
                <span class="mm-muted small">
                  允许 {{ detailTask.max_attempts || '不限' }} 次提交，已提交 {{ detailTask.submission_count }} 次
                </span>
              </div>
              <div v-if="attachmentRefs.length" class="attachment-list">
                <el-tag
                  v-for="(ref, index) in attachmentRefs"
                  :key="ref"
                  closable
                  size="small"
                  @close="removeAttachment(index)"
                >
                  附件 {{ index + 1 }}（{{ ref.slice(0, 12) }}…）
                </el-tag>
              </div>
              <div class="action-row">
                <el-button type="primary" :loading="actionLoading" @click="submitAssignment">
                  {{ detailTask.submission_count > 0 ? '重新提交' : '提交作业' }}
                </el-button>
              </div>
            </template>
            <el-alert
              v-else-if="assignmentUnavailableReason"
              type="info"
              :closable="false"
              :title="assignmentUnavailableReason"
            />
          </template>
        </template>
    </div>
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
.tabs-card {
  margin-bottom: 16px;
  border-radius: var(--mm-radius);
}
.tabs-card :deep(.el-card__body) {
  padding: 12px 16px;
}
.task-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 14px;
}
.task-card {
  background: var(--mm-surface);
  border: 1px solid var(--mm-border);
  border-radius: 10px;
  padding: 14px 16px;
  cursor: pointer;
  transition: 0.15s;
}
.task-card:hover {
  border-color: var(--mm-primary);
  box-shadow: 0 4px 14px rgba(31, 111, 235, 0.08);
}
.task-head {
  display: flex;
  gap: 6px;
  align-items: center;
  flex-wrap: wrap;
}
.task-title {
  font-size: 15px;
  font-weight: 600;
  margin: 8px 0 6px;
}
.task-meta {
  display: flex;
  flex-direction: column;
  gap: 2px;
  font-size: 12.5px;
}
.task-score {
  margin-top: 8px;
  font-size: 13px;
  font-weight: 600;
  color: var(--mm-success);
}
.task-foot {
  margin-top: 10px;
  padding-top: 8px;
  border-top: 1px dashed var(--mm-border);
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
}
.small {
  font-size: 12px;
}
.link-text {
  color: var(--mm-primary);
  font-size: 12.5px;
}
.detail-body {
  min-height: 120px;
}
.detail-tags {
  display: flex;
  gap: 6px;
  align-items: center;
  flex-wrap: wrap;
  margin-bottom: 10px;
}
.task-desc {
  background: var(--mm-surface-subtle);
  border-radius: 8px;
  padding: 10px 12px;
  white-space: pre-wrap;
  font-size: 13px;
  margin: 0 0 10px;
}
.detail-meta {
  display: flex;
  gap: 16px;
  flex-wrap: wrap;
  font-size: 12.5px;
  color: var(--mm-muted);
  margin-bottom: 12px;
}
.chapter-box {
  background: var(--mm-surface-subtle);
  border: 1px solid var(--mm-border);
  border-radius: 8px;
  padding: 12px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.sub-title {
  font-weight: 600;
  font-size: 13px;
  margin: 16px 0 8px;
}
.action-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  margin-top: 14px;
}
.result-banner {
  background: var(--mm-primary-soft);
  border: 1px solid var(--mm-info-border);
  border-radius: 8px;
  padding: 10px 12px;
  font-size: 13.5px;
  margin: 8px 0;
}
.result-banner.graded {
  background: var(--mm-success-bg);
  border-color: var(--mm-success-border);
  color: var(--mm-success);
}
.quiz-detail-row {
  padding: 8px 0;
  border-bottom: 1px dashed var(--mm-border);
  display: flex;
  gap: 8px;
  align-items: baseline;
  flex-wrap: wrap;
}
.quiz-detail-stem {
  flex-basis: 100%;
  font-weight: 500;
  font-size: 13px;
}
.teacher-feedback {
  white-space: pre-wrap;
  font-size: 13px;
  background: var(--mm-success-bg);
  border-radius: 8px;
  padding: 10px 12px;
}
.submission-card {
  border: 1px solid var(--mm-border);
  border-radius: 8px;
  padding: 10px 12px;
  margin-bottom: 8px;
}
.submission-head {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  align-items: center;
  font-size: 12.5px;
  margin-bottom: 6px;
}
.submission-text {
  white-space: pre-wrap;
  font-size: 13px;
}
.attachments {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 6px;
}
.attachment-link {
  display: inline-block;
  border: 1px solid var(--mm-border);
  border-radius: 6px;
  padding: 3px 8px;
  font-size: 12px;
  background: var(--mm-surface);
}
.upload-row {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-top: 10px;
  flex-wrap: wrap;
}
.hidden-input {
  display: none;
}
.attachment-list {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 8px;
}
@media (max-width: 900px) {
  .task-grid {
    grid-template-columns: 1fr;
  }
}

.task-detail-page {
  max-width: 1080px;
}
.tabs-card {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 10px 14px;
  background: var(--mm-surface);
  border: 1px solid var(--mm-border);
  border-radius: var(--mm-radius-panel);
  margin-bottom: 16px;
}
.tabs-card :deep(.el-card__body) { padding: 0; }
.task-count {
  font-size: 12px;
  color: var(--mm-text-muted);
  font-variant-numeric: tabular-nums;
}
.task-question {
  padding: 4px 0 8px;
  scroll-margin-top: 16px;
}
.task-detail-page .detail-body {
  background: var(--mm-surface);
  border: 1px solid var(--mm-border);
  border-radius: var(--mm-radius-panel);
  padding: 16px 18px 20px;
  min-height: 240px;
  font-size: 14px;
}
.task-card {
  transition: border-color var(--mm-duration-fast), background-color var(--mm-duration-fast);
}
.task-card:hover {
  border-color: var(--mm-selected-border);
  background: var(--mm-hover-bg);
  box-shadow: none;
}
.task-title {
  font-size: 15px;
  font-weight: 600;
}
.task-score {
  color: var(--mm-success);
}
.result-banner {
  background: var(--mm-info-bg);
  border-color: var(--mm-info-border);
  color: var(--mm-info);
}
.result-banner.graded {
  background: var(--mm-success-bg);
  border-color: var(--mm-success-border);
  color: var(--mm-success);
}
.teacher-feedback {
  background: var(--mm-success-bg);
  border: 1px solid var(--mm-success-border);
}
.chapter-box {
  background: var(--mm-surface-subtle);
}
</style>
