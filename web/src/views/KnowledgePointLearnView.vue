<script setup lang="ts">
/**
 * 章节学习工作区（个性化课程学习中心的第二层）。
 *
 * 结构：左侧章节目录（可收起）｜右侧正文。正文内依次为
 * 面包屑 → 章节标题 → 核心知识 / 拓展知识 / 参考资料 →
 * 学习资源 → 三维演示（仅有关联资产时）→ 章节练习 → 上一章 / 完成本章 / 下一章。
 * 「AI 助教」在右侧抽屉里打开，边看知识点边提问，不跳转到整页助手。
 *
 * 正文按 `mm_chunk_knowledge_point.relation_type` 分区渲染，长内容分段但
 * **不截断**公式与表格（见 utils/contentSplit.ts）；不显示原始书籍信息、
 * chunk id 与数据库记录堆列。
 *
 * 进度口径：进入本章只建立/刷新 `in_progress`；只有点「完成本章」才写
 * `completed`（学习路径里完成对应步骤也会同步，见后端）。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import * as learningApi from '@/api/learning'
import MarkdownView from '@/components/MarkdownView.vue'
import AssistantChat from '@/components/AssistantChat.vue'
import * as teachingApi from '@/api/teachingResources'
import KnowledgeAssetSection from '@/components/teaching-resources/KnowledgeAssetSection.vue'
import TeachingObservationDialog from '@/components/teaching-resources/TeachingObservationDialog.vue'
import { splitContentSegments } from '@/utils/contentSplit'
import { chapterStateLabel, chapterStateTone, masteryPercent } from '@/utils/learning'
import { assistantPanelOpen } from '@/utils/assistantPanel'
import type {
  ChapterCard,
  ChapterDetail,
  ChapterSectionItem,
  LearningOverview,
  TeachingExperimentItem,
  TeachingResourceItem,
} from '@/api/types'

const route = useRoute()
const router = useRouter()

const courseUuid = computed(() => String(route.params.courseUuid))
const knowledgePointId = computed(() => Number(route.params.knowledgePointId))

const detail = ref<ChapterDetail | null>(null)
/** 本课程全部章节：左侧目录树用（与学习首页同一份数据源） */
const overview = ref<LearningOverview | null>(null)
/** 章节目录默认展开：学生抱怨"看不到别的章节"，这是主要导航 */
const tocOpen = ref(true)
/** 右侧 AI 助教面板（跨章节保持开合状态，见 utils/assistantPanel） */
const assistantOpen = assistantPanelOpen
const loading = ref(false)
const loadError = ref('')
const completing = ref(false)
/** 完成本章后本地立即反映状态，避免整页重载把阅读位置打回顶部 */
const justCompleted = ref(false)
const loadMoreSentinel = ref<HTMLDivElement | null>(null)
let autoObserver: IntersectionObserver | null = null

onMounted(load)
onBeforeUnmount(() => autoObserver?.disconnect())

const teachingResources = ref<TeachingResourceItem[]>([])
const teachingExperiments = ref<TeachingExperimentItem[]>([])
const activeResource = ref<TeachingResourceItem | null>(null)
const observationOpen = ref(false)

async function load(): Promise<void> {
  loading.value = true
  loadError.value = ''
  activeResource.value = null
  observationOpen.value = false
  try {
    // 章节正文、教学资源与进度记录无依赖：并行加载，失败项不废掉正文。
    const [chapter, progress, courseOverview, resources] = await Promise.all([
      learningApi.getChapterDetail(courseUuid.value, knowledgePointId.value),
      learningApi.touchChapter(courseUuid.value, knowledgePointId.value).catch(() => null),
      // 目录只是导航：加载失败不阻塞正文
      learningApi.getLearningOverview(courseUuid.value).catch(() => null),
      teachingApi
        .getTeachingResources(knowledgePointId.value)
        .catch(() => ({ resources: [], experiments: [] })),
    ])
    if (courseOverview) overview.value = courseOverview
    teachingResources.value = resources.resources ?? []
    teachingExperiments.value = resources.experiments ?? []
    detail.value = progress
      ? { ...chapter, progress, chapter: { ...chapter.chapter, status: progress.status } }
      : chapter
  } catch (error) {
    loadError.value = error instanceof Error ? error.message : '加载失败'
    detail.value = null
    teachingResources.value = []
    teachingExperiments.value = []
  } finally {
    loading.value = false
    await nextTick()
    setupAutoLoad()
  }
}

