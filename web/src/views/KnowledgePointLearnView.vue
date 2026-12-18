<script setup lang="ts">
/**
 * 章节阅读工作区：左侧章节目录、中间连续正文、右侧按需展开 AI 助教。
 * 保留真实分区、分页加载、公式/表格渲染、完成章节与跨模块上下文返回。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import * as learningApi from '@/api/learning'
import * as teachingApi from '@/api/teachingResources'
import MarkdownView from '@/components/MarkdownView.vue'
import AssistantChat from '@/components/AssistantChat.vue'
import KnowledgeAssetSection from '@/components/teaching-resources/KnowledgeAssetSection.vue'
import ReadingLayout from '@/layouts/ReadingLayout.vue'
import StatusBadge from '@/components/ui/StatusBadge.vue'
import EmptyState from '@/components/ui/EmptyState.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import { splitContentSegments } from '@/utils/contentSplit'
import { contextQuery } from '@/utils/navigationContext'
import { chapterStateLabel, chapterStateTone } from '@/utils/learning'
import type {
  ChapterCard,
  ChapterDetail,
  ChapterState,
  LearningOverview,
  TeachingExperimentItem,
  TeachingResourceItem,
} from '@/api/types'

const route = useRoute()
const router = useRouter()

const courseUuid = computed(() => String(route.params.courseUuid))
const knowledgePointId = computed(() => Number(route.params.kpId))

const detail = ref<ChapterDetail | null>(null)
const overview = ref<LearningOverview | null>(null)
const teachingResources = ref<TeachingResourceItem[]>([])
const teachingExperiments = ref<TeachingExperimentItem[]>([])

const loading = ref(true)
const loadError = ref('')
const completing = ref(false)
const tocOpen = ref(typeof window === 'undefined' ? true : window.innerWidth >= 1024)
const assistantOpen = ref(false)
const scrollRef = ref<HTMLDivElement | null>(null)
const loadMoreSentinel = ref<HTMLDivElement | null>(null)
let autoObserver: IntersectionObserver | null = null
let lastScrollTop = 0

const PAGE_SIZE = 30
const extraItems = reactive<Record<string, ChapterDetail['sections'][string]['items']>>({})
const loadingSection = reactive<Record<string, boolean>>({})
const extraOpen = reactive<Record<string, boolean>>({})

const chapterTitle = computed(() => detail.value?.chapter.title ?? '')
const sectionKeys = computed<string[]>(() => detail.value?.section_order ?? [])

const tocGroups = computed<Array<{ label: string; rows: ChapterCard[] }>>(() => {
  if (overview.value?.chapters?.length) {
    const groups: Array<{ label: string; rows: ChapterCard[] }> = []
    for (const row of overview.value.chapters) {
      const label = row.group_label ?? ''
      const last = groups[groups.length - 1]
      if (last && last.label === label) last.rows.push(row)
      else groups.push({ label, rows: [row] })
    }
    return groups
  }
  if (!detail.value) return []
  return [
    {
      label: detail.value.chapter.group_label || '',
      rows: [
        {
          kp_id: detail.value.chapter.id,
          title: detail.value.chapter.title,
          chapter_no: detail.value.chapter.chapter_no,
          group_label: detail.value.chapter.group_label || '',
          status: detail.value.chapter.status,
          mastery: detail.value.mastery?.mastery ?? null,
        },
      ],
    },
  ]
})

const multiGroup = computed(() => tocGroups.value.filter((group) => group.label).length > 1)

function storageKey(): string {
  return `mm_reading_${courseUuid.value}_${knowledgePointId.value}`
}

function onChapterScroll(): void {
  lastScrollTop = scrollRef.value?.scrollTop ?? 0
}

function saveReadingState(): void {
  try {
    const el = scrollRef.value
    const scrollTop = el ? el.scrollTop : lastScrollTop
    sessionStorage.setItem(
      storageKey(),
      JSON.stringify({
        scrollTop,
        extraOpen: Object.keys(extraOpen).filter((key) => extraOpen[key]),
      }),
    )
  } catch {
    /* ignore */
  }
}

