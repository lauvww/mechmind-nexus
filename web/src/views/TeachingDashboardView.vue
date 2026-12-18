<script setup lang="ts">
/** 教师教学工作台：学期选择、真实统计、我的教学班与最近教学活动。 */
import { computed, onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import * as teachingApi from '@/api/teaching'
import * as coursesApi from '@/api/courses'
import { useAuthStore } from '@/stores/auth'
import { formatDateTime } from '@/utils/format'
import {
  TEACHING_ROLE_LABELS,
  offeringStatusLabel,
  statusTagType,
} from '@/utils/teaching'
import type { Offering, TeachingOverview, TeachingTerm } from '@/api/teaching'
import type { Course } from '@/api/types'
import PageHeader from '@/components/ui/PageHeader.vue'
import EmptyState from '@/components/ui/EmptyState.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import StatusBadge from '@/components/ui/StatusBadge.vue'

const router = useRouter()
const auth = useAuthStore()

const terms = ref<TeachingTerm[]>([])
const overview = ref<TeachingOverview | null>(null)
const offerings = ref<Offering[]>([])
const courses = ref<Course[]>([])
const selectedTermId = ref<number | null>(null)
const loading = ref(false)
const loadError = ref('')

const dialogVisible = ref(false)
const submitting = ref(false)
const form = reactive({
  course_uuid: '',
  term_id: null as number | null,
  section_name: '',
  name: '',
  description: '',
  start_date: '',
  end_date: '',
})

const currentTerm = computed(() => overview.value?.current_term ?? null)
const selectedTerm = computed(() => terms.value.find((row) => row.id === selectedTermId.value) ?? null)
const hasTerm = computed(() => selectedTerm.value !== null)
const activeTermLabel = computed(() => {
  const term = selectedTerm.value
  return term ? `${term.academic_year} ${term.term_name}` : '未选择学期'
})
const availableCourses = computed(() =>
  courses.value.filter((row) => auth.isAdmin || row.status === 'published'),
)

const stats = computed(() => [
  { label: '负责教学班', value: overview.value?.offering_count, hint: activeTermLabel.value, tone: '' },
  { label: '教学班学生总数', value: overview.value?.student_count, hint: '当前学期有效成员去重', tone: '' },
  { label: '待批改作业', value: overview.value?.pending_grading_count, hint: '需要教师确认成绩', tone: 'warning' },
  { label: '未关停教学任务', value: overview.value?.open_task_count, hint: '进行中的已发布任务', tone: '' },
])

onMounted(async () => {
  await loadTerms()
  if (!selectedTermId.value && terms.value.length) {
    selectedTermId.value = currentTerm.value?.id ?? terms.value.find((t) => t.status === 'active')?.id ?? terms.value[0].id
  }
  await refreshAll()
  void loadCourses()
})

async function loadTerms(): Promise<void> {
  try {
    terms.value = await teachingApi.listTerms()
  } catch {
    terms.value = []
  }
}

async function refreshAll(): Promise<void> {
  loadError.value = ''
  loading.value = true
  try {
    const [ov, offs] = await Promise.all([
      teachingApi.getTeachingOverview(selectedTermId.value ?? undefined),
      selectedTermId.value
        ? teachingApi.listOfferings({ term_id: selectedTermId.value })
        : Promise.resolve([] as Offering[]),
    ])
    overview.value = ov
    offerings.value = offs
  } catch (error) {
    loadError.value = (error as Error).message || '教学工作台数据暂时无法加载。'
    overview.value = null
  } finally {
    loading.value = false
  }
}

async function loadCourses(): Promise<void> {
  try {
    courses.value = await coursesApi.listCourses()
  } catch {
    courses.value = []
  }
}

async function changeTerm(): Promise<void> {
  await refreshAll()
}

function openCreate(): void {
  form.course_uuid = availableCourses.value[0]?.course_uuid ?? ''
  form.term_id = selectedTermId.value ?? terms.value.find((t) => t.status === 'active')?.id ?? null
  form.section_name = ''
  form.name = ''
  form.description = ''
  form.start_date = ''
  form.end_date = ''
  dialogVisible.value = true
}

async function submitCreate(): Promise<void> {
  if (!form.course_uuid || !form.term_id || !form.section_name.trim()) {
    ElMessage.warning('请选择课程、学期并填写班次')
    return
  }
  submitting.value = true
  try {
    const created = await teachingApi.createOffering({
      course_uuid: form.course_uuid,
      term_id: form.term_id,
      section_name: form.section_name.trim(),
      name: form.name.trim(),
      description: form.description.trim(),
      start_date: form.start_date || null,
      end_date: form.end_date || null,
    })
    ElMessage.success('教学班已创建')
    dialogVisible.value = false
    await refreshAll()
    void router.push({ name: 'teach-class', params: { offeringId: created.id } })
  } catch {
    // 拦截器提示原因
  } finally {
    submitting.value = false
  }
}

function openOffering(offering: Offering): void {
  void router.push({ name: 'teach-class', params: { offeringId: offering.id } })
}

function cohortSource(offering: Offering): string {
  if (!offering.cohorts?.length) return '手动组班'
  return offering.cohorts.map((row) => row.name).join('、')
}
</script>

<template>
  <div class="mm-page teaching-dashboard">
    <PageHeader
      eyebrow="教学管理"
      title="教学工作台"
      subtitle="围绕学期与教学班组织教学任务、作业批改与学习分析；统计仅展示所选学期的真实记录。"
    >
      <template #actions>
        <el-button type="primary" @click="openCreate"><el-icon><Plus /></el-icon> 新建教学班</el-button>
      </template>
    </PageHeader>

    <section class="term-bar">
      <label class="term-label" for="dash-term">查看学期</label>
      <el-select
        id="dash-term"
        v-model="selectedTermId"
        placeholder="请选择学期"
        style="width: 280px"
        :disabled="!terms.length"
        @change="changeTerm"
      >
        <el-option
          v-for="term in terms"
          :key="term.id"
          :label="`${term.academic_year} ${term.term_name}（${term.status === 'active' ? '当前' : term.status === 'archived' ? '已归档' : term.status}）`"
          :value="term.id"
        />
      </el-select>
      <span v-if="selectedTerm" class="term-hint">
        {{ currentTerm && currentTerm.id === selectedTermId ? '当前学期' : '已选学期' }}：{{ activeTermLabel }}
      </span>
      <span v-else-if="terms.length" class="term-hint">请先选择学期后查看统计与教学班。</span>
      <span v-else class="term-hint">当前还没有学期，请联系管理员在「行政班与学期」中创建。</span>
    </section>

    <ErrorState v-if="loadError" title="教学工作台数据暂时无法加载" :message="loadError" @retry="refreshAll" />

    <template v-else>
      <section class="stat-grid" aria-label="所选学期统计">
        <article v-for="item in stats" :key="item.label" class="stat-card">
          <span class="stat-label">{{ item.label }}</span>
          <b class="stat-value mm-num" :class="item.tone">
            {{ hasTerm ? (item.value ?? '—') : '—' }}
          </b>
          <span class="stat-sub">{{ hasTerm ? item.hint : '选择学期后显示' }}</span>
        </article>
      </section>

      <div v-if="!hasTerm" class="term-prompt">
        <EmptyState
          title="尚未选择学期"
          :description="terms.length ? '请先在上方选择一个学期，再查看教学班与教学概况。' : '管理员创建并启用学期后，这里会显示你的教学班与教学概况。'"
          tone="select"
        >
          <el-button v-if="auth.isAdmin" type="primary" @click="router.push({ name: 'system-cohorts' })">前往行政班与学期</el-button>
        </EmptyState>
      </div>

      <div v-else class="dashboard-columns">
        <section class="panel-section classes-panel">
          <header class="panel-head">
            <div>
              <h2>我的教学班</h2>
              <span class="mm-muted">{{ activeTermLabel }} · {{ offerings.length }} 个教学班</span>
            </div>
            <el-button text type="primary" size="small" @click="refreshAll">刷新</el-button>
          </header>
          <div v-if="loading" class="panel-pad"><el-skeleton :rows="4" animated /></div>
          <EmptyState
            v-else-if="!offerings.length"
            title="该学期还没有教学班"
            description="点击右上角「新建教学班」，选择课程、学期与班次开始。"
            tone="empty"
          />
          <div v-else class="offering-list">
            <article v-for="offering in offerings" :key="offering.id" class="offering-row">
              <div class="offering-main">
                <div class="offering-title-row">
                  <span class="offering-course">{{ offering.course_name }}</span>
                  <StatusBadge
                    :label="offeringStatusLabel(offering.status)"
                    :tone="offering.status === 'active' ? 'success' : 'neutral'"
                    size="small"
                  />
                </div>
                <div class="offering-name">{{ offering.name }}</div>
                <div class="offering-meta">
                  <span>学期：{{ offering.term ? `${offering.term.academic_year} ${offering.term.term_name}` : '—' }}</span>
                  <span>行政班来源：{{ cohortSource(offering) }}</span>
                  <span>学生 {{ offering.member_count }} 人</span>
                  <span>班次 {{ offering.section_name }}</span>
                </div>
                <div class="offering-teachers">
                  任课教师：{{ offering.teachers.map((t) => `${t.username || t.email}（${TEACHING_ROLE_LABELS[t.teaching_role] ?? t.teaching_role}）`).join('、') || '—' }}
                </div>
              </div>
              <div class="offering-action">
                <el-button type="primary" plain size="small" @click="openOffering(offering)">进入教学班</el-button>
              </div>
            </article>
          </div>
        </section>

        <aside class="panel-section activity-panel">
          <header class="panel-head">
            <h2>最近教学活动</h2>
          </header>
          <div class="panel-pad">
            <p v-if="!overview?.recent_activities?.length" class="activity-empty">
              暂无最近发布、提交或批改活动；有实际记录后会显示在这里。
            </p>
            <div v-else class="activity-list">
              <div v-for="(item, index) in overview.recent_activities" :key="index" class="activity-item">
                <StatusBadge
                  :label="item.kind === 'submission' ? '提交' : '发布'"
                  :tone="item.kind === 'submission' ? 'warning' : 'success'"
                  size="small"
                />
                <div class="activity-body">
                  <div class="activity-title">{{ item.title }}</div>
                  <div class="activity-meta">{{ item.offering_name }} · {{ formatDateTime(item.at) }}</div>
                </div>
              </div>
            </div>
          </div>
        </aside>
      </div>
    </template>

    <el-dialog v-model="dialogVisible" title="新建教学班" width="560px" destroy-on-close>
      <el-form label-position="top" @submit.prevent="submitCreate">
        <div class="dialog-grid">
          <el-form-item label="课程" required>
            <el-select v-model="form.course_uuid" filterable placeholder="选择已发布课程" style="width: 100%">
              <el-option
                v-for="course in availableCourses"
                :key="course.course_uuid"
                :label="`${course.name}${course.status === 'published' ? '' : '（未发布）'}`"
                :value="course.course_uuid"
              />
            </el-select>
          </el-form-item>
          <el-form-item label="学期" required>
            <el-select v-model="form.term_id" placeholder="选择学期" style="width: 100%">
              <el-option
                v-for="term in terms"
                :key="term.id"
                :label="`${term.academic_year} ${term.term_name}`"
                :value="term.id"
                :disabled="term.status === 'archived' || term.status === 'completed'"
              />
            </el-select>
          </el-form-item>
          <el-form-item label="班次" required>
            <el-input v-model="form.section_name" placeholder="例如 01班 / 机械设计A班" maxlength="64" />
          </el-form-item>
          <el-form-item label="教学班名称">
            <el-input v-model="form.name" placeholder="留空则使用「课程名 + 班次」" maxlength="200" />
          </el-form-item>
          <el-form-item label="说明" class="span2">
            <el-input v-model="form.description" type="textarea" :rows="2" maxlength="4000" />
          </el-form-item>
          <el-form-item label="开始日期">
            <el-date-picker v-model="form.start_date" type="date" value-format="YYYY-MM-DD" placeholder="可选" style="width: 100%" />
          </el-form-item>
          <el-form-item label="结束日期">
            <el-date-picker v-model="form.end_date" type="date" value-format="YYYY-MM-DD" placeholder="可选" style="width: 100%" />
          </el-form-item>
        </div>
      </el-form>
      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="submitting" @click="submitCreate">创建</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.term-bar {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  padding: 12px 16px;
  margin-bottom: 16px;
  background: var(--mm-surface);
  border: 1px solid var(--mm-border);
  border-radius: var(--mm-radius-panel);
}

.term-label {
  font-size: 13px;
  font-weight: 600;
  color: var(--mm-text-secondary);
}

.term-hint {
  font-size: 12.5px;
  color: var(--mm-text-muted);
}

.stat-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 12px;
  margin-bottom: 16px;
}