const chapterTitle = computed(() => detail.value?.chapter.title ?? '')

/**
 * 左侧目录：按教材分组（工程力学 = 理论力学 + 材料力学，两本教材章号都从 1 开始），
 * 只有一门教材时直接平铺，不显示多余的分组标题。
 */
const tocGroups = computed<Array<{ label: string; rows: ChapterCard[] }>>(() => {
  const groups: Array<{ label: string; rows: ChapterCard[] }> = []
  for (const row of overview.value?.chapters ?? []) {
    const label = row.group_label ?? ''
    const last = groups[groups.length - 1]
    if (last && last.label === label) last.rows.push(row)
    else groups.push({ label, rows: [row] })
  }
  return groups
})

const hasMultipleGroups = computed(
  () => tocGroups.value.filter((group) => group.label).length > 1,
)

/** 标题本身带「第N章」，目录里拆成章号与标题两段，避免重复占行 */
function tocTitle(row: ChapterCard): string {
  const stripped = row.title.replace(/^第\s*\d+\s*章\s*/, '')
  return stripped || row.title
}

function openChapter(kpId: number): void {
  if (kpId === knowledgePointId.value) return
  router.push({
    name: 'chapter-learn',
    params: { courseUuid: courseUuid.value, knowledgePointId: kpId },
  })
}

/** 分区顺序由后端下发，前端不再维护第二份 core/supplementary/reference 顺序。 */
const sectionKeys = computed<string[]>(() => detail.value?.section_order ?? [])

/**
 * 正文分批渲染：一章最多上千篇知识内容（实测机械设计第2章 1384 篇），
 * 一次全渲染会把浏览器卡死。分批只为**渲染节奏**：每篇都完整出现，
 * 不截断、不省略，点「显示更多」或滚到底继续。
 *
 * 已加载条数以**实际拿到的条数**为准（首屏由详情接口给 20 条，之后每批
 * 30 条）。早期版本用"分批计数"当已加载量，服务端首屏 20 条而计数从 30
 * 起算，21–25 篇的分区会被算成"没有剩余"，正文直接丢掉。
 */
const PAGE_SIZE = 30
/** 从分页接口继续加载的正文（首屏之外），按分区缓存在前端。 */
const extraItems = reactive<Record<string, ChapterSectionItem[]>>({})
const loadingSection = reactive<Record<string, boolean>>({})
/** 拓展/参考分区默认收起，避免把历史语料一次铺满学生页面。 */
const extraOpen = reactive<Record<string, boolean>>({})

function isExtraSection(key: string): boolean {
  return key === 'supplementary' || key === 'reference'
}

function isSectionOpen(key: string): boolean {
  return !isExtraSection(key) || Boolean(extraOpen[key])
}

function toggleExtra(key: string): void {
  extraOpen[key] = !extraOpen[key]
}

function sectionItems(key: string): ChapterSectionItem[] {
  if (!isSectionOpen(key)) return []
  const summary = detail.value?.sections?.[key]
  return [...(summary?.items ?? []), ...(extraItems[key] ?? [])]
}

function totalCount(key: string): number {
  return detail.value?.sections?.[key]?.total ?? 0
}

function remainingCount(key: string): number {
  return Math.max(0, totalCount(key) - sectionItems(key).length)
}

