<script setup lang="ts">
/**
 * 课程学习首页（个性化课程学习中心）。
 *
 * 这一页是**学生视角**：课程介绍、学习功能入口、我的学习情况、智能学习建议、
 * 课程章节目录。教师/管理员也看同一套学习视图，维护能力已迁移到
 * `/courses/:courseUuid/manage`（CourseManageView），这里只留一个入口按钮。
 *
 * 目录卡片刻意不显示知识点编码、知识内容条数、数据库 id 与编辑删除按钮——
 * 那些是维护视图的信息，不是学习信息。进度与掌握度分开统计：进度来自
 * `mm_knowledge_point_progress` 的真实章节记录，掌握度来自测评 EMA，
 * 没有记录时显示空态而不是 0%。
 */
import { computed, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import * as learningApi from '@/api/learning'
import { useAuthStore } from '@/stores/auth'
import type {
  ChapterCard,
  ChapterState,
  ContinueKind,
  LearningOverview,
} from '@/api/types'
import {
  CHAPTER_STATE_LABEL,
  CHAPTER_STATE_TONE,
  chapterStateLabel,
  chapterStateTone,
  masteryPercent,
  masteryTone,
} from '@/utils/learning'

const auth = useAuthStore()
const route = useRoute()
const router = useRouter()

const courseUuid = computed(() => String(route.params.courseUuid))
const detail = ref<LearningOverview | null>(null)
const loading = ref(false)
const loadError = ref('')

/** 维护入口：仅课程负责人或管理员（与后端 ensure_can_edit 一致）。 */
const canManage = computed(() => auth.canEditCourse(detail.value?.course ?? null))

const keyword = ref('')
const stateFilter = ref<'all' | ChapterState>('all')

const CONTINUE_LABEL: Record<ContinueKind, string> = {
  resume: '继续学习',
  path: '按学习路径',
  weak: '补薄弱',
  first: '开始学习',
  all_done: '巩固复习',
}

onMounted(load)

async function load(): Promise<void> {
  loading.value = true
  loadError.value = ''
  try {
    detail.value = await learningApi.getLearningOverview(courseUuid.value)
  } catch (error) {
    loadError.value = error instanceof Error ? error.message : '加载失败'
    detail.value = null
  } finally {
    loading.value = false
  }
}

const summary = computed(() => detail.value?.summary ?? null)

/** 章节目录：本地搜索 + 状态筛选（章节量不大，不必每次敲键都请求后端）。 */
const chapters = computed<ChapterCard[]>(() => {
  const rows = detail.value?.chapters ?? []
  const text = keyword.value.trim()
  return rows.filter((row) => {
    if (stateFilter.value !== 'all' && row.status !== stateFilter.value) return false
    if (!text) return true
    return (
      row.title.includes(text) ||
      row.description.includes(text) ||
      String(row.chapter_no).includes(text)
    )
  })
})

function openChapter(chapter: { kp_id: number }): void {
  router.push({
    name: 'chapter-learn',
    params: { courseUuid: courseUuid.value, knowledgePointId: String(chapter.kp_id) },
  })
}

function startLearning(): void {
  const target = detail.value?.suggestions.continue
  if (target) openChapter(target)
}

function askAssistant(): void {
  router.push({
    name: 'assistant',
    query: { course_uuid: courseUuid.value },
  })
}

function openResources(): void {
  router.push({ name: 'resources', params: { courseUuid: courseUuid.value } })
}

function openPaths(): void {
  router.push({ name: 'paths', params: { courseUuid: courseUuid.value } })
}

function openAssess(): void {
  router.push({ name: 'assess', params: { courseUuid: courseUuid.value } })
}

function openManage(): void {
  router.push({ name: 'course-manage', params: { courseUuid: courseUuid.value } })
}
</script>

<template>
  <div class="mm-page">
    <el-skeleton v-if="loading && !detail" :rows="6" animated />

    <el-alert
      v-else-if="loadError"
      type="error"
      show-icon
      :closable="false"
      title="课程学习内容加载失败"
      :description="loadError"
    >
      <el-button size="small" @click="load">重试</el-button>
    </el-alert>

    <template v-else-if="detail">
      <!-- 课程头部：左侧课程信息 + 进度，右侧空白区直接变成入口卡片 -->
      <section class="course-head">
        <div class="head-info">
          <div class="intro-tags">
            <el-tag v-if="detail.course.category" size="small" effect="plain">
              {{ detail.course.category }}
            </el-tag>
          </div>
          <h2 class="intro-title">{{ detail.course.name }}</h2>
          <p class="intro-desc">{{ detail.course.description || '这门课还没有简介。' }}</p>
          <div class="head-bottom">
            <div class="intro-actions">
              <el-button type="primary" size="small" :disabled="!detail.chapters.length" @click="startLearning">
                {{ detail.suggestions.continue ? CONTINUE_LABEL[detail.suggestions.continue.kind] : '开始学习' }}
              </el-button>
              <el-button size="small" @click="askAssistant">询问 AI 助教</el-button>
              <el-button v-if="canManage" text size="small" @click="openManage">课程维护</el-button>
            </div>
          </div>
        </div>

        <div v-if="summary" class="head-progress">
          <el-progress type="dashboard" :percentage="summary.progress_percent" :width="100" />
          <div class="intro-progress-text">
            已完成 {{ summary.completed }} / {{ summary.total_chapters }} 章
          </div>
        </div>

        <div class="head-entries">
          <div class="entry-card" role="button" tabindex="0" @click="openResources" @keydown.enter="openResources">
            <el-icon><Reading /></el-icon>
            <div>
              <div class="entry-title">学习资源</div>
              <div class="mm-muted entry-desc">讲义、导图、拓展阅读</div>
            </div>
          </div>
          <div class="entry-card" role="button" tabindex="0" @click="openPaths" @keydown.enter="openPaths">
            <el-icon><Guide /></el-icon>
            <div>
              <div class="entry-title">学习路径</div>
              <div class="mm-muted entry-desc">按你的情况安排顺序</div>
            </div>
          </div>
          <div class="entry-card" role="button" tabindex="0" @click="openAssess" @keydown.enter="openAssess">
            <el-icon><EditPen /></el-icon>
            <div>
              <div class="entry-title">练习测评</div>
              <div class="mm-muted entry-desc">练习、批改与薄弱点</div>
            </div>
          </div>
        </div>
      </section>

      <!-- 课程章节目录 -->
      <section class="panel">
        <div class="section-head">
          <h3>课程章节目录</h3>
          <div class="filters">
            <el-input
              v-model="keyword"
              placeholder="搜索章节"
              clearable
              size="small"
              style="width: 180px"
            />
            <el-select v-model="stateFilter" size="small" style="width: 120px">
              <el-option label="全部章节" value="all" />
              <el-option label="待学习" value="not_started" />
              <el-option label="学习中" value="in_progress" />
              <el-option label="已完成" value="completed" />
            </el-select>
          </div>
        </div>

        <el-empty
          v-if="!chapters.length"
          :description="detail.chapters.length ? '没有符合条件的章节' : '这门课还没有章节'"
          :image-size="60"
        />

        <div v-else class="chapter-grid">
          <article
            v-for="chapter in chapters"
            :key="chapter.kp_id"
            class="chapter-card"
            :class="`state-${chapter.status}`"
            role="button"
            tabindex="0"
            :aria-label="`学习章节：${chapter.title}`"
            @click="openChapter(chapter)"
            @keydown.enter="openChapter(chapter)"
            @keydown.space.prevent="openChapter(chapter)"
          >
            <div class="chapter-card-head">
              <span class="chapter-no">
                <template v-if="chapter.group_label">{{ chapter.group_label }} · </template>第 {{ chapter.chapter_no }} 章
              </span>
              <el-tag size="small" :type="CHAPTER_STATE_TONE[chapter.status]" effect="plain">
                {{ CHAPTER_STATE_LABEL[chapter.status] }}
              </el-tag>
            </div>
            <h4 class="chapter-title">{{ chapter.title }}</h4>
            <p v-if="chapter.description" class="mm-muted chapter-desc">{{ chapter.description }}</p>
            <div class="chapter-card-foot">
              <span v-if="chapter.mastery !== null" class="mm-muted">
                掌握度 {{ masteryPercent(chapter.mastery) }}%
              </span>
              <span v-else class="mm-muted">未测评</span>
              <span class="chapter-go">进入学习 →</span>
            </div>
          </article>
        </div>
      </section>

      <div class="insight-grid">
      <!-- 我的课程学习情况 -->
      <section v-if="summary" class="panel">
        <div class="section-head">
          <h3>我的课程学习情况</h3>
          <span class="mm-muted">进度按章节记录计算，与知识掌握度分开统计</span>
        </div>
        <div class="stat-row">
          <div class="stat">
            <div class="stat-value success">{{ summary.completed }}</div>
            <div class="mm-muted">已完成章节</div>
          </div>
          <div class="stat">
            <div class="stat-value warning">{{ summary.in_progress }}</div>
            <div class="mm-muted">学习中章节</div>
          </div>
          <div class="stat">
            <div class="stat-value">{{ summary.not_started }}</div>
            <div class="mm-muted">待学习章节</div>
          </div>
          <div class="stat">
            <div class="stat-value">{{ summary.progress_percent }}%</div>
            <div class="mm-muted">课程进度</div>
          </div>
        </div>

        <div class="mastery">
          <div class="mastery-head">
            <span class="mastery-title">知识掌握情况</span>
            <span v-if="summary.has_mastery_records" class="mm-muted">
              掌握良好 {{ summary.mastered }} · 待加强 {{ summary.weak }}
            </span>
            <span v-else class="mm-muted">完成练习测评后这里会显示真实掌握度</span>
          </div>
          <p v-if="!detail.mastery.length" class="empty-line">暂无掌握度记录</p>
          <div v-else class="mastery-list">
            <div v-for="row in detail.mastery" :key="row.kp_id" class="mastery-row">
              <div class="mastery-row-head">
                <span class="mastery-name">{{ row.kp_title }}</span>
                <el-tag v-if="row.weak" size="small" type="danger" effect="plain">薄弱</el-tag>
                <span class="mm-muted">{{ masteryPercent(row.mastery) }}%</span>
              </div>
              <el-progress
                :percentage="masteryPercent(row.mastery) ?? 0"
                :status="masteryTone(row.mastery)"
                :stroke-width="8"
              />
              <div class="mm-muted mastery-meta">作答 {{ row.attempts }} 次</div>
            </div>
          </div>
        </div>
      </section>

      <!-- 智能学习建议 -->
      <section class="panel">
        <div class="section-head">
          <h3>智能学习建议</h3>
        </div>
        <div class="advice">
          <div v-if="detail.suggestions.continue" class="advice-card primary">
            <div class="advice-label">{{ CONTINUE_LABEL[detail.suggestions.continue.kind] }}</div>
            <div class="advice-title">{{ detail.suggestions.continue.title }}</div>
            <div class="mm-muted advice-reason">{{ detail.suggestions.continue.reason }}</div>
            <el-button size="small" type="primary" @click="startLearning">进入这一章</el-button>
          </div>

          <div class="advice-card">
            <div class="advice-label">建议复习</div>
            <template v-if="detail.suggestions.review.length">
              <div
                v-for="row in detail.suggestions.review"
                :key="row.kp_id"
                class="advice-item"
                @click="openChapter(row)"
              >
                <span class="advice-item-title">{{ row.title }}</span>
                <span class="mm-muted">掌握度 {{ masteryPercent(row.mastery) }}%</span>
              </div>
            </template>
            <p v-else class="empty-line">暂无薄弱章节，保持练习即可</p>
          </div>

          <div class="advice-card">
            <div class="advice-label">前置知识提醒</div>
            <template v-if="detail.suggestions.prerequisites.length">
              <div v-for="row in detail.suggestions.prerequisites" :key="row.kp_id" class="advice-item static">
                <span class="advice-item-title">{{ row.title }}</span>
                <el-tag size="small" :type="chapterStateTone(row.status)" effect="plain">
                  {{ chapterStateLabel(row.status) }}
                </el-tag>
                <span v-if="row.course_name !== detail.course.name" class="mm-muted">来自《{{ row.course_name }}》</span>
              </div>
            </template>
            <p v-else class="empty-line">暂无前置知识提醒</p>
          </div>
        </div>
      </section>
      </div>
    </template>
  </div>
</template>

<style scoped>
.course-head {
  display: grid;
  grid-template-columns: minmax(280px, 0.9fr) auto 1.1fr;
  gap: 14px;
  background: #fff;
  border: 1px solid var(--mm-border);
  border-radius: var(--mm-radius);
  padding: 12px 14px;
  margin-bottom: 12px;
}

.head-info {
  min-width: 0;
  display: flex;
  flex-direction: column;
}

.head-bottom {
  margin-top: auto;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.head-progress {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: flex-start;
  gap: 6px;
  align-self: start;
  padding-top: 6px;
}

.intro-tags {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}

.intro-title {
  margin: 4px 0 3px;
  font-size: 18px;
  line-height: 1.25;
}

.intro-desc {
  margin: 0 0 8px;
  font-size: 12.5px;
  line-height: 1.55;
  color: var(--mm-text);
}

.intro-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.intro-progress-text {
  font-size: 12px;
  color: var(--mm-muted);
  line-height: 1.4;
}

.head-entries {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 8px;
  align-items: stretch;
}

.entry-card {
  display: flex;
  gap: 8px;
  align-items: center;
  background: #fcfcfd;
  border: 1px solid var(--mm-border);
  border-radius: 10px;
  padding: 8px 10px;
  cursor: pointer;
  transition: 0.15s;
  min-width: 0;
}

.entry-card:hover {
  border-color: var(--mm-primary);
  background: #f5f9ff;
}

.entry-card .el-icon {
  font-size: 17px;
  color: var(--mm-primary);
}

.entry-title {
  font-weight: 600;
  font-size: 12.5px;
}

.entry-desc {
  font-size: 11px;
  margin-top: 2px;
  line-height: 1.4;
}

.panel {
  background: #fff;
  border: 1px solid var(--mm-border);
  border-radius: var(--mm-radius);
  padding: 12px 14px;
  margin-bottom: 12px;
}

.section-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 8px;
}

.section-head h3 {
  margin: 0;
  font-size: 16px;
}

.filters {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

.stat-row {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 18px;
}

.stat {
  display: flex;
  align-items: baseline;
  gap: 6px;
}

.stat-value {
  font-size: 17px;
  font-weight: 600;
  color: var(--mm-primary);
}

.stat-value.success {
  color: #16a34a;
}

.stat-value.warning {
  color: #d97706;
}

.insight-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(330px, 1fr));
  gap: 12px;
  align-items: start;
}

