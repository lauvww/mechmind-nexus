<script setup lang="ts">
/** 课程学习首页：课程信息、继续学习、章节目录与真实学习建议。 */
import { computed, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import * as learningApi from '@/api/learning'
import { useAuthStore } from '@/stores/auth'
import PageHeader from '@/components/ui/PageHeader.vue'
import StatusBadge from '@/components/ui/StatusBadge.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import EmptyState from '@/components/ui/EmptyState.vue'
import type { ChapterCard, ContinueKind, LearningOverview } from '@/api/types'

const auth = useAuthStore()
const route = useRoute()
const router = useRouter()

const courseUuid = computed(() => String(route.params.courseUuid))
const detail = ref<LearningOverview | null>(null)
const loading = ref(false)
const loadError = ref('')

const keyword = ref('')
const stateFilter = ref<'all' | 'not_started' | 'in_progress' | 'completed'>('all')

const canManage = computed(() => auth.canEditCourse(detail.value?.course ?? null))
const summary = computed(() => detail.value?.summary ?? null)

const CONTINUE_LABEL: Record<ContinueKind, string> = {
  resume: '继续学习',
  path: '按学习路径继续',
  weak: '复习薄弱章节',
  first: '开始学习',
  all_done: '复习本章',
}

const chapters = computed<ChapterCard[]>(() => {
  const rows = detail.value?.chapters ?? []
  const text = keyword.value.trim()
  return rows.filter((row) => {
    if (stateFilter.value !== 'all' && row.status !== stateFilter.value) return false
    if (!text) return true
    return row.title.includes(text) || String(row.chapter_no).includes(text)
  })
})

const continueTarget = computed(() => detail.value?.suggestions.continue ?? null)
const hasReview = computed(() => Boolean(detail.value?.suggestions.review?.length))
const prerequisites = computed(() => detail.value?.suggestions.prerequisites ?? [])

onMounted(load)

async function load(): Promise<void> {
  loading.value = true
  loadError.value = ''
  try {
    detail.value = await learningApi.getLearningOverview(courseUuid.value)
  } catch (error) {
    loadError.value = (error as Error).message || '课程学习内容暂时无法加载。'
  } finally {
    loading.value = false
  }
}

function stateLabel(status: ChapterCard['status']): string {
  if (status === 'completed') return '已完成'
  if (status === 'in_progress') return '学习中'
  return '未开始'
}

function stateTone(status: ChapterCard['status']): 'success' | 'primary' | 'neutral' {
  if (status === 'completed') return 'success'
  if (status === 'in_progress') return 'primary'
  return 'neutral'
}

function masteryText(value: number | null): string {
  if (value === null || value === undefined) return '尚未测评'
  return `${Math.round(value * 100)}%`
}

function masteryTone(value: number | null): 'danger' | 'warning' | 'success' | 'neutral' {
  if (value === null || value === undefined) return 'neutral'
  if (value < 0.6) return 'danger'
  if (value < 0.8) return 'warning'
  return 'success'
}

function openChapter(kpId: number): void {
  void router.push({
    name: 'learn-chapter',
    params: { courseUuid: courseUuid.value, kpId: String(kpId) },
  })
}

function startLearning(): void {
  if (continueTarget.value) openChapter(continueTarget.value.kp_id)
  else if (chapters.value.length) openChapter(chapters.value[0].kp_id)
}

function goRoute(name: string): void {
  void router.push({ name, params: { courseUuid: courseUuid.value } })
}

function goManage(): void {
  void router.push({ name: 'teach-course', params: { courseUuid: courseUuid.value } })
}
</script>

<template>
  <div class="mm-page course-home">
    <ErrorState
      v-if="loadError && !detail"
      title="课程学习内容暂时无法加载"
      :message="loadError"
      @retry="load"
    />

    <div v-else-if="loading && !detail" class="course-skeleton">
      <el-skeleton :rows="3" animated />
      <el-skeleton :rows="5" animated style="margin-top: 16px" />
    </div>

    <template v-else-if="detail">
      <nav class="course-subnav" aria-label="课程内导航">
        <RouterLink :to="{ name: 'learn-course', params: { courseUuid } }" class="subnav-item" active-class="active">
          概览
        </RouterLink>
        <RouterLink :to="{ name: 'learn-resources', params: { courseUuid } }" class="subnav-item" active-class="active">
          学习资源
        </RouterLink>
        <RouterLink :to="{ name: 'learn-path', params: { courseUuid } }" class="subnav-item" active-class="active">
          学习路径
        </RouterLink>
        <RouterLink :to="{ name: 'learn-practice', params: { courseUuid } }" class="subnav-item" active-class="active">
          练习测评
        </RouterLink>
        <el-button v-if="canManage" link type="primary" size="small" class="subnav-manage" @click="goManage">
          课程维护
        </el-button>
      </nav>

      <section class="course-hero">
        <div class="hero-main">
          <div class="hero-tags">
            <span v-if="detail.course.category" class="hero-category">{{ detail.course.category }}</span>
            <StatusBadge
              :label="detail.course.status === 'published' ? '已发布' : detail.course.status === 'archived' ? '已归档' : '草稿'"
              :tone="detail.course.status === 'published' ? 'success' : 'warning'"
              size="small"
            />
          </div>
          <PageHeader :title="detail.course.name" :subtitle="detail.course.description || '这门课还没有简介。'" />
          <div class="hero-actions">
            <el-button type="primary" :disabled="!detail.chapters.length" @click="startLearning">
              {{ continueTarget ? CONTINUE_LABEL[continueTarget.kind] : '开始学习' }}
            </el-button>
            <span v-if="continueTarget" class="hero-hint">
              {{ continueTarget.reason }}
            </span>
          </div>
        </div>

        <div v-if="summary" class="hero-progress">
          <div class="progress-top">
            <span class="progress-label">课程完成进度</span>
            <span class="progress-value mm-num">{{ summary.completed }} / {{ summary.total_chapters }} 章</span>
          </div>
          <div
            class="progress-track"
            role="progressbar"
            :aria-valuenow="summary.progress_percent"
            aria-valuemin="0"
            aria-valuemax="100"
            :aria-label="`课程完成进度 ${summary.progress_percent}%`"
          >
            <div class="progress-fill" :style="{ width: `${summary.progress_percent}%` }" />
          </div>
          <div class="progress-meta">
            <span>进行中 {{ summary.in_progress }} 章</span>
            <span v-if="summary.has_mastery_records">已掌握 {{ summary.mastered }} · 薄弱 {{ summary.weak }}</span>
            <span v-else>完成练习后可查看掌握情况</span>
          </div>
        </div>
      </section>

      <div class="course-body">
        <section class="chapter-area" aria-label="章节目录">
          <div class="chapter-toolbar">
            <div>
              <h2 class="mm-section-title">章节目录</h2>
              <p class="mm-muted chapter-sub">保持教材原有章节顺序与分组；完成状态来自真实学习记录。</p>
            </div>
            <div class="chapter-filters">
              <el-input v-model="keyword" placeholder="搜索章节" clearable style="width: 180px">
                <template #prefix><el-icon><Search /></el-icon></template>
              </el-input>
              <el-select v-model="stateFilter" style="width: 130px">
                <el-option label="全部章节" value="all" />
                <el-option label="未开始" value="not_started" />
                <el-option label="学习中" value="in_progress" />
                <el-option label="已完成" value="completed" />
              </el-select>
            </div>
          </div>

          <EmptyState
            v-if="!detail.chapters.length"
            title="这门课还没有章节"
            description="课程内容发布后会显示在这里。"
            tone="empty"
          />
          <EmptyState
            v-else-if="!chapters.length"
            title="没有符合条件的章节"
            description="尝试更换搜索词或清除状态筛选。"
            tone="filter"
          >
            <el-button @click="keyword = ''; stateFilter = 'all'">清空筛选</el-button>
          </EmptyState>
          <div v-else class="chapter-list">
            <article
              v-for="row in chapters"
              :key="row.kp_id"
              class="chapter-row"
              :class="{ current: continueTarget?.kp_id === row.kp_id }"
            >
              <div class="chapter-no mm-num">{{ String(row.chapter_no).padStart(2, '0') }}</div>
              <div class="chapter-main">
                <div class="chapter-title-row">
                  <button type="button" class="chapter-title" @click="openChapter(row.kp_id)">
                    {{ row.title }}
                  </button>
                  <span v-if="row.group_label" class="chapter-group">{{ row.group_label }}</span>
                </div>
                <div class="chapter-meta">
                  <StatusBadge :label="stateLabel(row.status)" :tone="stateTone(row.status)" size="small" />
                  <StatusBadge :label="row.mastery === null ? '尚未测评' : `掌握度 ${masteryText(row.mastery)}`" :tone="masteryTone(row.mastery)" size="small" />
                  <span v-if="continueTarget?.kp_id === row.kp_id" class="current-hint">继续学习</span>
                </div>
              </div>
              <el-button size="small" :type="continueTarget?.kp_id === row.kp_id ? 'primary' : ''" @click="openChapter(row.kp_id)">
                {{ row.status === 'completed' ? '复习' : row.status === 'in_progress' ? '继续' : '进入' }}
              </el-button>
            </article>
          </div>
        </section>

        <aside class="course-aside" aria-label="学习建议">
          <section class="aside-block">
            <h3>学习建议</h3>
            <template v-if="continueTarget">
              <div class="suggest-title">{{ continueTarget.title }}</div>
              <p class="suggest-reason">{{ continueTarget.reason }}</p>
              <el-button type="primary" plain size="small" @click="startLearning">前往本章</el-button>
            </template>
            <p v-else class="aside-muted">完成一次章节学习或测评后，这里会给出下一步建议。</p>
          </section>

          <section v-if="hasReview" class="aside-block">
            <h3>建议复习</h3>
            <ul class="aside-list">
              <li v-for="item in detail.suggestions.review" :key="item.kp_id">
                <button type="button" class="aside-link" @click="openChapter(item.kp_id)">
                  {{ item.title }}
                </button>
                <span class="mm-muted">掌握度 {{ Math.round(item.mastery * 100) }}% · {{ item.attempts }} 次测评</span>
              </li>
            </ul>
          </section>

          <section v-if="prerequisites.length" class="aside-block">
            <h3>先修提醒</h3>
            <ul class="aside-list">
              <li v-for="item in prerequisites" :key="`${item.course_name}-${item.kp_id}`">
                <span class="aside-course">{{ item.course_name }}</span>
                <span>{{ item.title }}</span>
                <StatusBadge
                  :label="item.status === 'completed' ? '已完成' : item.status === 'in_progress' ? '学习中' : '未开始'"
                  :tone="item.status === 'completed' ? 'success' : 'neutral'"
                  size="small"
                />
              </li>
            </ul>
          </section>
        </aside>
      </div>
    </template>
  </div>
</template>

<style scoped>
.course-subnav {
  display: flex;
  align-items: center;
  gap: 4px;
  margin-bottom: 16px;
  border-bottom: 1px solid var(--mm-border);
  overflow-x: auto;
}

.subnav-item {
  position: relative;
  padding: 9px 14px;
  font-size: 13px;
  font-weight: 500;
  color: var(--mm-text-secondary);
  white-space: nowrap;
}

.subnav-item:hover {
  color: var(--mm-text);
}

.subnav-item.active {
  color: var(--mm-primary);
  font-weight: 600;
}

.subnav-item.active::after {
  content: '';
  position: absolute;
  left: 12px;
  right: 12px;
  bottom: -1px;
  height: 2px;
  background: var(--mm-primary);
}

.subnav-manage {
  margin-left: auto;
}

.course-hero {
  display: flex;
  align-items: stretch;
  justify-content: space-between;
  gap: 24px;
  min-height: 180px;
  max-height: 240px;
  padding: 20px 24px;
  margin-bottom: 24px;
  background: var(--mm-surface);
  border: 1px solid var(--mm-border);
  border-radius: var(--mm-radius-panel);
  overflow: auto;
}

.hero-main {
  flex: 1;
  min-width: 0;
}

.hero-tags {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
  margin-bottom: 6px;
}

.hero-category {
  font-size: 12px;
  color: var(--mm-text-secondary);
  background: var(--mm-surface-subtle);
  border-radius: 4px;
  padding: 1px 7px;
}

.hero-main :deep(.page-header) {
  margin-bottom: 12px;
}

.hero-main :deep(.page-header-title) {
  font-size: 22px;
}

.hero-main :deep(.page-header-subtitle) {
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  font-size: 13px;
}

.hero-actions {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.hero-hint {
  font-size: 12.5px;
  color: var(--mm-text-muted);
}

.hero-progress {
  width: 280px;
  flex: none;
  align-self: center;
  padding: 14px 16px;
  border-left: 1px solid var(--mm-border);
}

.progress-top {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  gap: 8px;
  margin-bottom: 8px;
}

.progress-label {
  font-size: 13px;
  font-weight: 600;
  color: var(--mm-text);
}

.progress-value {
  font-size: 13px;
  color: var(--mm-text-secondary);
}

.progress-track {
  height: 8px;
  border-radius: 4px;
  background: var(--mm-surface-subtle);
  overflow: hidden;
}

.progress-fill {
  height: 100%;
  background: var(--mm-primary);
  border-radius: 4px;
  transition: width var(--mm-duration-base) var(--mm-ease-standard);
}

.progress-meta {
  display: flex;
  flex-direction: column;
  gap: 2px;
  margin-top: 8px;
  font-size: 12px;
  color: var(--mm-text-muted);
}

.course-body {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 292px;
  gap: 24px;
  align-items: start;
}

.chapter-area {
  min-width: 0;
}

.chapter-toolbar {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
  margin-bottom: 12px;
}

.chapter-sub {
  margin: 4px 0 0;
  font-size: 12px;
}

.chapter-filters {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

.chapter-list {
  display: flex;
  flex-direction: column;
  background: var(--mm-surface);
  border: 1px solid var(--mm-border);
  border-radius: var(--mm-radius-panel);
  overflow: hidden;
}

.chapter-row {
  display: flex;
  align-items: center;
  gap: 14px;
  min-height: 76px;
  padding: 12px 16px;
  border-bottom: 1px solid var(--mm-border);
  background: var(--mm-surface);
}

.chapter-row:last-child {
  border-bottom: none;
}

.chapter-row:hover {
  background: var(--mm-hover-bg);
}

.chapter-row.current {
  background: var(--mm-primary-soft);
  box-shadow: inset 3px 0 0 var(--mm-primary);
}

.chapter-no {
  flex: none;
  width: 40px;
  color: var(--mm-text-muted);
  font-family: var(--mm-font-mono);
  font-size: 13px;
  font-weight: 600;
}

.chapter-main {
  flex: 1;
  min-width: 0;
}

.chapter-title-row {
  display: flex;
  align-items: baseline;
  gap: 8px;
  flex-wrap: wrap;
}

.chapter-title {
  border: none;
  background: transparent;
  padding: 0;
  font-size: 14px;
  font-weight: 600;
  color: var(--mm-text);
  text-align: left;
  cursor: pointer;
}

.chapter-title:hover {
  color: var(--mm-primary);
  text-decoration: underline;
}

.chapter-group {
  font-size: 11.5px;
  color: var(--mm-text-muted);
}

.chapter-meta {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  margin-top: 5px;
}

.current-hint {
  font-size: 12px;
  color: var(--mm-primary);
  font-weight: 600;
}

.course-aside {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.aside-block {
  padding: 14px 16px;
  background: var(--mm-surface);
  border: 1px solid var(--mm-border);
  border-radius: var(--mm-radius-panel);
}

.aside-block h3 {
  margin: 0 0 8px;
  font-size: 14px;
  font-weight: 600;
}

.suggest-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--mm-text);
}

.suggest-reason {
  margin: 4px 0 10px;
  font-size: 12.5px;
  line-height: 1.65;
  color: var(--mm-text-secondary);
}

.aside-muted {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.65;
  color: var(--mm-text-muted);
}

.aside-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.aside-list li {
  display: flex;
  flex-direction: column;
  gap: 3px;
  font-size: 12.5px;
  color: var(--mm-text);
  line-height: 1.5;
}

.aside-link {
  border: none;
  background: transparent;
  padding: 0;
  text-align: left;
  color: var(--mm-text);
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
}

.aside-link:hover {
  color: var(--mm-primary);
}

.aside-course {
  font-size: 11.5px;
  color: var(--mm-text-muted);
}

.course-skeleton {
  background: var(--mm-surface);
  border: 1px solid var(--mm-border);
  border-radius: var(--mm-radius-panel);
  padding: 20px;
}

@media (max-width: 1080px) {
  .course-body {
    grid-template-columns: 1fr;
  }
  .course-aside {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  }
}

@media (max-width: 760px) {
  .course-hero {
    flex-direction: column;
    max-height: none;
    padding: 16px;
  }
  .hero-progress {
    width: 100%;
    border-left: none;
    border-top: 1px solid var(--mm-border);
    padding: 12px 0 0;
  }
  .chapter-row {
    flex-wrap: wrap;
    padding: 12px;
  }
  .chapter-row > .el-button {
    margin-left: 54px;
  }
}
</style>