async function showMore(key: string): Promise<void> {
  if (!isSectionOpen(key)) return
  const loaded = sectionItems(key).length
  if (loadingSection[key]) return
  if (loaded >= totalCount(key)) return
  loadingSection[key] = true
  try {
    const page = await learningApi.getChapterSection(
      courseUuid.value,
      knowledgePointId.value,
      key,
      loaded,
      PAGE_SIZE,
    )
    const fetched = page.items.map(({ title, content }) => ({ title, content }))
    if (!fetched.length) return
    extraItems[key] = [...(extraItems[key] ?? []), ...fetched]
  } catch {
    // 分页失败时保留已加载正文；具体原因由 http 拦截器提示
  } finally {
    loadingSection[key] = false
  }
}

/**
 * 长章节滚动加载：sentinel 进入视口就给还有剩余的分区再放一批。
 * 这样上千篇章节不需要手动点一百多次“显示更多”；仍然不截断任何一篇。
 */
function setupAutoLoad(): void {
  autoObserver?.disconnect()
  const sentinel = loadMoreSentinel.value
  if (!sentinel || typeof IntersectionObserver === 'undefined') return
  autoObserver = new IntersectionObserver((entries) => {
    if (!entries.some((entry) => entry.isIntersecting)) return
    const keys = sectionKeys.value.filter((key) => isSectionOpen(key) && remainingCount(key) > 0)
    if (!keys.length) return
    keys.forEach(showMore)
  })
  autoObserver.observe(sentinel)
}

function sectionEmptyText(key: string): string {
  if (key === 'core') return '本章还没有核心知识正文'
  if (key === 'supplementary') return '暂无拓展知识'
  return '暂无参考资料'
}

