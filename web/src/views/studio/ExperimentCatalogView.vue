<script setup lang="ts">
/**
 * 三维教学中心 · 虚拟实验目录：按课程 / 知识点 / 类型 / 难度筛选已发布实验。
 * 筛选条件同步到路由 query，返回目录时保留筛选；卡片展示关联模型并提供
 * 「查看模型」与「进入实验」两个入口。
 */
import { computed, nextTick, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import * as api from '@/api/experiments'
import * as coursesApi from '@/api/courses'
import type { ExperimentPayload } from '@/api/experiments'
import PageHeader from '@/components/ui/PageHeader.vue'
import EmptyState from '@/components/ui/EmptyState.vue'
import { catalogQueryFromRoute, contextQuery } from '@/utils/navigationContext'
import type { Course } from '@/api/types'

const route = useRoute()
const router = useRouter()

const loading = ref(false)
const experiments = ref<ExperimentPayload[]>([])
const courses = ref<Course[]>([])
const kps = ref<Array<{ id: number; title: string; course_uuid: string }>>([])
let loadSeq = 0
let timer: number | undefined

function queryString(key: string): string {
  const raw = route.query[key]
  const value = Array.isArray(raw) ? raw[0] : raw
  return value == null ? '' : String(value)
}

function initialKpId(): number | null {
  const value = Number(queryString('knowledge_point_id'))
  return Number.isInteger(value) && value > 0 ? value : null
}

const filters = reactive({
  course_uuid: queryString('course_uuid'),
  knowledge_point_id: initialKpId(),
  experiment_type: queryString('experiment_type'),
  difficulty: queryString('difficulty'),
  keyword: queryString('keyword'),
})

const TYPE_TABS = [
  { value: '', label: '全部实验' },
  { value: 'kinematics', label: '机构运动实验' },
  { value: 'transmission', label: '传动关系实验' },
  { value: 'assembly', label: '结构与装配实验' },
  { value: 'engineering_parameter', label: '工程参数实验' },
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
const GENERIC_STEPS = [
  '在「实验预测」中先提交预测答案。',
  '在左侧「参数控制」中调整输入转速、方向与播放速度；支持几何参数时修改并应用几何参数重建模型。',
  '播放、暂停、单步或拖动转角观察机构运动，在「结果观察」中记录关键位置数据。',
  '结合右侧实时数据与完整周期曲线完成「实验分析」，提交实验报告。',
]

const hasFilter = computed(
  () =>
    Boolean(filters.course_uuid) ||
    filters.knowledge_point_id !== null ||
    Boolean(filters.experiment_type) ||
    Boolean(filters.difficulty) ||
    Boolean(filters.keyword.trim()),
)

const detailVisible = ref(false)
const detailExperiment = ref<ExperimentPayload | null>(null)
const SCROLL_KEY = 'tc-catalog-scroll'

function scrollContainer(): HTMLElement | null {
  return document.querySelector('.app-main') as HTMLElement | null
}

function restoreScroll(): void {
  try {
    const raw = sessionStorage.getItem(SCROLL_KEY)
    if (!raw) return
    const saved = JSON.parse(raw) as { url?: string; top?: number }
    sessionStorage.removeItem(SCROLL_KEY)
    if (saved.url !== route.fullPath || !saved.top) return
    void nextTick(() => {
      const container = scrollContainer()
      if (container) container.scrollTop = saved.top ?? 0
    })
  } catch {
    sessionStorage.removeItem(SCROLL_KEY)
  }
}

function saveScroll(): void {
  const container = scrollContainer()
  if (!container) return
  try {
    sessionStorage.setItem(
      SCROLL_KEY,
      JSON.stringify({ url: route.fullPath, top: container.scrollTop }),
    )
  } catch {
    // 忽略隐私模式下的存储失败
  }
}

async function loadKps(uuid: string): Promise<void> {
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
}

function syncQuery(): void {
  const query: Record<string, string> = {}
  if (filters.course_uuid) query.course_uuid = filters.course_uuid
  if (filters.knowledge_point_id != null) query.knowledge_point_id = String(filters.knowledge_point_id)
  if (filters.experiment_type) query.experiment_type = filters.experiment_type
  if (filters.difficulty) query.difficulty = filters.difficulty
  if (filters.keyword.trim()) query.keyword = filters.keyword.trim()
  void router.replace({ name: 'studio-experiments', query })
}

onMounted(async () => {
  try {
    courses.value = await coursesApi.listCourses({ status: 'published' })
  } catch {
    courses.value = []
  }
  if (filters.course_uuid) await loadKps(filters.course_uuid)
  await load()
  await nextTick()
  restoreScroll()
})


watch(
  () => filters.course_uuid,
  async (uuid) => {
    filters.knowledge_point_id = null
    await loadKps(uuid)
  },
)

watch(
  () => [
    filters.course_uuid,
    filters.knowledge_point_id,
    filters.experiment_type,
    filters.difficulty,
    filters.keyword,
  ],
  () => {
    syncQuery()
    if (timer) window.clearTimeout(timer)
    timer = window.setTimeout(() => void load(), 220)
  },
)

async function load(): Promise<void> {
  const seq = ++loadSeq
  loading.value = true
  try {
    const params: Record<string, any> = {}
    if (filters.course_uuid) params.course_uuid = filters.course_uuid
    if (filters.knowledge_point_id) params.knowledge_point_id = filters.knowledge_point_id
    if (filters.experiment_type) params.experiment_type = filters.experiment_type
    if (filters.difficulty) params.difficulty = filters.difficulty
    if (filters.keyword.trim()) params.keyword = filters.keyword.trim()
    const result = await api.listCatalog(params)
    if (seq !== loadSeq) return
    experiments.value = result.experiments
  } catch {
    if (seq !== loadSeq) return
    experiments.value = []
  } finally {
    if (seq === loadSeq) loading.value = false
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
  saveScroll()
  const query: Record<string, string> = contextQuery({ from: 'catalog', filter: filterString() })
  if (exp.my_latest_attempt?.status === 'in_progress') {
    query.attemptId = String(exp.my_latest_attempt.id)
  }
  void router.push({
    name: 'studio-experiment-run',
    params: { experimentId: String(exp.id) },
    query,
  })
}

function canViewModel(exp: ExperimentPayload): boolean {
  return Boolean(exp.asset_id) && exp.asset_status === 'published'
}

function filterString(): string {
  return new URLSearchParams(catalogQueryFromRoute(route.query)).toString()
}

function openModel(exp: ExperimentPayload): void {
  if (!canViewModel(exp)) return
  void router.push({
    name: 'studio-model',
    params: { assetId: String(exp.asset_id) },
    query: contextQuery({ from: 'catalog', filter: filterString() }),
  })
}

function openDetail(exp: ExperimentPayload): void {
  detailExperiment.value = exp
  detailVisible.value = true
}

function courseNames(exp: ExperimentPayload): string {
  const names = Array.from(new Set(exp.knowledge_points.map((kp) => kp.course_name).filter(Boolean)))
  return names.join(' / ') || '综合实验'
}
</script>

<template>
  <div class="exp-center">
    <PageHeader
      eyebrow="三维教学"
      title="虚拟实验"
      subtitle="每个实验关联一个真实机械模型；在浏览器中调节参数、观察机构运动、采集真实曲线并提交实验报告。"
    >
      <template #actions>
        <span class="count-note">共 {{ experiments.length }} 个已发布实验</span>
      </template>
    </PageHeader>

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
      </div>
    </div>

    <div v-loading="loading" class="cards">
      <EmptyState
        v-if="!loading && !experiments.length"
        title="当前筛选条件下暂无已发布实验"
        description="可以清空筛选；教师发布实验后会出现在这里。"
        tone="filter"
      >
        <el-button v-if="hasFilter" @click="resetFilters">清空筛选</el-button>
      </EmptyState>
      <article v-for="exp in experiments" :key="exp.id" class="exp-card">
        <div class="card-top">
          <div class="card-badges">
            <el-tag size="small" effect="dark" :type="exp.experiment_type === 'transmission' ? 'warning' : 'primary'">
              {{ TYPE_LABEL[exp.experiment_type] ?? exp.experiment_type }}
            </el-tag>
            <el-tag size="small" effect="plain">{{ exp.difficulty_label }}</el-tag>
            <el-tag size="small" :type="experimentStatus(exp).type">{{ experimentStatus(exp).label }}</el-tag>
          </div>
        </div>
        <h3 class="card-title">{{ exp.title }}</h3>
        <div class="card-course">
          {{ courseNames(exp) }}
          <template v-if="exp.asset_name"> · 关联模型：{{ exp.asset_name }}</template>
        </div>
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
          <div class="card-secondary">
            <el-button text size="small" @click="openDetail(exp)">实验详情</el-button>
            <el-button v-if="canViewModel(exp)" text size="small" @click="openModel(exp)">
              查看模型
            </el-button>
          </div>
          <el-button type="primary" size="small" @click="openExperiment(exp)">
            {{ exp.my_latest_attempt?.status === 'in_progress' ? '继续实验' : '进入实验' }}
          </el-button>
        </div>
      </article>
    </div>

    <el-dialog
      v-model="detailVisible"
      :title="detailExperiment ? `实验详情 · ${detailExperiment.title}` : '实验详情'"
      width="760px"
      top="6vh"
    >
      <div v-if="detailExperiment" class="detail-body">
        <div class="detail-tags">
          <el-tag size="small" effect="dark" :type="detailExperiment.experiment_type === 'transmission' ? 'warning' : 'primary'">
            {{ TYPE_LABEL[detailExperiment.experiment_type] ?? detailExperiment.experiment_type }}
          </el-tag>
          <el-tag size="small" effect="plain">{{ detailExperiment.difficulty_label }}</el-tag>
        </div>
        <h4>实验目标</h4>
        <p>{{ detailExperiment.goal || '—' }}</p>
        <h4>实验说明</h4>
        <p>{{ detailExperiment.description || '—' }}</p>
        <h4>关联机械模型</h4>
        <div class="detail-model-row">
          <span>{{ detailExperiment.asset_name || '未关联模型' }}</span>
          <el-button v-if="canViewModel(detailExperiment)" size="small" text type="primary" @click="openModel(detailExperiment)">
            查看模型 →
          </el-button>
        </div>
        <h4>关联知识点</h4>
        <div v-if="detailExperiment.knowledge_points.length" class="detail-kps">
          <el-tag
            v-for="kp in detailExperiment.knowledge_points"
            :key="kp.id"
            size="small"
            effect="plain"
            type="info"
          >
            {{ kp.course_name }} · {{ kp.title }}
          </el-tag>
        </div>
        <p v-else class="mm-muted">暂无关联知识点</p>
        <h4>可调参数（{{ detailExperiment.config?.parameters?.length ?? 0 }}）</h4>
        <el-table
          v-if="detailExperiment.config?.parameters?.length"
          :data="detailExperiment.config.parameters"
          size="small"
          border
        >
          <el-table-column prop="label" label="参数" min-width="120" />
          <el-table-column prop="unit" label="单位" width="70" />
          <el-table-column label="范围" min-width="120">
            <template #default="{ row }">{{ row.min }} ~ {{ row.max }}</template>
          </el-table-column>
          <el-table-column prop="default" label="默认值" width="80" />
        </el-table>
        <p v-else class="mm-muted">该实验没有可调参数</p>
        <h4>实验输出（{{ detailExperiment.config?.outputs?.length ?? 0 }}）</h4>
        <el-table
          v-if="detailExperiment.config?.outputs?.length"
          :data="detailExperiment.config.outputs"
          size="small"
          border
        >
          <el-table-column prop="label" label="输出" min-width="150" />
          <el-table-column prop="unit" label="单位" width="80" />
          <el-table-column prop="source" label="来源" min-width="120" />
        </el-table>
        <p v-else class="mm-muted">该实验没有配置输出</p>
        <h4>实验步骤</h4>
        <ol class="detail-steps">
          <li v-for="(step, index) in GENERIC_STEPS" :key="index">{{ step }}</li>
        </ol>
      </div>
      <template #footer>
        <el-button @click="detailVisible = false">关闭</el-button>
        <el-button
          v-if="detailExperiment"
          type="primary"
          @click="openExperiment(detailExperiment); detailVisible = false"
        >
          {{ detailExperiment.my_latest_attempt?.status === 'in_progress' ? '继续实验' : '进入实验' }}
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.exp-center {
  padding: 16px 22px 32px;
  max-width: 1440px;
  margin: 0 auto;
}
.page-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 12px;
}
.page-head h2 {
  margin: 0 0 4px;
  font-size: 18px;
}
.page-head p {
  margin: 0;
  font-size: 12.5px;
  color: var(--mm-text-muted);
  line-height: 1.6;
}
.count-note {
  font-size: 12px;
  color: var(--mm-text-muted);
  white-space: nowrap;
}
.filter-card {
  background: var(--mm-surface);
  border: 1px solid var(--mm-border);
  border-radius: 10px;
  padding: 10px 14px;
  margin-bottom: 14px;
}
.type-tabs {
  display: flex;
  gap: 4px;
  border-bottom: 1px solid var(--mm-border);
  margin-bottom: 10px;
  flex-wrap: wrap;
}
.type-tab {
  border: none;
  background: transparent;
  padding: 8px 14px;
  font-size: 13px;
  color: var(--mm-text-muted);
  cursor: pointer;
  border-bottom: 2px solid transparent;
  font-weight: 600;
}
.type-tab.active {
  color: var(--mm-primary);
  border-bottom-color: var(--mm-primary);
}
.filter-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
}
.cards {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(360px, 1fr));
  gap: 14px;
  min-height: 200px;
}
.exp-card {
  background: var(--mm-surface);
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
  color: var(--mm-text-muted);
}
.card-title {
  margin: 0 0 4px;
  font-size: 16px;
  color: var(--mm-text);
}
.card-course {
  font-size: 12px;
  color: var(--mm-text-secondary);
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
  color: var(--mm-text-secondary);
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
  color: var(--mm-text-muted);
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
  border-top: 1px dashed var(--mm-border);
  padding-top: 8px;
}
.card-secondary {
  display: flex;
  align-items: center;
  gap: 2px;
}
.detail-body h4 {
  margin: 14px 0 6px;
  font-size: 13px;
  color: var(--mm-text);
}
.detail-body p {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.65;
  color: var(--mm-text-secondary);
  white-space: pre-wrap;
}
.detail-tags {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}
.detail-model-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  font-size: 13px;
  color: var(--mm-text);
}
.detail-kps {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}
.detail-steps {
  margin: 0;
  padding-left: 18px;
  font-size: 12.5px;
  line-height: 1.75;
  color: var(--mm-text-secondary);
}
</style>
