<script setup lang="ts">
/**
 * 教师教学班详情：概览 / 学生名单 / 教学任务 / 作业批改 / 学习分析 / 教师成员。
 * 权限由后端逐请求校验，前端按 offering.permissions 隐藏无权限操作按钮。
 */
import { computed, onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import PageHeader from '@/components/ui/PageHeader.vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import * as api from '@/api/teaching'
import { formatDateTime } from '@/utils/format'
import {
  COHORT_MEMBER_STATUS_LABELS,
  ENROLLMENT_SOURCE_LABELS,
  OFFERING_STATUS_LABELS,
  QUESTION_TYPE_LABELS,
  STUDENT_TASK_STATUS_LABELS,
  TASK_STATUS_LABELS,
  TASK_TYPE_LABELS,
  TEACHING_ROLE_LABELS,
  offeringStatusLabel,
  percent,
  statusTagType,
  taskStatusLabel,
  taskTypeLabel,
} from '@/utils/teaching'
import type {
  Cohort,
  Offering,
  OfferingMember,
  OfferingTeacher,
  QuizAnalyticsRow,
  StudentTask,
  Submission,
  TeachingTask,
  TeachingUser,
  TaskStats,
  KnowledgeAnalyticsRow,
} from '@/api/teaching'

const route = useRoute()
const router = useRouter()
const offeringId = computed(() => Number(route.params.offeringId))

const offering = ref<Offering | null>(null)
const loading = ref(false)
const activeTab = ref('overview')
const TAB_NAMES = new Set(['overview', 'students', 'tasks', 'grading', 'analytics', 'teachers'])

const canManage = computed(() => Boolean(offering.value?.permissions?.can_manage))
const canTeach = computed(() => Boolean(offering.value?.permissions?.can_teach))
const isArchived = computed(() => offering.value?.status === 'archived')

const analyticsOverview = ref<Record<string, any> | null>(null)

// 学生名单
const members = ref<OfferingMember[]>([])
const memberStatus = ref('active')
const memberQuery = ref('')
const memberLoading = ref(false)
const cohorts = ref<Cohort[]>([])
const linkedCohorts = computed(() => offering.value?.cohorts ?? [])

// 添加学生
const addStudentVisible = ref(false)
const studentKeyword = ref('')
const studentCandidates = ref<TeachingUser[]>([])
const selectedStudentId = ref<number | null>(null)
const searchingStudents = ref(false)

// 关联行政班
const linkCohortVisible = ref(false)
const linkCohortId = ref<number | null>(null)

// 学生学习情况
const performanceVisible = ref(false)
const performance = ref<Record<string, any> | null>(null)
const performanceLoading = ref(false)

// 教学任务
const tasks = ref<TeachingTask[]>([])
const taskLoading = ref(false)
const taskStatsVisible = ref(false)
const activeTaskStats = ref<(TaskStats & { title?: string; total_points?: number }) | null>(null)

// 作业批改
const submissions = ref<Submission[]>([])
const submissionFilter = ref('pending')
const submissionLoading = ref(false)

// 学习分析
const analyticsLoaded = ref(false)
const analyticsLoading = ref(false)
const taskAnalytics = ref<{ tasks: Array<TeachingTask & { task_id: number; stats: TaskStats }>; summary: Record<string, number> } | null>(null)
const quizAnalytics = ref<QuizAnalyticsRow[]>([])
const highErrorQuestions = ref<Array<Record<string, any>>>([])
const knowledgeAnalytics = ref<{
  knowledge_points: KnowledgeAnalyticsRow[]
  weak_points: KnowledgeAnalyticsRow[]
  focus_chapters: Array<Record<string, any>>
  student_differences: Array<Record<string, any>>
  has_data: boolean
} | null>(null)
const selectedQuizId = ref<number | null>(null)

// 教师成员
const teachers = ref<OfferingTeacher[]>([])
const assignTeacherVisible = ref(false)
const teacherKeyword = ref('')
const teacherCandidates = ref<TeachingUser[]>([])
const assignForm = reactive({ teacher_id: null as number | null, teaching_role: 'instructor' })

onMounted(async () => {
  const queryTab = typeof route.query.tab === 'string' && route.query.tab ? route.query.tab : 'overview'
  activeTab.value = TAB_NAMES.has(queryTab) ? queryTab : 'overview'
  await loadOffering()
  if (activeTab.value === 'overview') await loadAnalyticsOverview()
  else await onTabChange(activeTab.value)
})

async function loadOffering(): Promise<void> {
  loading.value = true
  try {
    offering.value = await api.getOffering(offeringId.value)
  } catch {
    offering.value = null
  } finally {
    loading.value = false
  }
}

async function loadAnalyticsOverview(): Promise<void> {
  try {
    analyticsOverview.value = await api.getAnalyticsOverview(offeringId.value)
  } catch {
    analyticsOverview.value = null
  }
}

async function onTabChange(rawTab: string | number): Promise<void> {
  const tab = TAB_NAMES.has(String(rawTab)) ? String(rawTab) : 'overview'
  activeTab.value = tab
  const query = { ...route.query }
  if (tab === 'overview') delete query.tab
  else query.tab = tab
  if (route.query.tab !== query.tab) {
    void router.replace({ query })
  }
  if (tab === 'students') await Promise.all([loadMembers(), loadCohorts()])
  else if (tab === 'tasks') await loadTasks()
  else if (tab === 'grading') await loadSubmissions()
  else if (tab === 'analytics') await loadAnalytics()
  else if (tab === 'teachers') await loadTeachers()
  else await loadAnalyticsOverview()
}

function copyInviteCode(): void {
  if (!offering.value?.enrollment_code) return
  navigator.clipboard?.writeText(offering.value.enrollment_code).then(
    () => ElMessage.success('邀请码已复制'),
    () => ElMessage.info(`邀请码：${offering.value?.enrollment_code}`),
  )
}

async function archiveClass(): Promise<void> {
  if (!offering.value) return
  await ElMessageBox.confirm('归档后教学班不再接收新成员和新任务，历史数据与统计全部保留。', '归档教学班', {
    type: 'warning',
  })
  await api.archiveOffering(offering.value.id)
  ElMessage.success('教学班已归档')
  await loadOffering()
}

// ---------------------------- 学生名单 ----------------------------

async function loadMembers(): Promise<void> {
  memberLoading.value = true
  try {
    members.value = await api.listOfferingMembers(offeringId.value, {
      query: memberQuery.value.trim(),
      status: memberStatus.value,
    })
  } catch {
    members.value = []
  } finally {
    memberLoading.value = false
  }
}

async function loadCohorts(): Promise<void> {
  try {
    cohorts.value = await api.listCohorts('active')
  } catch {
    cohorts.value = []
  }
}

async function searchStudents(): Promise<void> {
  searchingStudents.value = true
  try {
    studentCandidates.value = await api.searchTeachingUsers({
      role: 'student',
      query: studentKeyword.value.trim(),
      limit: 30,
    })
  } catch {
    studentCandidates.value = []
  } finally {
    searchingStudents.value = false
  }
}

function openAddStudent(): void {
  studentKeyword.value = ''
  studentCandidates.value = []
  selectedStudentId.value = null
  addStudentVisible.value = true
  void searchStudents()
}

async function confirmAddStudent(): Promise<void> {
  if (!selectedStudentId.value) {
    ElMessage.warning('请选择学生')
    return
  }
  try {
    await api.addOfferingMember(offeringId.value, { student_id: selectedStudentId.value })
    ElMessage.success('学生已加入教学班')
    addStudentVisible.value = false
    await Promise.all([loadMembers(), loadOffering(), loadAnalyticsOverview()])
  } catch {
    // 拦截器已提示
  }
}

async function removeMember(row: OfferingMember): Promise<void> {
  await ElMessageBox.confirm(
    `将 ${row.username || row.email} 移出教学班？其历史作答与提交记录会保留。`,
    '移除学生',
    { type: 'warning' },
  )
  await api.removeOfferingMember(offeringId.value, row.student_id)
  ElMessage.success('学生已移出教学班')
  await Promise.all([loadMembers(), loadOffering(), loadAnalyticsOverview()])
}

async function linkCohort(): Promise<void> {
  if (!linkCohortId.value) {
    ElMessage.warning('请选择行政班')
    return
  }
  try {
    const result = await api.linkOfferingCohort(offeringId.value, linkCohortId.value)
    ElMessage.success(`已关联行政班并导入 ${result.added_count} 名学生`)
    linkCohortVisible.value = false
    await loadOffering()
    await loadMembers()
  } catch {
    // 已提示
  }
}

async function syncCohort(cohortId: number): Promise<void> {
  const result = await api.syncOfferingCohort(offeringId.value, cohortId)
  ElMessage.success(result.added_count ? `已同步新增 ${result.added_count} 名学生` : '名单已是最新')
  await Promise.all([loadOffering(), loadMembers()])
}

async function unlinkCohort(cohortId: number): Promise<void> {
  await ElMessageBox.confirm('解除关联后已导入教学班的学生仍会保留，是否继续？', '解除行政班关联')
  await api.unlinkOfferingCohort(offeringId.value, cohortId)
  ElMessage.success('已解除关联')
  await Promise.all([loadOffering()])
}

async function openPerformance(member: OfferingMember): Promise<void> {
  performanceVisible.value = true
  performanceLoading.value = true
  performance.value = null
  try {
    performance.value = await api.getStudentPerformance(offeringId.value, member.student_id)
  } finally {
    performanceLoading.value = false
  }
}

// ---------------------------- 教学任务 ----------------------------

async function loadTasks(): Promise<void> {
  taskLoading.value = true
  try {
    tasks.value = await api.listOfferingTasks(offeringId.value)
  } catch {
    tasks.value = []
  } finally {
    taskLoading.value = false
  }
}

function createTask(): void {
  router.push({ name: 'teach-task-new', params: { offeringId: offeringId.value } })
}

function editTask(task: TeachingTask): void {
  router.push({
    name: 'teach-task-edit',
    params: { offeringId: offeringId.value, taskId: task.id },
  })
}

async function publish(task: TeachingTask): Promise<void> {
  await api.publishTask(task.id)
  ElMessage.success('任务已发布')
  await loadTasks()
}

async function close(task: TeachingTask): Promise<void> {
  await api.closeTask(task.id)
  ElMessage.success('任务已关闭')
  await loadTasks()
}

async function archive(task: TeachingTask): Promise<void> {
  await ElMessageBox.confirm('归档后任务不再接收提交，历史提交与成绩保留。', '归档任务', { type: 'warning' })
  await api.archiveTask(task.id)
  ElMessage.success('任务已归档')
  await loadTasks()
}

async function viewTaskStats(task: TeachingTask): Promise<void> {
  const stats = await api.getTaskStats(task.id)
  activeTaskStats.value = stats
  taskStatsVisible.value = true
}

// ---------------------------- 作业批改 ----------------------------

async function loadSubmissions(): Promise<void> {
  submissionLoading.value = true
  try {
    submissions.value = await api.listOfferingSubmissions(offeringId.value, {
      task_type: 'assignment,experiment',
      grading_status: submissionFilter.value === 'all' ? undefined : submissionFilter.value,
    })
  } catch {
    submissions.value = []
  } finally {
    submissionLoading.value = false
  }
}

function openSubmission(row: Submission): void {
  router.push({ name: 'teach-submission', params: { submissionId: row.id } })
}

// ---------------------------- 学习分析 ----------------------------

async function loadAnalytics(): Promise<void> {
  analyticsLoading.value = true
  try {
    const [tasksResp, quizResp, knowledgeResp] = await Promise.all([
      api.getTaskAnalytics(offeringId.value),
      api.getQuizAnalytics(offeringId.value),
      api.getKnowledgeAnalytics(offeringId.value),
    ])
    taskAnalytics.value = tasksResp
    quizAnalytics.value = quizResp.quizzes ?? []
    highErrorQuestions.value = quizResp.high_error_questions ?? []
    knowledgeAnalytics.value = knowledgeResp
    if (!selectedQuizId.value && quizAnalytics.value.length) {
      selectedQuizId.value = quizAnalytics.value[0].task_id
    }
    analyticsLoaded.value = true
  } catch {
    analyticsLoaded.value = false
  } finally {
    analyticsLoading.value = false
  }
}

const activeQuiz = computed<QuizAnalyticsRow | null>(() => {
  if (!quizAnalytics.value.length) return null
  return (
    quizAnalytics.value.find((row) => row.task_id === selectedQuizId.value) ?? quizAnalytics.value[0]
  )
})

// ---------------------------- 教师成员 ----------------------------

async function loadTeachers(): Promise<void> {
  try {
    const result = await api.listOfferingTeachers(offeringId.value)
    teachers.value = result.teachers
  } catch {
    teachers.value = []
  }
}

async function searchTeachers(): Promise<void> {
  try {
    teacherCandidates.value = await api.searchTeachingUsers({
      role: 'teacher',
      query: teacherKeyword.value.trim(),
      limit: 30,
    })
  } catch {
    teacherCandidates.value = []
  }
}

function openAssignTeacher(): void {
  teacherKeyword.value = ''
  teacherCandidates.value = []
  assignForm.teacher_id = null
  assignForm.teaching_role = 'instructor'
  assignTeacherVisible.value = true
  void searchTeachers()
}

async function confirmAssignTeacher(): Promise<void> {
  if (!assignForm.teacher_id) {
    ElMessage.warning('请选择教师')
    return
  }
  try {
    await api.assignOfferingTeacher(offeringId.value, {
      teacher_id: assignForm.teacher_id,
      teaching_role: assignForm.teaching_role,
    })
    ElMessage.success('教师已分配')
    assignTeacherVisible.value = false
    await Promise.all([loadTeachers(), loadOffering()])
  } catch {
    // 已提示
  }
}

async function changeTeacherRole(row: OfferingTeacher, role: string): Promise<void> {
  await api.updateOfferingTeacher(offeringId.value, row.teacher_id, role)
  ElMessage.success('角色已更新')
  await Promise.all([loadTeachers(), loadOffering()])
}

async function removeTeacher(row: OfferingTeacher): Promise<void> {
  await ElMessageBox.confirm(
    `移除 ${row.username || row.email}（${TEACHING_ROLE_LABELS[row.teaching_role] ?? row.teaching_role}）？历史分配记录会保留。`,
    '移除教师',
    { type: 'warning' },
  )
  await api.removeOfferingTeacher(offeringId.value, row.teacher_id)
  ElMessage.success('已移除，历史记录保留')
  await Promise.all([loadTeachers(), loadOffering()])
}

const activeTeachers = computed(() => teachers.value.filter((row) => row.is_active))
const historyTeachers = computed(() => teachers.value.filter((row) => !row.is_active))
const availableLinkCohorts = computed(() =>
  cohorts.value.filter((row) => !linkedCohorts.value.some((c) => c.cohort_id === row.id)),
)

const taskTypeTag = (type: string): 'success' | 'warning' | 'primary' | 'info' => {
  if (type === 'chapter') return 'success'
  if (type === 'quiz') return 'warning'
  if (type === 'assignment') return 'primary'
  return 'info'
}
</script>

<template>
  <div class="mm-page">
    <PageHeader
      eyebrow="教学管理 · 教学班"
      :title="offering?.name ?? '教学班'"
      :subtitle="offering ? `${offering.course_name} · ${offering.term?.academic_year ?? ''} ${offering.term?.term_name ?? ''} · ${offering.section_name}` : '正在读取教学班信息'"
    >
      <template #meta>
        <el-button text size="small" @click="router.push({ name: 'teach' })">← 教学工作台</el-button>
        <el-tag v-if="offering" size="small" :type="statusTagType(offering.status)" effect="plain">
          {{ offeringStatusLabel(offering.status) }}
        </el-tag>
        <div v-if="offering?.enrollment_code" class="invite-code">
          <span class="mm-muted">邀请码</span>
          <code>{{ offering.enrollment_code }}</code>
          <el-button text size="small" @click="copyInviteCode">复制</el-button>
        </div>
      </template>
      <template #actions>
        <el-button v-if="offering && canManage && !isArchived" type="danger" plain size="small" @click="archiveClass">
          归档教学班
        </el-button>
      </template>
    </PageHeader>

    <el-skeleton v-if="loading && !offering" :rows="6" animated />
    <template v-else-if="offering">
      <el-alert
        v-if="offering.my_role === 'assistant'"
        type="info"
        :closable="false"
        show-icon
        class="role-alert"
        title="你在本教学班中的身份是助教：可协助处理教学任务与批改，不能管理成员、教师分配或归档。"
      />

      <el-tabs v-model="activeTab" class="class-tabs" @tab-change="onTabChange">
        <!-- 概览 -->
        <el-tab-pane label="概览" name="overview">
          <el-row :gutter="16">
            <el-col :xs="24" :lg="15">
              <el-card shadow="never" class="block">
                <template #header><span>教学班概览</span></template>
                <div class="info-grid">
                  <div><span class="mm-muted">课程：</span>{{ offering.course_name }}</div>
                  <div><span class="mm-muted">学期：</span>{{ offering.term?.academic_year }} {{ offering.term?.term_name }}</div>
                  <div><span class="mm-muted">班次：</span>{{ offering.section_name }}</div>
                  <div><span class="mm-muted">起止日期：</span>{{ offering.start_date || '—' }} ~ {{ offering.end_date || '—' }}</div>
                  <div><span class="mm-muted">学生人数：</span>{{ offering.member_count }} 人</div>
                  <div><span class="mm-muted">行政班来源：</span>{{ offering.cohorts?.map((c) => c.name).join('、') || '手动组班' }}</div>
                </div>
                <p v-if="offering.description" class="description">{{ offering.description }}</p>
              </el-card>
              <el-card shadow="never" class="block">
                <template #header><span>教学班状态统计</span></template>
                <div class="mini-stats">
                  <div><b>{{ analyticsOverview?.member_count ?? offering.member_count }}</b><span>有效学生</span></div>
                  <div><b>{{ analyticsOverview?.task_count ?? 0 }}</b><span>已发布任务</span></div>
                  <div><b class="warn">{{ analyticsOverview?.pending_grading_count ?? 0 }}</b><span>待批改作业</span></div>
                  <div><b>{{ analyticsOverview?.quiz_task_count ?? 0 }}</b><span>测验任务</span></div>
                  <div><b>{{ analyticsOverview?.assignment_task_count ?? 0 }}</b><span>工程作业</span></div>
                  <div><b>{{ analyticsOverview?.chapter_task_count ?? 0 }}</b><span>章节任务</span></div>
                </div>
              </el-card>
            </el-col>
            <el-col :xs="24" :lg="9">
              <el-card shadow="never" class="block">
                <template #header><span>快捷入口</span></template>
                <div class="quick-links">
                  <el-button v-if="canTeach && !isArchived" type="primary" plain @click="createTask">发布教学任务</el-button>
                  <el-button @click="onTabChange('students')">查看学生名单</el-button>
                  <el-button @click="onTabChange('grading')">批改工程作业</el-button>
                  <el-button @click="onTabChange('analytics')">查看学习分析</el-button>
                </div>
              </el-card>
              <el-card shadow="never" class="block">
                <template #header><span>已关联行政班</span></template>
                <el-empty v-if="!offering.cohorts?.length" description="暂未关联行政班" :image-size="60" />
                <div v-for="cohort in offering.cohorts" :key="cohort.id" class="cohort-row">
                  <span>{{ cohort.name }}</span>
                  <span class="mm-muted">{{ cohort.cohort_code }}</span>
                </div>
              </el-card>
            </el-col>
          </el-row>
        </el-tab-pane>

        <!-- 学生名单 -->
        <el-tab-pane :label="`学生名单 (${offering.member_count})`" name="students">
          <el-card shadow="never" class="block">
            <div class="toolbar">
              <el-input
                v-model="memberQuery"
                placeholder="按姓名或账号搜索"
                clearable
                style="width: 240px"
                @keyup.enter="loadMembers"
                @clear="loadMembers"
              />
              <el-select v-model="memberStatus" style="width: 130px" @change="loadMembers">
                <el-option label="在班学生" value="active" />
                <el-option label="已移除" value="withdrawn" />
                <el-option label="全部记录" value="all" />
              </el-select>
              <el-button @click="loadMembers">搜索</el-button>
              <div class="spacer" />
              <template v-if="canManage && !isArchived">
                <el-button type="primary" plain @click="openAddStudent">手动添加学生</el-button>
                <el-button type="primary" @click="linkCohortVisible = true; loadCohorts(); linkCohortId = null">
                  关联行政班
                </el-button>
              </template>
            </div>

            <div v-if="linkedCohorts.length" class="cohort-bar">
              <span class="mm-muted">已关联行政班：</span>
              <div v-for="cohort in linkedCohorts" :key="cohort.id" class="cohort-chip">
                <span>{{ cohort.name }}（{{ cohort.cohort_code }}）</span>
                <template v-if="canManage && !isArchived">
                  <el-button text size="small" @click="syncCohort(cohort.cohort_id)">同步新增</el-button>
                  <el-button text size="small" type="danger" @click="unlinkCohort(cohort.cohort_id)">解除</el-button>
                </template>
              </div>
            </div>

            <el-table v-loading="memberLoading" :data="members" size="small" empty-text="暂无学生">
              <el-table-column label="学生" min-width="180">
                <template #default="{ row }">
                  <div>{{ row.username || '未设置姓名' }}</div>
                  <div class="mm-muted small">{{ row.email }}</div>
                </template>
              </el-table-column>
              <el-table-column label="来源" width="120">
                <template #default="{ row }">
                  {{ ENROLLMENT_SOURCE_LABELS[row.enrollment_source] ?? row.enrollment_source }}
                </template>
              </el-table-column>
              <el-table-column label="加入时间" width="170">
                <template #default="{ row }">{{ formatDateTime(row.enrolled_at) }}</template>
              </el-table-column>
              <el-table-column label="状态" width="100">
                <template #default="{ row }">
                  <el-tag size="small" :type="row.status === 'active' ? 'success' : 'info'" effect="plain">
                    {{ row.status === 'active' ? '在班' : '已移除' }}
                  </el-tag>
                </template>
              </el-table-column>
              <el-table-column label="操作" width="210" fixed="right">
                <template #default="{ row }">
                  <el-button text size="small" type="primary" @click="openPerformance(row)">
                    学习情况
                  </el-button>
                  <el-button
                    v-if="canManage && row.status === 'active'"
                    text
                    size="small"
                    type="danger"
                    @click="removeMember(row)"
                  >
                    移除
                  </el-button>
                </template>
              </el-table-column>
            </el-table>
          </el-card>
        </el-tab-pane>

        <!-- 教学任务 -->
        <el-tab-pane label="教学任务" name="tasks">
          <el-card shadow="never" class="block">
            <div class="toolbar">
              <span class="mm-muted">任务类型：章节学习 / 练习测评 / 工程作业</span>
              <div class="spacer" />
              <el-button v-if="canTeach && !isArchived" type="primary" @click="createTask">新建教学任务</el-button>
            </div>
            <el-table v-loading="taskLoading" :data="tasks" size="small" empty-text="还没有教学任务">
              <el-table-column label="任务" min-width="220">
                <template #default="{ row }">
                  <div class="task-title">{{ row.title }}</div>
                  <div class="mm-muted small">
                    {{ row.knowledge_point_title || '' }}
                    <template v-if="row.question_count">· {{ row.question_count }} 题</template>
                  </div>
                </template>
              </el-table-column>
              <el-table-column label="类型" width="110">
                <template #default="{ row }">
                  <el-tag size="small" :type="taskTypeTag(row.task_type)" effect="plain">
                    {{ taskTypeLabel(row.task_type) }}
                  </el-tag>
                </template>
              </el-table-column>
              <el-table-column label="状态" width="90">
                <template #default="{ row }">
                  <el-tag size="small" :type="statusTagType(row.status)" effect="plain">
                    {{ taskStatusLabel(row.status) }}
                  </el-tag>
                </template>
              </el-table-column>
              <el-table-column label="截止时间" width="170">
                <template #default="{ row }">{{ formatDateTime(row.due_at) }}</template>
              </el-table-column>
              <el-table-column label="完成情况" min-width="190">
                <template #default="{ row }">
                  <template v-if="row.stats">
                    <div>应完成 {{ row.stats.expected }} · 已完成 {{ row.stats.completed }} · 已提交 {{ row.stats.submitted }}</div>
                    <div class="mm-muted small">
                      未提交 {{ row.stats.not_submitted }} · 逾期 {{ row.stats.overdue }}
                      <template v-if="row.task_type === 'assignment'">· 待批改 {{ row.stats.pending_grading }}</template>
                    </div>
                  </template>
                  <span v-else class="mm-muted">—</span>
                </template>
              </el-table-column>
              <el-table-column label="操作" width="250" fixed="right">
                <template #default="{ row }">
                  <el-button text size="small" @click="viewTaskStats(row)">学生状态</el-button>
                  <el-button v-if="canTeach" text size="small" type="primary" @click="editTask(row)">
                    {{ row.status === 'draft' ? '编辑/发布' : '查看' }}
                  </el-button>
                  <el-button
                    v-if="canTeach && row.status === 'draft'"
                    text
                    size="small"
                    type="success"
                    @click="publish(row)"
                  >
                    发布
                  </el-button>
                  <el-button
                    v-if="canTeach && row.status === 'published'"
                    text
                    size="small"
                    type="warning"
                    @click="close(row)"
                  >
                    关闭
                  </el-button>
                  <el-button
                    v-if="canTeach && row.status !== 'archived'"
                    text
                    size="small"
                    type="danger"
                    @click="archive(row)"
                  >
                    归档
                  </el-button>
                </template>
              </el-table-column>
            </el-table>
          </el-card>
        </el-tab-pane>

        <!-- 作业批改 -->
        <el-tab-pane label="作业批改" name="grading">
          <el-card shadow="never" class="block">
            <div class="toolbar">
              <el-radio-group v-model="submissionFilter" @change="loadSubmissions">
                <el-radio-button value="pending">待批改（作业/实验）</el-radio-button>
                <el-radio-button value="graded">已批改</el-radio-button>
                <el-radio-button value="all">全部提交</el-radio-button>
              </el-radio-group>
              <div class="spacer" />
              <el-button @click="loadSubmissions">刷新</el-button>
            </div>
            <el-table v-loading="submissionLoading" :data="submissions" size="small" empty-text="暂无作业或实验提交">
              <el-table-column label="学生" min-width="150">
                <template #default="{ row }">
                  <div>{{ row.student.username || '未设置姓名' }}</div>
                  <div class="mm-muted small">{{ row.student.email }}</div>
                </template>
              </el-table-column>
              <el-table-column label="任务" min-width="180">
                <template #default="{ row }">
                  <div>{{ row.task.title }}</div>
                  <div class="mm-muted small">第 {{ row.submission_no }} 次提交</div>
                </template>
              </el-table-column>
              <el-table-column label="提交时间" width="170">
                <template #default="{ row }">{{ formatDateTime(row.submitted_at) }}</template>
              </el-table-column>
              <el-table-column label="状态" width="100">
                <template #default="{ row }">
                  <el-tag size="small" :type="row.grading_status === 'graded' ? 'success' : 'warning'" effect="plain">
                    {{ row.grading_status === 'graded' ? '已批改' : '待批改' }}
                  </el-tag>
                </template>
              </el-table-column>
              <el-table-column label="AI 建议" width="90">
                <template #default="{ row }">{{ percent(row.ai_score_ratio) }}</template>
              </el-table-column>
              <el-table-column label="教师成绩" width="100">
                <template #default="{ row }">
                  <span v-if="row.final_score !== null">{{ row.final_score }} / {{ row.task.total_points }}</span>
                  <span v-else class="mm-muted">—</span>
                </template>
              </el-table-column>
              <el-table-column label="操作" width="100" fixed="right">
                <template #default="{ row }">
                  <el-button text size="small" type="primary" @click="openSubmission(row)">
                    {{ row.grading_status === 'graded' ? '查看' : '批改' }}
                  </el-button>
                </template>
              </el-table-column>
            </el-table>
          </el-card>
        </el-tab-pane>

        <!-- 学习分析 -->
        <el-tab-pane label="学习分析" name="analytics">
          <div v-loading="analyticsLoading">
            <el-alert
              type="info"
              :closable="false"
              show-icon
              class="role-alert"
              title="分析仅依据当前教学班有效成员在本班教学任务中的真实提交与作答记录，不混入其他班级或个人长期画像数据。"
            />

            <el-card shadow="never" class="block">
              <template #header><span>一、教学任务完成统计</span></template>
              <el-empty v-if="!taskAnalytics?.tasks?.length" description="暂无教学任务数据" :image-size="60" />
              <el-table v-else :data="taskAnalytics.tasks" size="small">
                <el-table-column label="任务" min-width="180">
                  <template #default="{ row }">
                    <div>{{ row.title }}</div>
                    <div class="mm-muted small">{{ taskTypeLabel(row.task_type) }}</div>
                  </template>
                </el-table-column>
                <el-table-column prop="stats.expected" label="应完成" width="75" />
                <el-table-column prop="stats.completed" label="已完成" width="75" />
                <el-table-column prop="stats.submitted" label="已提交" width="75" />
                <el-table-column prop="stats.not_submitted" label="未提交" width="75" />
                <el-table-column prop="stats.overdue" label="逾期" width="65" />
                <el-table-column label="批改进度" width="120">
                  <template #default="{ row }">
                    <template v-if="row.task_type === 'assignment' || row.task_type === 'experiment'">
                      已批 {{ row.stats.graded }} / 待批 {{ row.stats.pending_grading }}
                    </template>
                    <span v-else class="mm-muted">自动批改</span>
                  </template>
                </el-table-column>
                <el-table-column label="完成率" width="90">
                  <template #default="{ row }">{{ percent(row.stats.completion_rate) }}</template>
                </el-table-column>
                <el-table-column label="操作" width="100">
                  <template #default="{ row }">
                    <el-button text size="small" type="primary" @click="viewTaskStats(row)">学生状态</el-button>
                  </template>
                </el-table-column>
              </el-table>
            </el-card>

            <el-card shadow="never" class="block">
              <template #header><span>二、测验分析</span></template>
              <el-empty v-if="!quizAnalytics.length" description="暂无测验数据" :image-size="60" />
              <template v-else>
                <div class="quiz-tabs">
                  <el-radio-group v-model="selectedQuizId" size="small">
                    <el-radio-button v-for="quiz in quizAnalytics" :key="quiz.task_id" :value="quiz.task_id">
                      {{ quiz.title }}
                    </el-radio-button>
                  </el-radio-group>
                </div>
                <template v-if="activeQuiz">
                  <div class="mini-stats">
                    <div><b>{{ activeQuiz.attempt_count }}</b><span>有效提交</span></div>
                    <div><b>{{ percent(activeQuiz.avg_score_ratio, 1) }}</b><span>平均得分率</span></div>
                    <div><b>{{ activeQuiz.avg_final_score ?? '—' }}</b><span>平均折算分</span></div>
                    <div><b>{{ percent(activeQuiz.max_score_ratio) }}</b><span>最高得分率</span></div>
                    <div><b>{{ percent(activeQuiz.min_score_ratio) }}</b><span>最低得分率</span></div>
                  </div>
                  <div class="sub-title">学生个人得分分布</div>
                  <el-table :data="activeQuiz.students" size="small">
                    <el-table-column label="学生" min-width="160">
                      <template #default="{ row }">{{ row.username || row.email }}</template>
                    </el-table-column>
                    <el-table-column label="得分率" width="110">
                      <template #default="{ row }">{{ percent(row.score_ratio, 1) }}</template>
                    </el-table-column>
                    <el-table-column label="折算分" width="100">
                      <template #default="{ row }">{{ row.final_score ?? '—' }}</template>
                    </el-table-column>
                  </el-table>
                  <div class="sub-title">题目正确率与错误选项分布</div>
                  <el-table :data="activeQuiz.questions" size="small">
                    <el-table-column label="题目" min-width="240">
                      <template #default="{ row }">
                        <div>{{ row.stem }}</div>
                        <div class="mm-muted small">
                          {{ QUESTION_TYPE_LABELS[row.question_type] ?? row.question_type }} · {{ row.points }} 分
                        </div>
                      </template>
                    </el-table-column>
                    <el-table-column label="作答人数" width="90">
                      <template #default="{ row }">{{ row.answered_count }}</template>
                    </el-table-column>
                    <el-table-column label="正确率" width="100">
                      <template #default="{ row }">
                        <el-tag
                          v-if="row.correct_rate !== null"
                          size="small"
                          :type="row.correct_rate < 0.6 ? 'danger' : 'success'"
                          effect="plain"
                        >
                          {{ percent(row.correct_rate) }}
                        </el-tag>
                        <span v-else class="mm-muted">—</span>
                      </template>
                    </el-table-column>
                    <el-table-column label="错误选项分布" min-width="160">
                      <template #default="{ row }">
                        <span v-if="!row.wrong_option_distribution.length" class="mm-muted">—</span>
                        <el-tag
                          v-for="opt in row.wrong_option_distribution"
                          :key="opt.answer"
                          size="small"
                          type="danger"
                          effect="plain"
                          class="opt-tag"
                        >
                          {{ opt.answer }} × {{ opt.count }}
                        </el-tag>
                      </template>
                    </el-table-column>
                    <el-table-column label="评分要点覆盖" min-width="220">
                      <template #default="{ row }">
                        <template v-if="row.has_rubric_feedback">
                          <div v-for="point in row.rubric_matched_points" :key="`m-${point.point}`" class="small">
                            命中：{{ point.point }}（{{ point.count }}）
                          </div>
                          <div v-for="point in row.rubric_missing_points" :key="`x-${point.point}`" class="small miss">
                            缺失：{{ point.point }}（{{ point.count }}）
                          </div>
                        </template>
                        <span v-else class="mm-muted">—</span>
                      </template>
                    </el-table-column>
                  </el-table>
                </template>
                <template v-if="highErrorQuestions.length">
                  <div class="sub-title">班级错误率较高题目</div>
                  <div class="tag-list">
                    <el-tag
                      v-for="item in highErrorQuestions"
                      :key="`${item.task_id}-${item.quiz_item_id}`"
                      type="danger"
                      effect="plain"
                    >
                      {{ item.task_title }}：{{ item.stem.slice(0, 24) }}（正确率 {{ percent(item.correct_rate) }}）
                    </el-tag>
                  </div>
                </template>
              </template>
            </el-card>

            <el-card shadow="never" class="block">
              <template #header><span>三、知识点掌握情况</span></template>
              <el-empty v-if="!knowledgeAnalytics?.has_data" description="暂无知识点分析数据" :image-size="60" />
              <template v-else>
                <div v-if="knowledgeAnalytics.focus_chapters.length" class="focus-box">
                  <div class="sub-title">建议重点复习章节</div>
                  <div v-for="item in knowledgeAnalytics.focus_chapters" :key="item.kp_id" class="focus-item">
                    <div>
                      <b>{{ item.kp_code }} {{ item.kp_title }}</b>
                      <span class="mm-muted small"> 第 {{ item.chapter_no ?? '—' }} 章</span>
                    </div>
                    <div class="mm-muted small">{{ item.reason }}</div>
                  </div>
                </div>
                <el-table :data="knowledgeAnalytics.knowledge_points" size="small">
                  <el-table-column label="知识点" min-width="190">
                    <template #default="{ row }">
                      {{ row.kp_code }} {{ row.kp_title }}
                    </template>
                  </el-table-column>
                  <el-table-column label="章节任务完成率" width="130">
                    <template #default="{ row }">{{ percent(row.chapter_completion_rate) }}</template>
                  </el-table-column>
                  <el-table-column label="测验/作业作答" width="120">
                    <template #default="{ row }">{{ row.quiz_and_assignment_answered }}</template>
                  </el-table-column>
                  <el-table-column label="正确率" width="90">
                    <template #default="{ row }">{{ percent(row.accuracy) }}</template>
                  </el-table-column>
                  <el-table-column label="平均得分率" width="110">
                    <template #default="{ row }">{{ percent(row.avg_score_ratio, 1) }}</template>
                  </el-table-column>
                  <el-table-column label="状态" width="90">
                    <template #default="{ row }">
                      <el-tag v-if="row.weak" size="small" type="danger" effect="plain">薄弱</el-tag>
                      <el-tag v-else size="small" type="success" effect="plain">正常</el-tag>
                    </template>
                  </el-table-column>
                </el-table>
                <div class="sub-title">学生个体差异</div>
                <el-table :data="knowledgeAnalytics.student_differences" size="small">
                  <el-table-column label="学生" min-width="160">
                    <template #default="{ row }">{{ row.username || row.email }}</template>
                  </el-table-column>
                  <el-table-column label="任务完成" width="110">
                    <template #default="{ row }">{{ row.completed_tasks }} / {{ row.expected_tasks }}</template>
                  </el-table-column>
                  <el-table-column label="平均得分率" width="110">
                    <template #default="{ row }">{{ percent(row.avg_score_ratio, 1) }}</template>
                  </el-table-column>
                  <el-table-column label="薄弱知识点" min-width="220">
                    <template #default="{ row }">
                      <template v-if="row.weak_kp_titles?.length">
                        <el-tag
                          v-for="title in row.weak_kp_titles"
                          :key="title"
                          size="small"
                          type="warning"
                          effect="plain"
                          class="opt-tag"
                        >
                          {{ title }}
                        </el-tag>
                      </template>
                      <span v-else class="mm-muted">暂无</span>
                    </template>
                  </el-table-column>
                </el-table>
              </template>
            </el-card>
          </div>
        </el-tab-pane>

        <!-- 教师成员 -->
        <el-tab-pane label="教师成员" name="teachers">
          <el-card shadow="never" class="block">
            <div class="toolbar">
              <span class="mm-muted">主讲 / 任课 / 助教均为教学班内身份，不改变全局角色与课程知识库权限</span>
              <div class="spacer" />
              <el-button v-if="canManage && !isArchived" type="primary" plain @click="openAssignTeacher">
                分配教师
              </el-button>
            </div>
            <el-table :data="activeTeachers" size="small" empty-text="暂无有效教师">
              <el-table-column label="教师" min-width="180">
                <template #default="{ row }">
                  <div>{{ row.username || '未设置姓名' }}</div>
                  <div class="mm-muted small">{{ row.email }}</div>
                </template>
              </el-table-column>
              <el-table-column label="教学角色" width="150">
                <template #default="{ row }">
                  <el-select
                    v-if="canManage && !isArchived"
                    :model-value="row.teaching_role"
                    size="small"
                    style="width: 110px"
                    @change="changeTeacherRole(row, String($event))"
                  >
                    <el-option label="主讲" value="lead" />
                    <el-option label="任课" value="instructor" />
                    <el-option label="助教" value="assistant" />
                  </el-select>
                  <el-tag v-else size="small" effect="plain">
                    {{ TEACHING_ROLE_LABELS[row.teaching_role] ?? row.teaching_role }}
                  </el-tag>
                </template>
              </el-table-column>
              <el-table-column label="分配时间" width="170">
                <template #default="{ row }">{{ formatDateTime(row.assigned_at) }}</template>
              </el-table-column>
              <el-table-column label="操作" width="100">
                <template #default="{ row }">
                  <el-button
                    v-if="canManage && !isArchived"
                    text
                    size="small"
                    type="danger"
                    @click="removeTeacher(row)"
                  >
                    移除
                  </el-button>
                </template>
              </el-table-column>
            </el-table>

            <template v-if="historyTeachers.length">
              <div class="sub-title">历史教师分配记录</div>
              <el-table :data="historyTeachers" size="small">
                <el-table-column label="教师" min-width="180">
                  <template #default="{ row }">{{ row.username || row.email }}（{{ row.email }}）</template>
                </el-table-column>
                <el-table-column label="角色" width="100">
                  <template #default="{ row }">{{ TEACHING_ROLE_LABELS[row.teaching_role] ?? row.teaching_role }}</template>
                </el-table-column>
                <el-table-column label="分配时间" width="170">
                  <template #default="{ row }">{{ formatDateTime(row.assigned_at) }}</template>
                </el-table-column>
                <el-table-column label="结束时间" width="170">
                  <template #default="{ row }">{{ formatDateTime(row.ended_at) }}</template>
                </el-table-column>
              </el-table>
            </template>
          </el-card>
        </el-tab-pane>
      </el-tabs>
    </template>
    <el-empty :image-size="48" v-else description="教学班不存在或无权查看" />

    <!-- 添加学生 -->
    <el-dialog v-model="addStudentVisible" title="手动添加学生" width="520px">
      <div class="dialog-search">
        <el-input
          v-model="studentKeyword"
          placeholder="按姓名/邮箱/ID 搜索学生"
          clearable
          @keyup.enter="searchStudents"
        />
        <el-button :loading="searchingStudents" @click="searchStudents">搜索</el-button>
      </div>
      <el-select v-model="selectedStudentId" filterable placeholder="选择学生" style="width: 100%; margin-top: 12px">
        <el-option
          v-for="user in studentCandidates"
          :key="user.id"
          :label="`${user.username || '未设置姓名'}（${user.email}）`"
          :value="user.id"
        />
      </el-select>
      <template #footer>
        <el-button @click="addStudentVisible = false">取消</el-button>
        <el-button type="primary" @click="confirmAddStudent">添加</el-button>
      </template>
    </el-dialog>

    <!-- 关联行政班 -->
    <el-dialog v-model="linkCohortVisible" title="关联行政班" width="480px">
      <p class="mm-muted dialog-hint">
        关联后会把该行政班当前在班学生批量加入教学班形成名单快照；此后行政班名单变化不会自动改变教学班名单，可在此主动同步新增。
      </p>
      <el-select v-model="linkCohortId" filterable placeholder="选择行政班" style="width: 100%">
        <el-option
          v-for="cohort in availableLinkCohorts"
          :key="cohort.id"
          :label="`${cohort.name}（${cohort.cohort_code}，${cohort.member_count} 人）`"
          :value="cohort.id"
        />
      </el-select>
      <template #footer>
        <el-button @click="linkCohortVisible = false">取消</el-button>
        <el-button type="primary" @click="linkCohort">关联并导入</el-button>
      </template>
    </el-dialog>

    <!-- 学生学习情况 -->
    <el-dialog v-model="performanceVisible" title="学生本教学班学习情况" width="760px">
      <div v-loading="performanceLoading">
        <template v-if="performance">
          <div class="perf-head">
            <b>{{ performance.student.username || performance.student.email }}</b>
            <span class="mm-muted">{{ performance.student.email }}</span>
            <el-tag size="small" effect="plain" class="ml8">
              加入来源：{{ ENROLLMENT_SOURCE_LABELS[performance.membership.enrollment_source] ?? performance.membership.enrollment_source }}
            </el-tag>
          </div>
          <div class="mini-stats">
            <div><b>{{ performance.summary.completed_tasks }} / {{ performance.summary.expected_tasks }}</b><span>完成任务</span></div>
            <div><b>{{ percent(performance.summary.completion_rate) }}</b><span>任务完成率</span></div>
            <div><b>{{ percent(performance.summary.avg_score_ratio, 1) }}</b><span>平均得分率</span></div>
          </div>
          <el-table :data="performance.tasks" size="small">
            <el-table-column prop="title" label="任务" min-width="160" />
            <el-table-column label="类型" width="90">
              <template #default="{ row }">{{ taskTypeLabel(row.task_type) }}</template>
            </el-table-column>
            <el-table-column label="状态" width="90">
              <template #default="{ row }">{{ STUDENT_TASK_STATUS_LABELS[row.participation_status] ?? row.participation_status }}</template>
            </el-table-column>
            <el-table-column label="成绩" width="110">
              <template #default="{ row }">
                <span v-if="row.final_score !== null">{{ row.final_score }} / {{ row.total_points }}</span>
                <span v-else class="mm-muted">—</span>
              </template>
            </el-table-column>
            <el-table-column label="截止" width="160">
              <template #default="{ row }">{{ formatDateTime(row.due_at) }}</template>
            </el-table-column>
          </el-table>
          <template v-if="performance.knowledge_points?.length">
            <div class="sub-title">本班知识点表现</div>
            <el-table :data="performance.knowledge_points" size="small">
              <el-table-column label="知识点" min-width="160">
                <template #default="{ row }">{{ row.kp_code }} {{ row.kp_title }}</template>
              </el-table-column>
              <el-table-column prop="answered" label="作答" width="70" />
              <el-table-column label="正确率" width="90">
                <template #default="{ row }">{{ percent(row.accuracy) }}</template>
              </el-table-column>
              <el-table-column label="平均得分率" width="110">
                <template #default="{ row }">{{ percent(row.avg_score_ratio, 1) }}</template>
              </el-table-column>
            </el-table>
          </template>
        </template>
      </div>
    </el-dialog>

    <!-- 任务学生状态 -->
    <el-dialog v-model="taskStatsVisible" :title="`任务完成情况：${activeTaskStats?.title ?? ''}`" width="780px">
      <template v-if="activeTaskStats">
        <div class="mini-stats">
          <div><b>{{ activeTaskStats.expected }}</b><span>应完成</span></div>
          <div><b>{{ activeTaskStats.completed }}</b><span>已完成</span></div>
          <div><b>{{ activeTaskStats.submitted }}</b><span>已提交</span></div>
          <div><b>{{ activeTaskStats.not_submitted }}</b><span>未提交</span></div>
          <div><b>{{ activeTaskStats.overdue }}</b><span>逾期</span></div>
          <div><b>{{ percent(activeTaskStats.avg_score_ratio, 1) }}</b><span>平均得分率</span></div>
        </div>
        <el-table :data="activeTaskStats.students" size="small">
          <el-table-column label="学生" min-width="160">
            <template #default="{ row }">{{ row.username || row.email }}</template>
          </el-table-column>
          <el-table-column label="参与状态" width="110">
            <template #default="{ row }">
              {{ STUDENT_TASK_STATUS_LABELS[row.participation_status] ?? row.participation_status }}
            </template>
          </el-table-column>
          <el-table-column label="提交次数" width="85">
            <template #default="{ row }">{{ row.submission_count }}</template>
          </el-table-column>
          <el-table-column label="成绩" width="110">
            <template #default="{ row }">
              <span v-if="row.final_score !== null">{{ row.final_score }} / {{ row.total_points }}</span>
              <span v-else class="mm-muted">—</span>
            </template>
          </el-table-column>
          <el-table-column label="逾期" width="70">
            <template #default="{ row }">
              <el-tag v-if="row.overdue" size="small" type="danger" effect="plain">逾期</el-tag>
              <span v-else class="mm-muted">—</span>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="110">
            <template #default="{ row }">
              <el-button
                v-if="row.latest_submission_id"
                text
                size="small"
                type="primary"
                @click="router.push({ name: 'teach-submission', params: { submissionId: row.latest_submission_id } })"
              >
                查看提交
              </el-button>
            </template>
          </el-table-column>
        </el-table>
      </template>
    </el-dialog>

    <!-- 分配教师 -->
    <el-dialog v-model="assignTeacherVisible" title="分配任课教师 / 助教" width="520px">
      <div class="dialog-search">
        <el-input
          v-model="teacherKeyword"
          placeholder="按姓名/邮箱搜索教师"
          clearable
          @keyup.enter="searchTeachers"
        />
        <el-button @click="searchTeachers">搜索</el-button>
      </div>
      <el-select v-model="assignForm.teacher_id" filterable placeholder="选择教师" style="width: 100%; margin-top: 12px">
        <el-option
          v-for="user in teacherCandidates"
          :key="user.id"
          :label="`${user.username || '未设置姓名'}（${user.email}）`"
          :value="user.id"
        />
      </el-select>
      <el-form label-width="90px" style="margin-top: 14px">
        <el-form-item label="教学角色">
          <el-radio-group v-model="assignForm.teaching_role">
            <el-radio value="lead">主讲</el-radio>
            <el-radio value="instructor">任课</el-radio>
            <el-radio value="assistant">助教</el-radio>
          </el-radio-group>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="assignTeacherVisible = false">取消</el-button>
        <el-button type="primary" @click="confirmAssignTeacher">分配</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.title-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.sub-inline {
  font-size: 12.5px;
}
.header-actions {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}
.invite-code {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12.5px;
}
.invite-code code {
  background: var(--mm-surface-subtle);
  border-radius: 6px;
  padding: 2px 8px;
  font-family: 'JetBrains Mono', monospace;
  letter-spacing: 0.5px;
}
.role-alert {
  margin-bottom: 12px;
}
.class-tabs {
  background: transparent;
}
.block {
  margin-bottom: 16px;
  border-radius: var(--mm-radius);
}
.info-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px 16px;
  font-size: 13px;
}
.description {
  margin: 14px 0 0;
  color: var(--mm-text);
  white-space: pre-wrap;
}
.mini-stats {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  margin-bottom: 14px;
}
.mini-stats > div {
  flex: 1 1 110px;
  background: var(--mm-surface-subtle);
  border: 1px solid var(--mm-border);
  border-radius: 8px;
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.mini-stats b {
  font-size: 20px;
  font-weight: 600;
}
.mini-stats b.warn {
  color: var(--mm-warning);
}
.mini-stats span {
  font-size: 12px;
  color: var(--mm-muted);
}
.quick-links {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
}
.cohort-row {
  display: flex;
  justify-content: space-between;
  padding: 6px 0;
  border-bottom: 1px dashed var(--mm-border);
  font-size: 13px;
}
.toolbar {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 12px;
  flex-wrap: wrap;
}
.spacer {
  flex: 1;
}
.cohort-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  background: var(--mm-surface-subtle);
  border: 1px solid var(--mm-border);
  border-radius: 8px;
  padding: 8px 12px;
  margin-bottom: 12px;
  font-size: 12.5px;
}
.cohort-chip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  background: var(--mm-surface);
  border: 1px solid var(--mm-border);
  border-radius: 999px;
  padding: 2px 6px 2px 10px;
}
.small {
  font-size: 12px;
}
.task-title {
  font-weight: 500;
}
.quiz-tabs {
  margin-bottom: 12px;
}
.sub-title {
  font-weight: 600;
  font-size: 13px;
  margin: 16px 0 8px;
}
.opt-tag {
  margin: 0 6px 6px 0;
}
.miss {
  color: var(--mm-danger);
}
.focus-box {
  background: var(--mm-surface)7ed;
  border: 1px solid var(--mm-warning-border);
  border-radius: 8px;
  padding: 10px 14px;
  margin-bottom: 14px;
}
.focus-item {
  padding: 6px 0;
  border-bottom: 1px dashed var(--mm-warning-border);
}
.focus-item:last-child {
  border-bottom: none;
}
.dialog-search {
  display: flex;
  gap: 8px;
}
.dialog-hint {
  font-size: 12.5px;
  margin: 0 0 12px;
}
.perf-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 12px;
  flex-wrap: wrap;
}
.ml8 {
  margin-left: 8px;
}
@media (max-width: 900px) {
  .info-grid {
    grid-template-columns: 1fr;
  }
}
</style>