/** 正文开头若重复了条目标题，不再重复渲染一次（标题已由 doc-title 显示）。 */
function displayContent(content: string, title: string): string {
  const lines = (content || '').split('\n')
  let first = 0
  while (first < lines.length && !lines[first].trim()) first += 1
  const heading = lines[first]?.match(/^#{1,6}\s+(.+?)\s*$/)
  if (!heading || !title || heading[1].trim() !== title.trim()) return content
  lines.splice(first, 1)
  while (first < lines.length && !lines[first].trim()) lines.splice(first, 1)
  return lines.join('\n')
}

/** 点击教学资源卡片：在弹窗中进入现有三维查看器的教学观察模式。 */
function openTeachingResource(item: TeachingResourceItem): void {
  activeResource.value = item
  observationOpen.value = true
}

async function complete(): Promise<void> {
  completing.value = true
  try {
    const progress = await learningApi.completeChapter(courseUuid.value, knowledgePointId.value)
    if (detail.value) {
      detail.value = { ...detail.value, progress, chapter: { ...detail.value.chapter, status: progress.status } }
    }
    justCompleted.value = true
    ElMessage.success('已完成本章')
  } catch {
    // 具体原因已由 http 拦截器提示
  } finally {
    completing.value = false
  }
}

function goNeighbor(id: number | undefined | null): void {
  if (!id) return
  router.push({
    name: 'chapter-learn',
    params: { courseUuid: courseUuid.value, knowledgePointId: String(id) },
  })
}

function goBack(): void {
  router.push({ name: 'course-detail', params: { courseUuid: courseUuid.value } })
}

function openResources(): void {
  router.push({ name: 'resources', params: { courseUuid: courseUuid.value } })
}

/** 章节练习：跳到练习测评页并按本章知识点筛选，不混入其他课程。 */
function openAssess(): void {
  router.push({
    name: 'assess',
    params: { courseUuid: courseUuid.value },
    query: { kp_id: String(knowledgePointId.value) },
  })
}

function askAssistant(): void {
  // 助教面板占 420px：窄屏下同时开目录会把正文挤到 600px 以内，先收目录。
  if (window.innerWidth < 1800) tocOpen.value = false
  assistantOpen.value = true
}

function resourceTypeLabel(type: string): string {
  return (
    {
      doc: '图文讲义',
      mindmap: '思维导图',
      quiz: '随堂测验',
      reading: '拓展阅读',
      animation: '动画脚本',
    }[type] ?? type
  )
}

const RESOURCE_TONE: Record<string, string> = {
  doc: 'primary',
  mindmap: 'success',
  quiz: 'warning',
  reading: 'info',
  animation: 'danger',
}
</script>

<template>
  <div class="mm-page chapter-shell">
    <!-- 左侧章节目录：默认展开，可收起；点击直接跳到对应章节 -->
    <aside v-if="tocOpen && overview" class="toc">
      <div class="toc-head">
        <span class="toc-head-title">章节目录</span>
        <el-button text size="small" @click="tocOpen = false">收起</el-button>
      </div>
      <div class="toc-body">
        <template v-for="group in tocGroups" :key="group.label || 'all'">
          <div v-if="hasMultipleGroups && group.label" class="toc-group">{{ group.label }}</div>
          <button
            v-for="row in group.rows"
            :key="row.kp_id"
            type="button"
            class="toc-item"
            :class="{ active: row.kp_id === knowledgePointId }"
            @click="openChapter(row.kp_id)"
          >
            <span class="toc-no">第 {{ row.chapter_no }} 章</span>
            <span class="toc-title">{{ tocTitle(row) }}</span>
            <span class="toc-state" :class="`is-${row.status}`" :title="chapterStateLabel(row.status)" />
          </button>
        </template>
      </div>
    </aside>

    <div class="chapter-page">
    <el-skeleton v-if="loading && !detail" :rows="8" animated />

    <el-alert
      v-else-if="loadError"
      type="error"
      show-icon
      :closable="false"
      title="章节内容加载失败"
      :description="loadError"
    >
      <el-button size="small" @click="load">重试</el-button>
    </el-alert>

    <template v-else-if="detail">
      <el-breadcrumb class="crumb" separator="/">
        <el-breadcrumb-item :to="{ name: 'courses' }">课程</el-breadcrumb-item>
        <el-breadcrumb-item
          :to="{ name: 'course-detail', params: { courseUuid: courseUuid } }"
        >
          {{ detail?.course.name ?? '' }}
        </el-breadcrumb-item>
        <el-breadcrumb-item>{{ chapterTitle }}</el-breadcrumb-item>
      </el-breadcrumb>

      <header class="chapter-head">
        <div class="chapter-head-main">
          <div class="chapter-head-tags">
            <span class="chapter-no">
              <template v-if="detail.chapter.group_label">{{ detail.chapter.group_label }} · </template>第 {{ detail.chapter.chapter_no }} 章
            </span>
            <el-tag
              size="small"
              :type="chapterStateTone(detail.chapter.status)"
              effect="plain"
            >
              {{ chapterStateLabel(detail.chapter.status) }}
            </el-tag>
            <el-tag v-if="detail.mastery" size="small" effect="plain">
              掌握度 {{ masteryPercent(detail.mastery.mastery) }}%
            </el-tag>
          </div>
          <h2 class="chapter-title">{{ detail.chapter.title }}</h2>
        </div>
        <div class="chapter-head-actions">
          <el-button v-if="!tocOpen && overview" text @click="tocOpen = true">章节目录</el-button>
          <el-button text @click="goBack">返回课程</el-button>
          <el-button @click="askAssistant">询问 AI 助教</el-button>
        </div>
      </header>

      <!-- 前置知识提醒：只来自 prerequisite 关系 -->
      <el-alert
        v-if="detail.prerequisites.length"
        class="prereq"
        type="info"
        :closable="false"
        show-icon
      >
        <template #title>
          <span class="prereq-title">建议先掌握前置知识</span>
        </template>
        <div class="prereq-list">
          <span v-for="row in detail.prerequisites" :key="row.kp_id" class="prereq-item">
            {{ row.title }}
            <el-tag size="small" :type="chapterStateTone(row.status)" effect="plain">
              {{ chapterStateLabel(row.status) }}
            </el-tag>
            <span v-if="row.course_name !== detail.course.name" class="mm-muted">《{{ row.course_name }}》</span>
          </span>
        </div>
      </el-alert>

      <!-- 正文分区 -->
      <section v-for="key in sectionKeys" :key="key" class="section" :class="{ 'section-collapsed': !isSectionOpen(key) }">
        <div class="section-head">
          <h3>{{ detail.section_labels?.[key] ?? key }}</h3>
          <span class="mm-muted">
            <template v-if="!isSectionOpen(key)">共 {{ totalCount(key) }} 篇，默认收起</template>
            <template v-else>共 {{ totalCount(key) }} 篇<span v-if="remainingCount(key) > 0">，已显示 {{ sectionItems(key).length }} 篇</span></template>
          </span>
          <el-button v-if="isExtraSection(key)" text type="primary" size="small" @click="toggleExtra(key)">
            {{ isSectionOpen(key) ? '收起' : '展开' }}
          </el-button>
        </div>
        <template v-if="isSectionOpen(key)">
          <el-empty v-if="!sectionItems(key).length" :description="sectionEmptyText(key)" :image-size="60" />
          <article v-for="(item, index) in sectionItems(key)" :key="`${key}-${index}`" class="doc">
            <h4 v-if="item.title" class="doc-title">{{ item.title }}</h4>
            <MarkdownView
              v-for="(segment, index) in splitContentSegments(displayContent(item.content, item.title))"
              :key="index"
              :content="segment"
            />
          </article>
          <div v-if="remainingCount(key) > 0" class="more-row">
            <el-button text type="primary" @click="showMore(key)">
              显示更多（还有 {{ remainingCount(key) }} 篇）
            </el-button>
          </div>
        </template>
        <p v-else class="extra-hint">展开后按滚动加载，共 {{ totalCount(key) }} 篇</p>
      </section>

      <div ref="loadMoreSentinel" class="load-sentinel" aria-hidden="true"></div>

      <!-- 学习资源 -->
      <section class="section">
        <div class="section-head">
          <h3>学习资源</h3>
          <el-button text size="small" @click="openResources">查看全部</el-button>
        </div>
        <el-empty v-if="!detail.resources.length" description="本章暂时没有学习资源" :image-size="60" />
        <div v-else class="resource-row">
          <div v-for="row in detail.resources" :key="row.id" class="resource-chip">
            <el-tag size="small" :type="RESOURCE_TONE[row.resource_type] ?? 'info'" effect="plain">
              {{ resourceTypeLabel(row.resource_type) }}
            </el-tag>
            <span class="resource-title">{{ row.title }}</span>
            <span class="mm-muted">{{ row.scope === 'chapter' ? '本章' : '课程' }}</span>
            <span v-if="row.degraded" class="mm-muted">原文摘录</span>
          </div>
        </div>
      </section>

      <!-- 三维教学资源：正文与学习资源之后、实验/练习之前；无关联不渲染 -->
      <KnowledgeAssetSection
        :resources="teachingResources"
        :experiments="teachingExperiments"
        :kp-id="knowledgePointId"
        @open="openTeachingResource"
      />

      <TeachingObservationDialog
        v-model="observationOpen"
        :resource="activeResource"
      />

      <!-- 章节练习 -->
      <section class="section">
        <div class="section-head">
          <h3>章节练习</h3>
          <el-button text size="small" @click="openAssess">去练习测评</el-button>
        </div>
        <el-empty v-if="!detail.quizzes.length" description="本章暂时没有练习" :image-size="60" />
        <div v-else class="quiz-row">
          <div v-for="quiz in detail.quizzes" :key="quiz.id" class="quiz-chip">
            <span class="quiz-title">{{ quiz.title }}</span>
            <span class="mm-muted">{{ quiz.question_count }} 题</span>
            <el-button size="small" type="primary" @click="openAssess">开始练习</el-button>
          </div>
        </div>
      </section>

      <!-- 章节导航 -->
      <footer class="chapter-nav">
        <el-button :disabled="!detail.neighbors.previous" @click="goNeighbor(detail.neighbors.previous?.id)">
          <el-icon><ArrowLeft /></el-icon>
          <span class="nav-label">
            上一章<small v-if="detail.neighbors.previous"> · {{ detail.neighbors.previous.title }}</small>
          </span>
        </el-button>
        <el-button
          type="primary"
          :loading="completing"
          :disabled="detail.chapter.status === 'completed'"
          @click="complete"
        >
          {{ detail.chapter.status === 'completed' ? '本章已完成' : '完成本章' }}
        </el-button>
        <el-button :disabled="!detail.neighbors.next" @click="goNeighbor(detail.neighbors.next?.id)">
          <span class="nav-label">
            下一章<small v-if="detail.neighbors.next"> · {{ detail.neighbors.next.title }}</small>
          </span>
          <el-icon><ArrowRight /></el-icon>
        </el-button>
      </footer>

      <p v-if="justCompleted" class="mm-muted done-tip">已记录本章完成，课程进度已更新。</p>
    </template>
    </div>

    <!-- 右侧 AI 助教：固定面板而不是模态抽屉——弹窗会锁住页面，
         而这里要的就是"一边看知识点一边问"，正文必须还能滚动、还能点章节。 -->
    <aside v-if="assistantOpen" class="ai-panel">
      <div class="ai-panel-head">
        <span>AI 助教</span>
        <el-button text size="small" aria-label="收起 AI 助教" @click="assistantOpen = false">
          <el-icon><Close /></el-icon>
        </el-button>
      </div>
      <AssistantChat
        compact
        :history-limit="12"
        :course-uuid="courseUuid"
        :kp-id="knowledgePointId"
        :course-name="detail?.course.name ?? ''"
        :chapter-label="detail ? `第 ${detail.chapter.chapter_no} 章 · ${detail.chapter.title}` : ''"
      />
    </aside>
  </div>
</template>

<style scoped>
/* 左侧目录 + 正文两栏；正文仍按 980 居中，宽屏不会贴边 */
.chapter-shell {
  display: flex;
  align-items: flex-start;
  gap: 16px;
}

.chapter-page {
  flex: 1;
  min-width: 0;
  max-width: 980px;
  margin: 0 auto;
}

.toc {
  position: sticky;
  top: 12px;
  flex: 0 0 236px;
  width: 236px;
  max-height: calc(100vh - 96px);
  display: flex;
  flex-direction: column;
  background: #fff;
  border: 1px solid var(--mm-border);
  border-radius: var(--mm-radius);
  overflow: hidden;
}

.toc-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 7px 8px 7px 12px;
  border-bottom: 1px solid var(--mm-border);
}

