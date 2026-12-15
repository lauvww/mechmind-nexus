<script setup lang="ts">
/**
 * 教师教学工作台：当前学期概览 + 我的教学班卡片 + 新建教学班。
 * 所有数据来自后端真实记录；支持切换学期查看历史教学班。
 */
import { computed, onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import * as teachingApi from '@/api/teaching'
import * as coursesApi from '@/api/courses'
import { useAuthStore } from '@/stores/auth'
import { formatDateTime } from '@/utils/format'
import {
  ENROLLMENT_SOURCE_LABELS,
  OFFERING_STATUS_LABELS,
  TEACHING_ROLE_LABELS,
  offeringStatusLabel,
  statusTagType,
} from '@/utils/teaching'
import type { Offering, TeachingOverview, TeachingTerm } from '@/api/teaching'
import type { Course } from '@/api/types'

const router = useRouter()
const auth = useAuthStore()

const terms = ref<TeachingTerm[]>([])
const overview = ref<TeachingOverview | null>(null)
const offerings = ref<Offering[]>([])
const courses = ref<Course[]>([])
const selectedTermId = ref<number | null>(null)
const loading = ref(false)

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
const activeTermLabel = computed(() => {
  const term = terms.value.find((row) => row.id === selectedTermId.value)
  return term ? `${term.academic_year} ${term.term_name}` : '未选择学期'
})
const availableCourses = computed(() =>
  courses.value.filter((row) => auth.isAdmin || row.status === 'published'),
)

onMounted(async () => {
  await loadTerms()
  await Promise.all([loadOverview(), loadOfferings(), loadCourses()])
  if (!selectedTermId.value && terms.value.length) {
    selectedTermId.value = currentTerm.value?.id ?? terms.value[0].id
    await Promise.all([loadOverview(), loadOfferings()])
  }
})

async function loadTerms(): Promise<void> {
  try {
    terms.value = await teachingApi.listTerms()
  } catch {
    terms.value = []
  }
}

async function loadOverview(): Promise<void> {
  try {
    overview.value = await teachingApi.getTeachingOverview(selectedTermId.value ?? undefined)
  } catch {
    overview.value = null
  }
}

async function loadOfferings(): Promise<void> {
  loading.value = true
  try {
    offerings.value = await teachingApi.listOfferings({
      term_id: selectedTermId.value ?? undefined,
    })
  } catch {
    offerings.value = []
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
  await Promise.all([loadOverview(), loadOfferings()])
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
    await Promise.all([loadOverview(), loadOfferings()])
    router.push({ name: 'teaching-class', params: { offeringId: created.id } })
  } finally {
    submitting.value = false
  }
}

function openOffering(offering: Offering): void {
  router.push({ name: 'teaching-class', params: { offeringId: offering.id } })
}

function cohortSource(offering: Offering): string {
  if (!offering.cohorts?.length) return '手动组班'
  return offering.cohorts.map((row) => row.name).join('、')
}
</script>

<template>
  <div class="mm-page">
    <div class="mm-page-title">
      <div class="title-row">
        <h2>教学工作台</h2>
        <span class="mm-muted sub-inline">围绕学期与教学班组织教学任务、批改与学习分析</span>
      </div>
      <el-button type="primary" @click="openCreate">新建教学班</el-button>
    </div>

    <el-card shadow="never" class="block term-bar">
      <div class="term-row">
        <span class="mm-muted">查看学期</span>
        <el-select
          v-model="selectedTermId"
          placeholder="选择学期"
          style="width: 280px"
          @change="changeTerm"
        >
          <el-option
            v-for="term in terms"
            :key="term.id"
            :label="`${term.academic_year} ${term.term_name}（${term.status}）`"
            :value="term.id"
          />
        </el-select>
        <span v-if="currentTerm && currentTerm.id === selectedTermId" class="mm-muted hint">
          当前学期：{{ currentTerm.academic_year }} {{ currentTerm.term_name }}
        </span>
        <span v-else class="mm-muted hint">{{ activeTermLabel }}</span>
      </div>
    </el-card>

    <div class="stat-grid">
      <el-card shadow="never" class="stat-card">
        <div class="stat-label">负责教学班</div>
        <div class="stat-value">{{ overview?.offering_count ?? 0 }}</div>
        <div class="mm-muted stat-sub">{{ activeTermLabel }}</div>
      </el-card>
      <el-card shadow="never" class="stat-card">
        <div class="stat-label">教学班学生总数</div>
        <div class="stat-value">{{ overview?.student_count ?? 0 }}</div>
        <div class="mm-muted stat-sub">当前学期有效成员去重</div>
      </el-card>
      <el-card shadow="never" class="stat-card">
        <div class="stat-label">待批改作业</div>
        <div class="stat-value warning">{{ overview?.pending_grading_count ?? 0 }}</div>
        <div class="mm-muted stat-sub">需要教师确认成绩</div>
      </el-card>
      <el-card shadow="never" class="stat-card">
        <div class="stat-label">未关停教学任务</div>
        <div class="stat-value">{{ overview?.open_task_count ?? 0 }}</div>
        <div class="mm-muted stat-sub">进行中的已发布任务</div>
      </el-card>
    </div>

    <el-row :gutter="16">
      <el-col :xs="24" :lg="17">
        <el-card shadow="never" class="block">
          <template #header>
            <div class="card-head">
              <span>我的教学班（{{ activeTermLabel }}）</span>
              <el-button text size="small" @click="loadOfferings">刷新</el-button>
            </div>
          </template>
          <el-skeleton v-if="loading" :rows="4" animated />
          <el-empty
            v-else-if="!offerings.length"
            description="该学期还没有教学班，点击右上角「新建教学班」开始"
          />
          <div v-else class="offering-grid">
            <div
              v-for="offering in offerings"
              :key="offering.id"
              class="offering-card"
              @click="openOffering(offering)"
            >
              <div class="offering-top">
                <div>
                  <div class="offering-course">{{ offering.course_name }}</div>
                  <div class="offering-name">{{ offering.name }}</div>
                </div>
                <el-tag size="small" :type="statusTagType(offering.status)" effect="plain">
                  {{ offeringStatusLabel(offering.status) }}
                </el-tag>
              </div>
              <div class="offering-meta">
                <div>
                  <span class="mm-muted">学期：</span>
                  {{ offering.term ? `${offering.term.academic_year} ${offering.term.term_name}` : '—' }}
                </div>
                <div>
                  <span class="mm-muted">行政班来源：</span>{{ cohortSource(offering) }}
                </div>
                <div>
                  <span class="mm-muted">学生人数：</span>{{ offering.member_count }} 人
                </div>
                <div>
                  <span class="mm-muted">任课教师：</span>
                  {{ offering.teachers.map((t) => `${t.username || t.email}（${TEACHING_ROLE_LABELS[t.teaching_role] ?? t.teaching_role}）`).join('、') || '—' }}
                </div>
              </div>
              <div class="offering-foot">
                <span class="mm-muted">班次 {{ offering.section_name }}</span>
                <span class="link-text">进入教学班 →</span>
              </div>
            </div>
          </div>
        </el-card>
      </el-col>

      <el-col :xs="24" :lg="7">
        <el-card shadow="never" class="block">
          <template #header><span>最近教学活动</span></template>
          <el-empty
            v-if="!overview?.recent_activities?.length"
            description="暂无教学活动"
            :image-size="60"
          />
          <div v-else class="activity-list">
            <div v-for="(item, index) in overview.recent_activities" :key="index" class="activity-item">
              <el-tag
                size="small"
                :type="item.kind === 'submission' ? 'warning' : 'success'"
                effect="plain"
              >
                {{ item.kind === 'submission' ? '提交' : '发布' }}
              </el-tag>
              <div class="activity-body">
                <div class="activity-title">{{ item.title }}</div>
                <div class="mm-muted activity-meta">
                  {{ item.offering_name }} · {{ formatDateTime(item.at) }}
                </div>
              </div>
            </div>
          </div>
        </el-card>
      </el-col>
    </el-row>

    <el-dialog v-model="dialogVisible" title="新建教学班" width="560px">
      <el-form label-width="96px">
        <el-form-item label="课程">
          <el-select v-model="form.course_uuid" filterable placeholder="选择已发布课程" style="width: 100%">
            <el-option
              v-for="course in availableCourses"
              :key="course.course_uuid"
              :label="`${course.name}${course.status === 'published' ? '' : '（未发布）'}`"
              :value="course.course_uuid"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="学期">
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
        <el-form-item label="班次">
          <el-input v-model="form.section_name" placeholder="例如 01班 / 机械设计A班" maxlength="64" />
        </el-form-item>
        <el-form-item label="教学班名称">
          <el-input v-model="form.name" placeholder="留空则使用「课程名 + 班次」" maxlength="200" />
        </el-form-item>
        <el-form-item label="说明">
          <el-input v-model="form.description" type="textarea" :rows="2" maxlength="4000" />
        </el-form-item>
        <el-form-item label="起止日期">
          <div class="date-pair">
            <el-date-picker v-model="form.start_date" type="date" value-format="YYYY-MM-DD" placeholder="开始日期" />
            <span>至</span>
            <el-date-picker v-model="form.end_date" type="date" value-format="YYYY-MM-DD" placeholder="结束日期" />
          </div>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="submitting" @click="submitCreate">创建</el-button>
      </template>
    </el-dialog>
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
.block {
  margin-bottom: 16px;
  border-radius: var(--mm-radius);
}
.term-bar :deep(.el-card__body) {
  padding: 12px 16px;
}
.term-row {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}
.hint {
  font-size: 12.5px;
}
.stat-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 16px;
  margin-bottom: 16px;
}
.stat-card {
  border-radius: var(--mm-radius);
}
.stat-label {
  font-size: 13px;
  color: var(--mm-muted);
}
.stat-value {
  font-size: 28px;
  font-weight: 600;
  margin: 4px 0 2px;
}
.stat-value.warning {
  color: #b45309;
}
.stat-sub {
  font-size: 12px;
}
.card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.offering-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 14px;
}
.offering-card {
  border: 1px solid var(--mm-border);
  border-radius: 10px;
  padding: 14px 16px;
  cursor: pointer;
  transition: 0.15s;
  background: #fff;
}
.offering-card:hover {
  border-color: var(--mm-primary);
  box-shadow: 0 4px 14px rgba(31, 111, 235, 0.08);
}
.offering-top {
  display: flex;
  justify-content: space-between;
  gap: 10px;
  align-items: flex-start;
}
.offering-course {
  font-size: 12px;
  color: var(--mm-muted);
}
.offering-name {
  font-size: 15px;
  font-weight: 600;
  margin-top: 2px;
}
.offering-meta {
  margin-top: 10px;
  font-size: 12.5px;
  display: flex;
  flex-direction: column;
  gap: 3px;
}
.offering-foot {
  margin-top: 12px;
  padding-top: 10px;
  border-top: 1px dashed var(--mm-border);
  display: flex;
  justify-content: space-between;
  font-size: 12px;
}
.link-text {
  color: var(--mm-primary);
}
.activity-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.activity-item {
  display: flex;
  gap: 8px;
  align-items: flex-start;
}
.activity-body {
  min-width: 0;
}
.activity-title {
  font-size: 13px;
  font-weight: 500;
}
.activity-meta {
  font-size: 11.5px;
  margin-top: 2px;
}
.date-pair {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
@media (max-width: 1100px) {
  .stat-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .offering-grid {
    grid-template-columns: 1fr;
  }
}
</style>