.empty-line {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--mm-muted);
}

.mastery {
  margin-top: 10px;
  border-top: 1px dashed var(--mm-border);
  padding-top: 10px;
}

.mastery-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 10px;
}

.mastery-title {
  font-weight: 600;
  font-size: 14px;
}

.mastery-list {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
  gap: 8px;
}

.mastery-row-head {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  margin-bottom: 4px;
}

.mastery-name {
  font-weight: 500;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.mastery-meta {
  font-size: 11px;
  margin-top: 2px;
}

.advice {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(190px, 1fr));
  gap: 8px;
  align-items: start;
}

.advice-card {
  border: 1px solid var(--mm-border);
  border-radius: 10px;
  padding: 10px 12px;
  background: #fcfcfd;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.advice-card.primary {
  border-color: #bfdbfe;
  background: #f5f9ff;
}

.advice-label {
  font-size: 12px;
  font-weight: 600;
  letter-spacing: 0.5px;
  color: var(--mm-primary);
}

.advice-title {
  font-size: 15px;
  font-weight: 600;
}

.advice-reason {
  font-size: 12px;
  line-height: 1.6;
}

.advice-card .el-button {
  align-self: flex-start;
}

.advice-item {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  font-size: 13px;
  padding: 6px 0;
  border-bottom: 1px dashed var(--mm-border);
  cursor: pointer;
}

