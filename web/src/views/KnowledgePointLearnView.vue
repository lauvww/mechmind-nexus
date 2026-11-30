<script setup lang="ts">
/**
 * 章节学习工作区（个性化课程学习中心的第二层）。
 *
 * 结构：面包屑 → 章节标题与简介 → 核心知识 / 拓展知识 / 参考资料 →
 * 学习资源 → 三维演示（仅有关联资产时）→ 章节练习 → 上一章 / 完成本章 / 下一章。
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
import Asset3DViewer from '@/components/Asset3DViewer.vue'
import { splitContentSegments } from '@/utils/contentSplit'
import { mediaUrl } from '@/utils/media'
import { chapterStateLabel, chapterStateTone, masteryPercent } from '@/utils/learning'
import type { ChapterDetail, ChapterSectionItem } from '@/api/types'

const route = useRoute()
const router = useRouter()

const courseUuid = computed(() => String(route.params.courseUuid))
const knowledgePointId = computed(() => Number(route.params.knowledgePointId))

const detail = ref<ChapterDetail | null>(null)
const loading = ref(false)
const loadError = ref('')
const completing = ref(false)
/** 完成本章后本地立即反映状态，避免整页重载把阅读位置打回顶部 */
const justCompleted = ref(false)
const loadMoreSentinel = ref<HTMLDivElement | null>(null)
let autoObserver: IntersectionObserver | null = null

onMounted(load)
onBeforeUnmount(() => autoObserver?.disconnect())

async function load(): Promise<void> {
  loading.value = true
  loadError.value = ''
  try {
    // 章节正文与进度记录无依赖：并行加载，进度失败只提示，不废掉已加载正文。
    const [chapter, progress] = await Promise.all([
      learningApi.getChapterDetail(courseUuid.value, knowledgePointId.value),
      learningApi.touchChapter(courseUuid.value, knowledgePointId.value).catch(() => null),
    ])
    detail.value = progress
      ? { ...chapter, progress, chapter: { ...chapter.chapter, status: progress.status } }
      : chapter
  } catch (error) {
    loadError.value = error instanceof Error ? error.message : '加载失败'
    detail.value = null
  } finally {
    loading.value = false
    await nextTick()
    setupAutoLoad()
  }
}

const chapterTitle = computed(() => detail.value?.chapter.title ?? '')
const chapterDescription = computed(() => detail.value?.chapter.description ?? '')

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

function sectionItems(key: string): ChapterSectionItem[] {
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
    const keys = sectionKeys.value.filter((key) => remainingCount(key) > 0)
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

/** 三维演示只在确实关联了已发布资产时出现，否则整个分区不渲染。 */
const assets = computed(() => detail.value?.assets3d ?? [])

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
  router.push({
    name: 'assistant',
    query: {
      course_uuid: courseUuid.value,
      kp_id: String(knowledgePointId.value),
    },
  })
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
  <div class="mm-page chapter-page">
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
          <p v-if="chapterDescription" class="chapter-intro">{{ chapterDescription }}</p>
          <p v-else class="mm-muted chapter-intro">本章暂无简介。</p>
        </div>
        <div class="chapter-head-actions">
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
      <section v-for="key in sectionKeys" :key="key" class="section">
        <div class="section-head">
          <h3>{{ detail.section_labels?.[key] ?? key }}</h3>
          <span class="mm-muted">
            共 {{ totalCount(key) }} 篇<span v-if="remainingCount(key) > 0">，已显示 {{ sectionItems(key).length }} 篇</span>
          </span>
        </div>
        <el-empty v-if="!sectionItems(key).length" :description="sectionEmptyText(key)" :image-size="60" />
        <article v-for="(item, index) in sectionItems(key)" :key="`${key}-${index}`" class="doc">
          <h4 v-if="item.title" class="doc-title">{{ item.title }}</h4>
          <MarkdownView
            v-for="(segment, index) in splitContentSegments(item.content)"
            :key="index"
            :content="segment"
          />
        </article>
        <div v-if="remainingCount(key) > 0" class="more-row">
          <el-button text type="primary" @click="showMore(key)">
            显示更多（还有 {{ remainingCount(key) }} 篇）
          </el-button>
        </div>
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

      <!-- 三维演示：仅有关联资产时渲染 -->
      <section v-if="assets.length" class="section">
        <div class="section-head">
          <h3>三维演示</h3>
          <span class="mm-muted">{{ assets.length }} 个模型</span>
        </div>
        <div v-for="asset in assets" :key="asset.id" class="viewer-wrap">
          <Asset3DViewer
            :glb-path="mediaUrl(asset.glb_path)"
            :manifest="asset.manifest"
            :hotspots="asset.hotspots"
            :height="420"
            :title="asset.name"
          />
        </div>
      </section>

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
</template>

<style scoped>
.chapter-page {
  max-width: 980px;
  /* 只设 max-width 会让整页贴在左侧（宽屏下右侧空一大片），必须自己居中：
     el-main 不给内容居中，页面根节点设了宽度上限就要配 auto 外边距。 */
  margin: 0 auto;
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

.chapter-intro {
  margin: 0;
  font-size: 13.5px;
  line-height: 1.75;
  color: var(--mm-text);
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