.stat-card {
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 14px 16px;
  background: var(--mm-surface);
  border: 1px solid var(--mm-border);
  border-radius: var(--mm-radius-panel);
}

.stat-label {
  font-size: 12.5px;
  color: var(--mm-text-secondary);
}

.stat-value {
  font-size: 28px;
  font-weight: 600;
  line-height: 1.25;
  color: var(--mm-text);
}

.stat-value.warning {
  color: var(--mm-warning);
}

.stat-sub {
  font-size: 11.5px;
  color: var(--mm-text-muted);
}

.term-prompt {
  background: var(--mm-surface);
  border: 1px solid var(--mm-border);
  border-radius: var(--mm-radius-panel);
}

.dashboard-columns {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 320px;
  gap: 16px;
  align-items: start;
}

.classes-panel,
.activity-panel {
  padding: 0;
  overflow: hidden;
}

.panel-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 12px 16px;
  border-bottom: 1px solid var(--mm-border);
}

.panel-head h2 {
  margin: 0 0 2px;
  font-size: 15px;
  font-weight: 600;
}

.panel-head .mm-muted {
  font-size: 12px;
}

.panel-pad {
  padding: 14px 16px;
}

.offering-list {
  display: flex;
  flex-direction: column;
}

.offering-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 14px 16px;
  border-bottom: 1px solid var(--el-border-color-lighter);
}