.advice-item:last-child {
  border-bottom: none;
}

.advice-item.static {
  cursor: default;
}

.advice-item-title {
  font-weight: 500;
}

.chapter-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(230px, 1fr));
  gap: 10px;
}

.chapter-card {
  border: 1px solid var(--mm-border);
  border-left-width: 4px;
  border-radius: 10px;
  padding: 10px 12px;
  background: #fff;
  cursor: pointer;
  transition: 0.15s;
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.chapter-card:hover {
  border-color: var(--mm-primary);
  box-shadow: 0 6px 18px rgba(31, 111, 235, 0.08);
}

.chapter-card.state-completed {
  border-left-color: #16a34a;
}

.chapter-card.state-in_progress {
  border-left-color: #d97706;
}

.chapter-card.state-not_started {
  border-left-color: #cbd5e1;
}

.chapter-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.chapter-no {
  font-size: 12px;
  color: var(--mm-muted);
}

.chapter-title {
  margin: 0;
  font-size: 15px;
  line-height: 1.45;
}

.chapter-desc {
  margin: 0;
  font-size: 12px;
  line-height: 1.6;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.chapter-card-foot {
  margin-top: auto;
  padding-top: 8px;
  border-top: 1px dashed var(--mm-border);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 12px;
}

.chapter-go {
  color: var(--mm-primary);
}

@media (max-width: 900px) {
  .course-head {
    grid-template-columns: 1fr;
  }

  .head-entries {
    grid-template-columns: 1fr;
  }
}
</style>