.toc-head-title {
  font-size: 13px;
  font-weight: 600;
}

.toc-body {
  flex: 1;
  overflow-y: auto;
  padding: 6px;
}

.toc-group {
  font-size: 12px;
  color: var(--mm-muted);
  padding: 8px 8px 4px;
}

.toc-item {
  display: flex;
  align-items: baseline;
  gap: 6px;
  width: 100%;
  padding: 6px 8px;
  border: 0;
  border-radius: 6px;
  background: none;
  text-align: left;
  cursor: pointer;
  font-size: 12.5px;
  line-height: 1.5;
  color: var(--mm-text);
}

.toc-item:hover {
  background: #f3f6fb;
}

.toc-item.active {
  background: #eef4ff;
  color: var(--mm-primary);
  font-weight: 600;
}

.toc-no {
  flex: none;
  font-size: 11px;
  color: var(--mm-muted);
}

.toc-item.active .toc-no {
  color: var(--mm-primary);
}

.toc-title {
  flex: 1;
  min-width: 0;
}

.toc-state {
  flex: none;
  width: 6px;
  height: 6px;
  margin-left: 2px;
  border-radius: 50%;
  background: #d6dae1;
}

.toc-state.is-in_progress {
  background: #f0a020;
}

.toc-state.is-completed {
  background: #22a06b;
}