.offering-row:last-child {
  border-bottom: none;
}

.offering-main {
  min-width: 0;
}

.offering-title-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.offering-course {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--mm-text);
}

.offering-name {
  margin-top: 2px;
  font-size: 12.5px;
  color: var(--mm-text-secondary);
}

.offering-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 14px;
  margin-top: 6px;
  font-size: 12px;
  color: var(--mm-text-muted);
}

.offering-teachers {
  margin-top: 3px;
  font-size: 12px;
  color: var(--mm-text-secondary);
}

.offering-action {
  flex: none;
}

.activity-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.activity-item {
  display: flex;
  align-items: flex-start;
  gap: 8px;
}

.activity-body {
  min-width: 0;
}

.activity-title {
  font-size: 12.5px;
  font-weight: 500;
  color: var(--mm-text);
  line-height: 1.5;
}

.activity-meta {
  font-size: 11.5px;
  color: var(--mm-text-muted);
}

.activity-empty {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.7;
  color: var(--mm-text-muted);
}

.dialog-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 0 14px;
}

.span2 {
  grid-column: 1 / -1;
}

@media (max-width: 1080px) {
  .dashboard-columns {
    grid-template-columns: 1fr;
  }
}

@media (max-width: 760px) {
  .stat-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .dialog-grid {
    grid-template-columns: 1fr;
  }
  .offering-row {
    flex-direction: column;
    align-items: flex-start;
  }
}
</style>
