<script setup lang="ts">
/** 虚拟实验中心 · 实验大厅：按课程 / 知识点 / 类型 / 难度筛选已发布实验。 */
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import * as api from '@/api/experiments'
import * as coursesApi from '@/api/courses'
import type { ExperimentPayload } from '@/api/experiments'
import type { Course } from '@/api/types'
import { useAuthStore } from '@/stores/auth'

const router = useRouter()
const auth = useAuthStore()

const loading = ref(false)
const experiments = ref<ExperimentPayload[]>([])
const courses = ref<Course[]>([])
const kps = ref<Array<{ id: number; title: string; course_uuid: string }>>([])
const filters = reactive({
  course_uuid: '',
  knowledge_point_id: null as number | null,
  experiment_type: '',
  difficulty: '',
  keyword: '',
})

const TYPE_TABS = [
  { value: '', label: '全部实验', icon: 'Grid' },
  { value: 'kinematics', label: '机构运动实验', icon: 'Share' },
  { value: 'transmission', label: '传动关系实验', icon: 'SetUp' },
  { value: 'assembly', label: '结构与装配实验', icon: 'Box' },
  { value: 'engineering_parameter', label: '工程参数实验', icon: 'Odometer' },
]
const DIFFICULTY_OPTIONS = [
  { value: 'basic', label: '基础' },
  { value: 'intermediate', label: '进阶' },
  { value: 'advanced', label: '综合' },
]
const TYPE_LABEL: Record<string, string> = {
  kinematics: '机构运动实验',
  transmission: '传动关系实验',
  assembly: '结构与装配实验',
  engineering_parameter: '工程参数实验',
}

const hasFilter = computed(
  () =>
    Boolean(filters.course_uuid) ||
    filters.knowledge_point_id !== null ||
    Boolean(filters.experiment_type) ||
    Boolean(filters.difficulty) ||
    Boolean(filters.keyword.trim()),
)

onMounted(async () => {
  try {
    courses.value = await coursesApi.listCourses({ status: 'published' })
  } catch {
    courses.value = []
  }
  await load()
})

watch(
  () => filters.course_uuid,
  async (uuid) => {
    filters.knowledge_point_id = null
    kps.value = []
    if (!uuid) return
    try {
      const detail = await coursesApi.getCourse(uuid)
      kps.value = (detail.knowledge_points ?? []).map((kp) => ({
        id: kp.id,
        title: kp.title,
        course_uuid: uuid,
      }))
    } catch {
      kps.value = []
    }
  },
)

let timer: number | undefined
watch(
  () => [filters.course_uuid, filters.knowledge_point_id, filters.experiment_type, filters.difficulty, filters.keyword],
  () => {
    if (timer) window.clearTimeout(timer)
    timer = window.setTimeout(() => void load(), 220)
  },
)

async function load(): Promise<void> {
  loading.value = true
  try {
    const params: Record<string, any> = {}
    if (filters.course_uuid) params.course_uuid = filters.course_uuid
    if (filters.knowledge_point_id) params.knowledge_point_id = filters.knowledge_point_id
    if (filters.experiment_type) params.experiment_type = filters.experiment_type
    if (filters.difficulty) params.difficulty = filters.difficulty
    if (filters.keyword.trim()) params.keyword = filters.keyword.trim()
    const result = await api.listCatalog(params)
    experiments.value = result.experiments
  } catch {
    experiments.value = []
  } finally {
    loading.value = false
  }
}

function setType(value: string): void {
  filters.experiment_type = value
}

function resetFilters(): void {
  filters.course_uuid = ''
  filters.knowledge_point_id = null
  filters.experiment_type = ''
  filters.difficulty = ''
  filters.keyword = ''
}

function experimentStatus(exp: ExperimentPayload): { label: string; type: 'info' | 'warning' | 'success' | 'primary' } {
  const latest = exp.my_latest_attempt
  if (!latest) return { label: '未开始', type: 'info' }
  if (latest.status === 'in_progress') return { label: '进行中', type: 'warning' }
  return { label: latest.teacher_score !== null ? '已完成' : '已提交 · 待评阅', type: 'success' }
}