/* 右侧 AI 助教：参与布局的一列（sticky 跟随滚动），不遮住正文。
   用模态抽屉会锁住页面，而这里要的是"一边看知识点一边问"。 */
.ai-panel {
  position: sticky;
  top: 12px;
  flex: 0 0 420px;
  width: 420px;
  height: calc(100vh - 96px);
  display: flex;
  flex-direction: column;
  background: #fff;
  border: 1px solid var(--mm-border);
  border-radius: var(--mm-radius);
  overflow: hidden;
}

.ai-panel-head {
  flex: none;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 10px 10px 10px 16px;
  border-bottom: 1px solid var(--mm-border);
  font-size: 14px;
  font-weight: 600;
}

/* 窄屏：助教面板改成贴右浮层，正文不再被压缩 */
@media (max-width: 1200px) {
  .ai-panel {
    position: fixed;
    top: 52px;
    right: 0;
    bottom: 0;
    z-index: 40;
    height: auto;
    width: min(420px, 100vw);
    border-radius: 0;
    box-shadow: -10px 0 28px rgba(15, 23, 42, 0.16);
  }
}

/* 窄屏：目录改成浮层，不挤压正文 */
@media (max-width: 1200px) {
  .toc {
    position: fixed;
    left: 220px;
    top: 64px;
    bottom: 12px;
    z-index: 30;
    width: 260px;
    max-height: none;
    box-shadow: 0 12px 32px rgba(15, 23, 42, 0.18);
  }
}