function restoreReadingState(): void {
  try {
    const raw = sessionStorage.getItem(storageKey())
    if (!raw) return
    const saved = JSON.parse(raw) as { scrollTop?: number; extraOpen?: string[] }
    for (const key of saved.extraOpen ?? []) {
      if (isExtraSection(key)) extraOpen[key] = true
    }
    const target = Math.max(0, saved.scrollTop ?? 0)
    if (!target) return
    // 正文和公式分块渲染后才会有完整高度：连续几帧确认滚动高度足够再定位。
    let attempts = 0
    const apply = (): void => {
      const el = scrollRef.value
      if (!el) return
      attempts += 1
      if (el.scrollHeight - el.clientHeight >= target - 2 || attempts >= 20) {
        el.scrollTop = target
        lastScrollTop = target
        return
      }
      window.requestAnimationFrame(apply)
    }
    window.requestAnimationFrame(apply)
  } catch {
    /* ignore */
  }
}

onMounted(load)

onBeforeUnmount(() => {
  autoObserver?.disconnect()
  autoObserver = null
  saveReadingState()
})

async function load(): Promise<void> {
  loading.value = true
  loadError.value = ''
  try {
    const [chapter, progress, courseOverview, resources] = await Promise.all([
      learningApi.getChapterDetail(courseUuid.value, knowledgePointId.value),
      learningApi.touchChapter(courseUuid.value, knowledgePointId.value).catch(() => null),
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
    loadError.value = (error as Error).message || '章节内容暂时无法加载'
    detail.value = null
  } finally {
    loading.value = false
    restoreReadingState()
    await nextTick()
    setupAutoLoad()
  }
}

function isExtraSection(key: string): boolean {
  return key === 'supplementary' || key === 'reference'
}

function isSectionOpen(key: string): boolean {
  return !isExtraSection(key) || Boolean(extraOpen[key])
}

function toggleExtra(key: string): void {
  extraOpen[key] = !extraOpen[key]
  void nextTick(() => setupAutoLoad())
  saveReadingState()
}

function loadedItems(key: string): ChapterDetail['sections'][string]['items'] {
  return [...(detail.value?.sections?.[key]?.items ?? []), ...(extraItems[key] ?? [])]
}

function sectionItems(key: string): ChapterDetail['sections'][string]['items'] {
  return isSectionOpen(key) ? loadedItems(key) : []
}

function totalCount(key: string): number {
  return detail.value?.sections?.[key]?.total ?? 0
}

function remainingCount(key: string): number {
  return Math.max(0, totalCount(key) - loadedItems(key).length)
}

async function showMore(key: string): Promise<void> {
  if (!isSectionOpen(key) || loadingSection[key]) return
  if (loadedItems(key).length >= totalCount(key)) return
  loadingSection[key] = true
  try {
    const page = await learningApi.getChapterSection(
      courseUuid.value,
      knowledgePointId.value,
      key,
      loadedItems(key).length,
      PAGE_SIZE,
    )
    const fetched = page.items.map(({ index, title, content }) => ({ index, title, content }))
    if (fetched.length) extraItems[key] = [...(extraItems[key] ?? []), ...fetched]
  } catch {
    // 保留已加载正文；具体原因由 http 拦截器提示
  } finally {
    loadingSection[key] = false
  }
}

function setupAutoLoad(): void {
  autoObserver?.disconnect()
  const sentinel = loadMoreSentinel.value
  if (!sentinel || typeof IntersectionObserver === 'undefined') return
  autoObserver = new IntersectionObserver(
    (entries) => {
      if (!entries.some((entry) => entry.isIntersecting)) return
      for (const key of sectionKeys.value) {
        if (isSectionOpen(key) && remainingCount(key) > 0) void showMore(key)
      }
    },
    { root: scrollRef.value, rootMargin: '200px 0px' },
  )
  autoObserver.observe(sentinel)
}

function sectionEmptyText(key: string): string {
  if (key === 'core') return '本章还没有核心知识正文'
  if (key === 'supplementary') return '暂无拓展知识'
  return '暂无参考资料'
}

/** 正文开头若重复了条目标题，不再重复排版一遍（页面标题已显示）。 */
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

interface HeadingLink {
  key: string
  index: number
  title: string
  label: string
}

const headingLinks = computed<HeadingLink[]>(() => {
  const list: HeadingLink[] = []
  for (const key of sectionKeys.value) {
    if (!isSectionOpen(key)) continue
    const label = detail.value?.section_labels?.[key] ?? key
    sectionItems(key).forEach((item, index) => {
      if (item.title?.trim()) list.push({ key, index, title: item.title.trim(), label })
    })
  }
  return list
})

function scrollToHeading(link: HeadingLink): void {
  const el = document.getElementById(`doc-${link.key}-${link.index}`)
  if (!el) return
  const reduce = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
  el.scrollIntoView({ behavior: reduce ? 'auto' : 'smooth', block: 'start' })
}

function openTeachingResource(item: TeachingResourceItem): void {
  saveReadingState()
  const assetId = item.asset_id ?? item.asset.id
  void router.push({
    name: 'studio-model',
    params: { assetId: String(assetId) },
    query: contextQuery({ from: 'chapter', courseUuid: courseUuid.value, kpId: knowledgePointId.value }),
  })
}

async function complete(): Promise<void> {
  if (!detail.value || detail.value.chapter.status === 'completed') return
  completing.value = true
  try {
    const progress = await learningApi.completeChapter(courseUuid.value, knowledgePointId.value)
    detail.value = {
      ...detail.value,
      progress,
      chapter: { ...detail.value.chapter, status: progress.status },
    }
  } catch (error) {
    ElMessage.error((error as Error).message || '暂时无法完成本章，请稍后重试。')
  } finally {
    completing.value = false
  }
}

function openChapter(kpId: number): void {
  if (kpId === knowledgePointId.value) return
  saveReadingState()
  void router.push({
    name: 'learn-chapter',
    params: { courseUuid: courseUuid.value, kpId: String(kpId) },
  })
}

function goNeighbor(id: number | undefined | null): void {
  if (!id) return
  openChapter(id)
}

function goBack(): void {
  void router.push({ name: 'learn-course', params: { courseUuid: courseUuid.value } })
}

function openResources(): void {
  void router.push({ name: 'learn-resources', params: { courseUuid: courseUuid.value } })
}

function openAssess(): void {
  void router.push({
    name: 'learn-practice',
    params: { courseUuid: courseUuid.value },
    query: { kp_id: String(knowledgePointId.value) },
  })
}

function askAssistant(): void {
  assistantOpen.value = !assistantOpen.value
}

function stateBadge(status: ChapterState): { label: string; tone: 'success' | 'primary' | 'neutral' } {
  const tone = chapterStateTone(status)
  return {
    label: chapterStateLabel(status),
    tone: status === 'completed' ? 'success' : status === 'in_progress' ? 'primary' : 'neutral',
  }
}

function chapterNoText(row: ChapterCard): string {
  return String(row.chapter_no).padStart(2, '0')
}
</script>

<template>
  <ReadingLayout
    :toc-open="tocOpen"
    :assistant-open="assistantOpen"
    @update:toc-open="tocOpen = $event"
    @update:assistant-open="assistantOpen = $event"
  >
    <template #toc>
      <div class="toc-inner">
        <div class="toc-head">
          <button type="button" class="toc-back" @click="goBack">
            <el-icon><ArrowLeft /></el-icon>
            <span>返回课程</span>
          </button>
          <div class="toc-course">{{ detail?.course.name ?? overview?.course.name ?? '课程' }}</div>
        </div>

        <div v-if="tocGroups.length" class="toc-list">
          <template v-for="(group, groupIndex) in tocGroups" :key="`g-${groupIndex}-${group.label}`">
            <div v-if="multiGroup && group.label" class="toc-group">{{ group.label }}</div>
            <button
              v-for="row in group.rows"
              :key="row.kp_id"
              type="button"
              class="toc-item"
              :class="{ active: row.kp_id === knowledgePointId }"
              :title="row.title"
              :aria-current="row.kp_id === knowledgePointId ? 'page' : undefined"
              @click="openChapter(row.kp_id)"
            >
              <span class="toc-no mm-mono">{{ chapterNoText(row) }}</span>
              <span class="toc-text">{{ row.title }}</span>
              <span
                class="toc-state"
                :class="`state-${row.status}`"
                :title="stateBadge(row.status).label"
                :aria-label="stateBadge(row.status).label"
              ></span>
            </button>
          </template>
        </div>

        <div v-if="headingLinks.length" class="toc-headings">
          <div class="toc-headings-title">本章小节定位</div>
          <button
            v-for="link in headingLinks"
            :key="`${link.key}-${link.index}`"
            type="button"
            class="toc-heading-item"
            @click="scrollToHeading(link)"
          >
            <span class="toc-heading-section">{{ link.label }}</span>
            <span class="toc-heading-text">{{ link.title }}</span>
          </button>
        </div>
      </div>
    </template>

    <div ref="scrollRef" class="chapter-scroll" @scroll.passive="onChapterScroll">
      <div v-if="loading && !detail" class="chapter-state">
        <el-skeleton :rows="8" animated />
      </div>
      <div v-else-if="loadError && !detail" class="chapter-state">
        <ErrorState title="章节内容暂时无法加载" :message="loadError" @retry="load" />
        <div class="chapter-state-actions">
          <el-button @click="goBack">返回课程</el-button>
        </div>
      </div>

      <template v-else-if="detail">
        <div class="chapter-content">
          <nav class="crumbs" aria-label="当前位置">
            <RouterLink :to="{ name: 'learn-courses' }">课程</RouterLink>
            <span aria-hidden="true">/</span>
            <RouterLink :to="{ name: 'learn-course', params: { courseUuid } }">{{ detail.course.name }}</RouterLink>
            <span aria-hidden="true">/</span>
            <span class="crumb-current">{{ detail.chapter.title }}</span>
          </nav>

          <header class="chapter-head">
            <div class="chapter-head-main">
              <div class="chapter-tags">
                <span class="chapter-no">第 {{ detail.chapter.chapter_no }} 章</span>
                <StatusBadge :label="stateBadge(detail.chapter.status).label" :tone="stateBadge(detail.chapter.status).tone" size="small" />
                <span v-if="detail.mastery" class="chapter-mastery">
                  掌握度 {{ Math.round(detail.mastery.mastery * 100) }}%
                </span>
                <span v-else class="chapter-mastery muted">尚未测评</span>
              </div>
              <h1 class="chapter-title">{{ chapterTitle }}</h1>
            </div>
            <div class="chapter-head-actions">
              <el-button size="small" @click="tocOpen = !tocOpen">
                <el-icon><Menu /></el-icon> {{ tocOpen ? '收起目录' : '目录' }}
              </el-button>
              <el-button size="small" :type="assistantOpen ? 'primary' : ''" @click="askAssistant">
                <el-icon><ChatDotRound /></el-icon>
                {{ assistantOpen ? '收起助教' : 'AI 助教' }}
              </el-button>
            </div>
          </header>

          <el-alert
            v-if="detail.prerequisites.length"
            class="prereq"
            type="info"
            :closable="false"
            show-icon
          >
            <template #title>建议先掌握前置知识</template>
            <div class="prereq-list">
              <span v-for="row in detail.prerequisites" :key="`${row.course_name}-${row.kp_id}`" class="prereq-item">
                {{ row.title }}
                <StatusBadge
                  :label="stateBadge(row.status).label"
                  :tone="stateBadge(row.status).tone"
                  size="small"
                />
                <span v-if="row.course_name !== detail.course.name" class="mm-muted">《{{ row.course_name }}》</span>
              </span>
            </div>
          </el-alert>

          <article v-for="key in sectionKeys" :key="key" class="content-section">
            <header class="content-section-head">
              <div class="section-title-row">
                <h2 class="content-section-title">{{ detail.section_labels?.[key] ?? key }}</h2>
                <span class="mm-muted section-count">
                  <template v-if="!isSectionOpen(key)">共 {{ totalCount(key) }} 篇，默认收起</template>
                  <template v-else>
                    共 {{ totalCount(key) }} 篇<template v-if="remainingCount(key) > 0">，已加载 {{ loadedItems(key).length }} 篇</template>
                  </template>
                </span>
              </div>
              <el-button v-if="isExtraSection(key)" text type="primary" size="small" @click="toggleExtra(key)">
                {{ isSectionOpen(key) ? '收起' : '展开' }}
              </el-button>
            </header>

            <template v-if="isSectionOpen(key)">
              <EmptyState
                v-if="!sectionItems(key).length"
                :title="sectionEmptyText(key)"
                tone="empty"
              />
              <article
                v-for="(item, index) in sectionItems(key)"
                :id="`doc-${key}-${index}`"
                :key="`${key}-${index}`"
                class="doc-item"
              >
                <h3 v-if="item.title" class="doc-item-title">{{ item.title }}</h3>
                <MarkdownView
                  v-for="(segment, segIndex) in splitContentSegments(displayContent(item.content, item.title))"
                  :key="segIndex"
                  :content="segment"
                  class="reading-markdown"
                />
              </article>

              <div v-if="remainingCount(key) > 0" class="show-more-row">
                <el-button text type="primary" :loading="loadingSection[key]" @click="showMore(key)">
                  显示更多（还有 {{ remainingCount(key) }} 篇）
                </el-button>
              </div>
            </template>
            <p v-else class="extra-hint">展开后按滚动加载，共 {{ totalCount(key) }} 篇。</p>
          </article>

          <div ref="loadMoreSentinel" class="load-sentinel" aria-hidden="true"></div>

          <section class="content-section learning-resources-block">
            <header class="content-section-head">
              <h2 class="content-section-title">学习资源</h2>
              <el-button text type="primary" size="small" @click="openResources">查看全部</el-button>
            </header>
            <p v-if="!detail.resources.length" class="mm-muted block-empty">本章暂时没有学习资源。</p>
            <div v-else class="resource-list">
              <div v-for="row in detail.resources" :key="row.id" class="resource-row">
                <span class="resource-type">{{ row.resource_type }}</span>
                <span class="resource-title">{{ row.title }}</span>
                <span class="mm-muted">{{ row.scope === 'chapter' ? '本章' : '课程' }}</span>
                <span v-if="row.degraded" class="mm-muted">原文摘录</span>
              </div>
            </div>
          </section>

          <KnowledgeAssetSection
            :resources="teachingResources"
            :experiments="teachingExperiments"
            :course-uuid="courseUuid"
            :knowledge-point-id="knowledgePointId"
            @open="openTeachingResource"
          />

          <section class="content-section practice-block">
            <header class="content-section-head">
              <div>
                <h2 class="content-section-title">章节练习</h2>
                <p class="mm-muted section-hint">完成练习后可以查看掌握情况。</p>
              </div>
              <el-button text type="primary" size="small" @click="openAssess">去练习测评</el-button>
            </header>
            <p v-if="!detail.quizzes.length" class="mm-muted block-empty">本章暂时没有练习。</p>
            <div v-else class="quiz-list">
              <div v-for="quiz in detail.quizzes" :key="quiz.id" class="quiz-row">
                <span class="quiz-title">{{ quiz.title }}</span>
                <span class="mm-muted">{{ quiz.question_count }} 题</span>
                <el-button size="small" type="primary" plain @click="openAssess">开始练习</el-button>
              </div>
            </div>
          </section>
        </div>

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
      </template>
    </div>

    <template #assistant>
      <aside class="assistant-panel" aria-label="AI 助教">
        <header class="assistant-head">
          <div>
            <div class="assistant-title">AI 助教</div>
            <div class="assistant-sub">围绕当前章节提问，也可以问其他课程内容</div>
          </div>
          <el-button text size="small" aria-label="收起 AI 助教" @click="assistantOpen = false">
            <el-icon><Close /></el-icon>
          </el-button>
        </header>
        <AssistantChat
          compact
          :history-limit="12"
          :course-uuid="courseUuid"
          :kp-id="knowledgePointId"
          :course-name="detail?.course.name ?? ''"
          :chapter-label="detail ? `第 ${detail.chapter.chapter_no} 章 · ${detail.chapter.title}` : ''"
        />
      </aside>
    </template>
  </ReadingLayout>
</template>

<style scoped>
.toc-inner {
  padding: 12px 10px 24px;
}

.toc-head {
  padding: 4px 8px 12px;
  border-bottom: 1px solid var(--mm-border);
  margin-bottom: 8px;
}

.toc-back {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  border: none;
  background: transparent;
  color: var(--mm-text-secondary);
  font-size: 12.5px;
  padding: 4px 0;
  cursor: pointer;
}

.toc-back:hover {
  color: var(--mm-primary);
}

.toc-course {
  margin-top: 8px;
  font-size: 14px;
  font-weight: 600;
  color: var(--mm-text);
  line-height: 1.45;
}

.toc-group {
  padding: 10px 8px 4px;
  font-size: 11px;
  font-weight: 600;
  color: var(--mm-text-muted);
}

.toc-item {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  width: 100%;
  border: none;
  background: transparent;
  padding: 8px;
  border-radius: 6px;
  text-align: left;
  cursor: pointer;
  color: var(--mm-text-secondary);
  font-size: 13px;
  line-height: 1.5;
}

.toc-item:hover {
  background: var(--mm-hover-bg);
  color: var(--mm-text);
}

.toc-item.active {
  background: var(--mm-primary-soft);
  color: var(--mm-primary-active);
  font-weight: 600;
}

.toc-no {
  flex: none;
  width: 22px;
  color: var(--mm-text-muted);
  font-size: 11.5px;
  padding-top: 1px;
}

.toc-text {
  flex: 1;
  min-width: 0;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.toc-item:hover .toc-text,
.toc-item:focus-visible .toc-text {
  display: block;
  overflow: visible;
}

.toc-state {
  flex: none;
  width: 7px;
  height: 7px;
  border-radius: 50%;
  margin-top: 6px;
  background: var(--mm-border);
}

.toc-state.state-completed {
  background: var(--mm-success);
}
.toc-state.state-in_progress {
  background: var(--mm-primary);
}

.toc-headings {
  margin-top: 16px;
  padding: 12px 8px 0;
  border-top: 1px solid var(--mm-border);
}

.toc-headings-title {
  font-size: 11px;
  font-weight: 600;
  color: var(--mm-text-muted);
  margin-bottom: 4px;
}

.toc-heading-item {
  display: flex;
  flex-direction: column;
  gap: 1px;
  width: 100%;
  border: none;
  background: transparent;
  padding: 5px 6px;
  border-radius: 5px;
  text-align: left;
  cursor: pointer;
}

.toc-heading-item:hover {
  background: var(--mm-hover-bg);
}

.toc-heading-section {
  font-size: 10.5px;
  color: var(--mm-text-muted);
}

.toc-heading-text {
  font-size: 12px;
  color: var(--mm-text-secondary);
  line-height: 1.45;
}

.chapter-scroll {
  height: 100%;
  min-height: 0;
  overflow-y: auto;
  scroll-behavior: smooth;
  background: var(--mm-bg);
}

.chapter-state {
  max-width: 840px;
  margin: 0 auto;
  padding: 24px;
}

.chapter-state-actions {
  margin-top: 12px;
}

.chapter-content {
  max-width: 840px;
  margin: 0 auto;
  padding: 20px 24px 88px;
}

.crumbs {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  font-size: 12.5px;
  color: var(--mm-text-muted);
  margin-bottom: 12px;
}

.crumbs a {
  color: var(--mm-text-secondary);
}

.crumbs a:hover {
  color: var(--mm-primary);
}

.crumb-current {
  color: var(--mm-text-secondary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 360px;
}

.chapter-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  padding: 18px 20px;
  margin-bottom: 16px;
  background: var(--mm-surface);
  border: 1px solid var(--mm-border);
  border-radius: var(--mm-radius-panel);
}

.chapter-head-main {
  min-width: 0;
}

.chapter-tags {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.chapter-no {
  font-size: 12px;
  color: var(--mm-text-muted);
  font-family: var(--mm-font-mono);
}

.chapter-mastery {
  font-size: 12px;
  color: var(--mm-text-secondary);
}

.chapter-mastery.muted {
  color: var(--mm-text-muted);
}

.chapter-title {
  margin: 8px 0 0;
  font-size: 24px;
  font-weight: 600;
  line-height: 1.35;
}

.chapter-head-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  flex: none;
}

.prereq {
  margin-bottom: 16px;
}

.prereq-list {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 14px;
  margin-top: 4px;
  font-size: 13px;
}

.prereq-item {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.content-section {
  background: var(--mm-surface);
  border: 1px solid var(--mm-border);
  border-radius: var(--mm-radius-panel);
  padding: 16px 20px;
  margin-bottom: 16px;
}

.content-section-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 8px;
}

.section-title-row {
  display: flex;
  align-items: baseline;
  gap: 8px;
  flex-wrap: wrap;
}

.content-section-title {
  margin: 0;
  font-size: 18px;
  font-weight: 600;
}

.section-count {
  font-size: 12px;
}

.section-hint {
  margin: 4px 0 0;
  font-size: 12px;
}

.doc-item {
  padding: 12px 0 6px;
  scroll-margin-top: 16px;
}

.doc-item + .doc-item {
  border-top: 1px solid var(--el-border-color-lighter);
  margin-top: 8px;
}

.doc-item-title {
  margin: 0 0 8px;
  font-size: 17px;
  font-weight: 600;
  line-height: 1.45;
}

.reading-markdown {
  font-size: var(--mm-font-size-reading);
  line-height: var(--mm-line-height-reading);
}

.reading-markdown :deep(p) {
  margin: 0 0 16px;
  font-size: var(--mm-font-size-reading);
  line-height: var(--mm-line-height-reading);
}

.reading-markdown :deep(li) {
  line-height: var(--mm-line-height-reading);
}

.reading-markdown :deep(h1),
.reading-markdown :deep(h2),
.reading-markdown :deep(h3) {
  color: var(--mm-text);
}

.extra-hint,
.block-empty {
  margin: 4px 0 0;
  font-size: 13px;
  color: var(--mm-text-muted);
}

.show-more-row {
  display: flex;
  justify-content: center;
  padding: 8px 0 2px;
  border-top: 1px dashed var(--mm-border);
  margin-top: 8px;
}

.load-sentinel {
  height: 1px;
}

.resource-list,
.quiz-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.resource-row,
.quiz-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  padding: 8px 10px;
  border: 1px solid var(--mm-border);
  border-radius: 6px;
  font-size: 13px;
}

.resource-type {
  font-size: 11.5px;
  color: var(--mm-primary);
  background: var(--mm-primary-soft);
  border-radius: 4px;
  padding: 1px 6px;
}

.resource-title,
.quiz-title {
  font-weight: 500;
}

.quiz-row .el-button {
  margin-left: auto;
}

.chapter-nav {
  position: sticky;
  bottom: 0;
  z-index: 5;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  max-width: 840px;
  margin: 0 auto;
  padding: 10px 24px;
  background: rgba(255, 255, 255, 0.96);
  border-top: 1px solid var(--mm-border);
  backdrop-filter: blur(4px);
}

.nav-label {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  max-width: 240px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.nav-label small {
  color: var(--mm-text-muted);
  font-size: 12px;
  overflow: hidden;
  text-overflow: ellipsis;
}

.assistant-panel {
  height: 100%;
  min-height: 0;
  display: flex;
  flex-direction: column;
  background: var(--mm-surface);
}

.assistant-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 10px 12px 10px 14px;
  border-bottom: 1px solid var(--mm-border);
  flex: none;
}

.assistant-title {
  font-size: 14px;
  font-weight: 600;
}

.assistant-sub {
  margin-top: 2px;
  font-size: 11.5px;
  color: var(--mm-text-muted);
}

@media (max-width: 760px) {
  .chapter-content {
    padding: 12px 12px 88px;
  }
  .chapter-head {
    flex-direction: column;
    padding: 14px;
  }
  .chapter-title {
    font-size: 21px;
  }
  .content-section {
    padding: 12px;
  }
  .chapter-nav {
    padding: 8px 12px;
  }
  .nav-label small {
    display: none;
  }
}
</style>