function openExperiment(exp: ExperimentPayload): void {
  const query: Record<string, string> = {}
  if (exp.my_latest_attempt?.status === 'in_progress') {
    query.attemptId = String(exp.my_latest_attempt.id)
  }
  router.push({ name: 'experiment-run', params: { id: exp.id }, query })
}

function goHistory(): void {
  router.push({ name: 'experiment-history' })
}

function goManage(): void {
  router.push({ name: 'experiment-manage' })
}

function courseNames(exp: ExperimentPayload): string {
  const names = Array.from(new Set(exp.knowledge_points.map((kp) => kp.course_name).filter(Boolean)))
  return names.join(' / ') || '综合实验'
}
</script>

<template>
  <div class="exp-center">
    <div class="hero">
      <div>
        <h1>机械工程虚拟实验中心</h1>
        <p>
          基于现有三维模型与确定性运动学求解器，在浏览器中实时调节参数、观察机构运动、采集真实曲线并完成实验报告。
          平台不执行教师填写的脚本，不使用预设动画或虚构数据。
        </p>
      </div>
      <div class="hero-actions">
        <el-button type="primary" @click="goHistory">
          <el-icon><Tickets /></el-icon> 我的实验记录
        </el-button>
        <el-button v-if="auth.isTeacher" @click="goManage">
          <el-icon><Setting /></el-icon> 教师实验管理
        </el-button>
      </div>
    </div>

    <div class="filter-card">
      <div class="type-tabs">
        <button
          v-for="tab in TYPE_TABS"
          :key="tab.value"
          type="button"
          class="type-tab"
          :class="{ active: filters.experiment_type === tab.value }"
          @click="setType(tab.value)"
        >
          {{ tab.label }}
        </button>
      </div>
      <div class="filter-row">
        <el-select v-model="filters.course_uuid" placeholder="全部课程" clearable style="width: 190px" size="small">
          <el-option v-for="course in courses" :key="course.course_uuid" :label="course.name" :value="course.course_uuid" />
        </el-select>
        <el-select
          v-model="filters.knowledge_point_id"
          placeholder="全部知识点"
          clearable
          size="small"
          style="width: 240px"
          :disabled="!filters.course_uuid"
        >
          <el-option v-for="kp in kps" :key="kp.id" :label="kp.title" :value="kp.id" />
        </el-select>
        <el-select v-model="filters.difficulty" placeholder="全部难度" clearable size="small" style="width: 130px">
          <el-option v-for="d in DIFFICULTY_OPTIONS" :key="d.value" :label="d.label" :value="d.value" />
        </el-select>
        <el-input
          v-model="filters.keyword"
          placeholder="搜索实验名称 / 目标 / 机构"
          clearable
          size="small"
          style="width: 250px"
        >
          <template #prefix><el-icon><Search /></el-icon></template>
        </el-input>
        <el-button v-if="hasFilter" size="small" text @click="resetFilters">清空筛选</el-button>
        <span class="count-note">共 {{ experiments.length }} 个实验</span>
      </div>
    </div>

    <div v-loading="loading" class="cards">
      <el-empty
        v-if="!loading && !experiments.length"
        description="当前筛选条件下暂无已发布实验。教师可在「教师实验管理」中创建并发布实验。"
      />
      <article v-for="exp in experiments" :key="exp.id" class="exp-card">
        <div class="card-top">
          <div class="card-badges">
            <el-tag size="small" effect="dark" :type="exp.experiment_type === 'transmission' ? 'warning' : 'primary'">
              {{ TYPE_LABEL[exp.experiment_type] ?? exp.experiment_type }}
            </el-tag>
            <el-tag size="small" effect="plain">{{ exp.difficulty_label }}</el-tag>
            <el-tag size="small" :type="experimentStatus(exp).type">{{ experimentStatus(exp).label }}</el-tag>
          </div>
          <span class="card-version">v{{ exp.config_version }}</span>
        </div>
        <h2 class="card-title">{{ exp.title }}</h2>
        <div class="card-course">{{ courseNames(exp) }} · {{ exp.asset_name }}</div>
        <div v-if="exp.knowledge_points.length" class="card-kps">
          <el-tag v-for="kp in exp.knowledge_points" :key="kp.id" size="small" effect="plain" type="info">
            {{ kp.title }}
          </el-tag>
        </div>
        <p class="card-goal">{{ exp.goal || exp.description }}</p>
        <div class="card-meta">
          <span><el-icon><Operation /></el-icon> 可调参数 {{ exp.parameter_count }} 个</span>
          <span><el-icon><DataLine /></el-icon> 输出 {{ exp.output_count }} 项</span>
          <span><el-icon><User /></el-icon> {{ exp.attempt_count ?? 0 }} 次实验记录</span>
        </div>
        <div class="card-actions">
          <span class="card-meta-line">
            {{ exp.motion_system === 'kinematics' ? '约束图运动学求解' : exp.motion_system === 'motions' ? '声明式运动关系' : '静态' }}
          </span>
          <el-button type="primary" size="small" @click="openExperiment(exp)">
            {{ exp.my_latest_attempt?.status === 'in_progress' ? '继续实验' : '进入实验' }}
          </el-button>
        </div>
      </article>
    </div>
  </div>