.crumb {
  margin-bottom: 12px;
}

.chapter-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  background: #fff;
  border: 1px solid var(--mm-border);
  border-radius: var(--mm-radius);
  padding: 18px 20px;
  margin-bottom: 14px;
}

.chapter-head-main {
  min-width: 0;
}

.chapter-head-tags {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.chapter-no {
  font-size: 12px;
  color: var(--mm-muted);
}

.chapter-title {
  margin: 8px 0 6px;
  font-size: 21px;
  line-height: 1.4;
}

.chapter-head-actions {
  flex: none;
  display: flex;
  gap: 8px;
}

.prereq {
  margin-bottom: 14px;
}

.prereq-title {
  font-weight: 600;
}

.prereq-list {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 14px;
  margin-top: 6px;
  font-size: 13px;
}

.prereq-item {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.section {
  background: #fff;
  border: 1px solid var(--mm-border);
  border-radius: var(--mm-radius);
  padding: 16px 20px;
  margin-bottom: 14px;
}

.load-sentinel {
  height: 1px;
}

.section-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 12px;
}

.section-head h3 {
  margin: 0;
  font-size: 16px;
}

.section-head .el-button {
  margin-left: auto;
}

.section-collapsed .section-head {
  margin-bottom: 0;
}

.extra-hint {
  margin: 0;
  color: var(--mm-muted);
  font-size: 13px;
  line-height: 1.7;
}

.doc {
  padding: 4px 0 8px;
}

.doc + .doc {
  border-top: 1px dashed var(--mm-border);
  margin-top: 10px;
}

.more-row {
  display: flex;
  justify-content: center;
  padding-top: 10px;
  border-top: 1px dashed var(--mm-border);
}

.doc-title {
  margin: 6px 0 8px;
  font-size: 15px;
}

.resource-row,
.quiz-row {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.resource-chip,
.quiz-chip {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  border: 1px solid var(--mm-border);
  border-radius: 8px;
  padding: 9px 12px;
  font-size: 13px;
  background: #fcfcfd;
}

.resource-title,
.quiz-title {
  font-weight: 500;
}

.quiz-chip .el-button {
  margin-left: auto;
}

.viewer-wrap {
  margin-bottom: 12px;
}

.viewer-wrap:last-child {
  margin-bottom: 0;
}

.chapter-nav {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  background: #fff;
  border: 1px solid var(--mm-border);
  border-radius: var(--mm-radius);
  padding: 14px 18px;
}

.nav-label {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.nav-label small {
  color: var(--mm-muted);
  font-size: 12px;
  max-width: 220px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.done-tip {
  margin: 10px 2px 0;
  font-size: 12px;
}

@media (max-width: 760px) {
  .chapter-head {
    flex-direction: column;
  }
}
</style>