</template>

<style scoped>
.exp-center {
  padding: 20px 24px 32px;
  max-width: 1440px;
  margin: 0 auto;
}
.hero {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 24px;
  padding: 22px 24px;
  border-radius: 12px;
  background: linear-gradient(120deg, #0f172a 0%, #1e3a8a 55%, #0f766e 100%);
  color: #fff;
  margin-bottom: 14px;
}
.hero h1 {
  margin: 0 0 8px;
  font-size: 22px;
  letter-spacing: 0.5px;
}
.hero p {
  margin: 0;
  max-width: 760px;
  font-size: 13px;
  line-height: 1.7;
  color: #dbeafe;
}
.hero-actions {
  display: flex;
  gap: 10px;
  flex-shrink: 0;
}
.filter-card {
  background: #fff;
  border: 1px solid var(--mm-border);
  border-radius: 10px;
  padding: 10px 14px;
  margin-bottom: 14px;
}
.type-tabs {
  display: flex;
  gap: 4px;
  border-bottom: 1px solid #eef0f4;
  margin-bottom: 10px;
  flex-wrap: wrap;
}
.type-tab {
  border: none;
  background: transparent;
  padding: 8px 14px;
  font-size: 13px;
  color: #64748b;
  cursor: pointer;
  border-bottom: 2px solid transparent;
  font-weight: 600;
}
.type-tab.active {
  color: #1d4ed8;
  border-bottom-color: #1d4ed8;
}
.filter-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
}
.count-note {
  margin-left: auto;
  font-size: 12px;
  color: #64748b;
}
.cards {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(360px, 1fr));
  gap: 14px;
  min-height: 200px;
}
.exp-card {
  background: #fff;
  border: 1px solid var(--mm-border);
  border-radius: 10px;
  padding: 16px;
  display: flex;
  flex-direction: column;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04);
  transition: box-shadow 0.15s, transform 0.15s;
}
.exp-card:hover {
  box-shadow: 0 8px 24px rgba(15, 23, 42, 0.08);
  transform: translateY(-1px);
}
.card-top {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 8px;
}
.card-badges {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}
.card-version {
  font-size: 11px;
  color: #94a3b8;
}
.card-title {
  margin: 0 0 4px;
  font-size: 16px;
  color: #0f172a;
}
.card-course {
  font-size: 12px;
  color: #475569;
  margin-bottom: 8px;
}
.card-kps {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  margin-bottom: 8px;
}
.card-goal {
  margin: 0 0 12px;
  font-size: 12.5px;
  line-height: 1.65;
  color: #334155;
  flex: 1;
  display: -webkit-box;
  -webkit-line-clamp: 3;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
.card-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 12px;
  font-size: 11.5px;
  color: #64748b;
  margin-bottom: 10px;
}
.card-meta span {
  display: inline-flex;
  align-items: center;
  gap: 3px;
}
.card-actions {
  display: flex;
  justify-content: space-between;
  align-items: center;
  border-top: 1px dashed #e2e8f0;
  padding-top: 10px;
}
.card-meta-line {
  font-size: 11.5px;
  color: #0f766e;
}
</style>
