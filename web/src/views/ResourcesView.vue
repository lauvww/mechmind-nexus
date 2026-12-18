<script setup lang="ts">
/**
 * 学习资源：生成（同步/流式）、列表、审核。
 *
 * 产品化呈现：
 * 1. 五类资源全部按 `resource_type` 渲染成结构化卡片（讲义分节 / 导图 / 答题卡 /
 *    阅读清单 / 分镜时间轴），不再输出 JSON；
 * 2. 资源生成不再有原文汇编降级模板；失败时显示明确错误，不落库；
 * 3. 无依据返回 refused 时明确展示原因（而不是给一个空资源）；
 * 4. 每个资源都展示完整 citations 与 license。
 */
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import * as mech from '@/api/mechmind'
import { useAuthStore } from '@/stores/auth'
import { useCourseStore } from '@/stores/course'
import CitationList from '@/components/CitationList.vue'
import PageHeader from '@/components/ui/PageHeader.vue'
import EmptyState from '@/components/ui/EmptyState.vue'
import ResourceContent from '@/components/ResourceContent.vue'
import TracePanel from '@/components/TracePanel.vue'
import type { Resource, TraceEvent } from '@/api/types'
import {
  normalizeAnimation,
  normalizeDoc,
  normalizeMindmap,
  normalizeQuiz,
  normalizeReading,
  type MindmapNodeData,
} from '@/utils/resourceContent'

const auth = useAuthStore()
let abortController: AbortController | null = null
let componentUnmounted = false
const route = useRoute()
const router = useRouter()
const store = useCourseStore()
const courseUuid = computed(() => String(route.params.courseUuid))

function backToCourse(): void {
  router.push({ name: 'learn-course', params: { courseUuid: courseUuid.value } })
}
/** 只有课程负责人（或管理员）能生成、审核、删除；与后端权限一致。 */
const canEdit = computed(() => auth.canEditCourse(store.current?.course ?? null))

const resources = ref<Resource[]>([])
const resourceTotal = ref(0)
const loading = ref(false)
const filterType = ref('')
const filterStatus = ref('')
const keyword = ref('')

const generating = ref(false)
const genOpen = ref(false)
const streamMode = ref(true)
const trace = ref<TraceEvent[]>([])
const lastResult = ref<Resource | null>(null)
const refusedReason = ref('')
/** 服务端执行错误（与"资料不足"分开显示） */
const streamError = ref('')
const generateForm = reactive({ kp_id: null as number | null, resource_type: 'doc' })

const detailDialog = ref(false)
const detail = ref<Resource | null>(null)

const TYPES = [
  { value: 'doc', label: '图文讲义' },
  { value: 'mindmap', label: '思维导图' },
  { value: 'quiz', label: '随堂测验' },
  { value: 'reading', label: '拓展阅读' },
  { value: 'animation', label: '动画脚本' },
]
const TYPE_LABEL: Record<string, string> = Object.fromEntries(TYPES.map((t) => [t.value, t.label]))
const STATUS_LABEL: Record<string, string> = { draft: '待审核', approved: '已通过', rejected: '已驳回' }

const points = computed(() => store.current?.knowledge_points ?? [])
const kpTitle = computed(() => {
  const kpId = generateForm.kp_id
  return points.value.find((point) => point.id === kpId)?.title ?? ''
})

/** 根节点代码是内部标识，不直接展示给学生/教师。 */
function kpLabel(point: { code: string; title: string }): string {
  return point.code === 'ROOT' ? '课程总览' : `${point.code} ${point.title}`
}

/** 只保留面向教师的说明，不暴露模型、检索等实现细节。 */
function readableReason(text: string): string {
  if (/知识库|检索|LLM|模型|供应商|降级|无依据|索引/i.test(text)) {
    return '课程资料不足，暂时无法生成。请补充相关课程内容或换个知识点再试。'
  }
  return text
}

/** 列表按关键字过滤：类型/状态走服务端筛选，关键字本地过滤标题。 */
const visibleResources = computed(() => {
  const text = keyword.value.trim().toLowerCase()
  if (!text) return resources.value
  return resources.value.filter((row) => row.title.toLowerCase().includes(text))
})

onBeforeUnmount(() => {
  componentUnmounted = true
  abortController?.abort()
})

onMounted(async () => {
  await store.loadCourse(courseUuid.value)
  if (points.value.length) generateForm.kp_id = points.value[0].id
  await refresh()
})

/** 请求序号：切换筛选时先发的慢请求不能覆盖后发的结果（实测筛选"测验"仍显示讲义）。 */
let listSeq = 0

async function refresh(): Promise<void> {
  const request = ++listSeq
  loading.value = true
  try {
    const page = await mech.listResourcesWithTotal({
      course_uuid: courseUuid.value,
      resource_type: filterType.value || undefined,
      status: filterStatus.value || undefined,
    })
    if (request !== listSeq) return
    resources.value = page.items
    resourceTotal.value = page.total
  } finally {
    if (request === listSeq) loading.value = false
  }
}

async function generate(): Promise<void> {
  if (!generateForm.kp_id) {
    ElMessage.warning('请先选择知识点')
    return
  }
  generating.value = true
  trace.value = []
  lastResult.value = null
  refusedReason.value = ''
  streamError.value = ''
  const typeLabel = TYPE_LABEL[generateForm.resource_type] ?? generateForm.resource_type
  try {
    if (streamMode.value) {
      let pending: Resource | null = null
      abortController?.abort()
      abortController = new AbortController()
      await mech.generateResourceStream(
        {
          course_uuid: courseUuid.value,
          kp_id: generateForm.kp_id,
          resource_type: generateForm.resource_type,
        },
        (event) => {
          if (event.event === 'trace') {
            const payload = event.data as (TraceEvent & { event?: TraceEvent })
            trace.value.push(payload.event ?? payload)
          } else if (event.event === 'result' || event.event === 'done') {
            const payload = event.data as { resource?: Resource }
            if (payload.resource) pending = payload.resource
          } else if (event.event === 'refused') {
            const payload = event.data as { reason: string }
            refusedReason.value = readableReason(payload.reason)
          } else if (event.event === 'error') {
            // 服务端执行失败 ≠ 知识库无依据：不能塞进 refusedReason 显示"已拒绝生成"
            const payload = event.data as { message: string }
            streamError.value = payload.message
          }
        },
        abortController.signal,
      )
      if (pending) {
        lastResult.value = pending
        ElMessage.success(`${typeLabel}生成完成`)
      } else if (streamError.value) {
        ElMessage.error(`生成失败：${streamError.value}`)
      } else if (refusedReason.value) {
        ElMessage.warning('课程资料不足，暂时无法生成')
      }
    } else {
      const result = await mech.generateResource({
        course_uuid: courseUuid.value,
        kp_id: generateForm.kp_id,
        resource_type: generateForm.resource_type,
      })
      trace.value = result.trace ?? []
      if (result.refused) {
        refusedReason.value = readableReason(result.reason ?? '课程资料不足，暂时无法生成')
        ElMessage.warning('已拒绝生成')
      } else if (result.resource) {
        lastResult.value = result.resource
        ElMessage.success(`${typeLabel}生成完成`)
      }
    }
  } catch (error) {
    // 流式 fetch 不走 axios 拦截器：401/网络错误必须自己兜住，否则只有空气泡。
    if (componentUnmounted) return
    const message = error instanceof Error ? error.message : String(error)
    ElMessage.error(`生成失败：${readableReason(message).slice(0, 200)}`)
  } finally {
    if (componentUnmounted) return
    generating.value = false
  }
  // 生成成功与列表刷新失败分开：否则“资源已生成 + 刷新失败”会提示成生成失败。
  try {
    await refresh()
  } catch {
    if (!componentUnmounted) ElMessage.warning('列表刷新失败，请稍后手动刷新')
  }
}

async function review(row: Resource, decision: 'approve' | 'reject'): Promise<void> {
  let note = ''
  if (decision === 'reject') {
    try {
      const result = await ElMessageBox.prompt('请填写驳回原因（会展示给生成者）', '驳回资源', {
        inputType: 'textarea',
        inputValidator: (value) => (value && value.trim() ? true : '必须填写原因'),
      })
      note = result.value
    } catch {
      return
    }
  }
  await mech.reviewResource(row.id, decision, note)
  ElMessage.success(decision === 'approve' ? '已通过' : '已驳回')
  await refresh()
  if (detail.value?.id === row.id) {
    detail.value = await mech.getResource(row.id)
  }
}

async function remove(row: Resource): Promise<void> {
  try {
    await ElMessageBox.confirm(`删除资源「${row.title}」？`, '确认删除', { type: 'warning' })
  } catch {
    return
  }
  await mech.deleteResource(row.id)
  ElMessage.success('已删除')
  if (detail.value?.id === row.id) detailDialog.value = false
  await refresh()
}

function openDetail(row: Resource): void {
  detail.value = row
  detailDialog.value = true
}

function typeIcon(type: string): string {
  return (
    { doc: 'Document', mindmap: 'Share', quiz: 'EditPen', reading: 'Reading', animation: 'VideoPlay' }[
      type
    ] ?? 'Document'
  )
}

function countNodes(nodes: MindmapNodeData[]): number {
  return nodes.reduce((total, node) => total + 1 + countNodes(node.children), 0)
}

/** 卡片上的一句话规模描述：让列表阶段就能看出内容类型与体量。 */
function summaryOf(row: Resource): string {
  const content = row.content ?? {}
  switch (row.resource_type) {
    case 'doc': {
      const doc = normalizeDoc(content)
      return `摘要 + ${doc.sections.length} 节正文`
    }
    case 'mindmap': {
      const map = normalizeMindmap(content)
      return `${countNodes(map.children)} 个节点`
    }
    case 'quiz': {
      const quiz = normalizeQuiz(content)
      const types = new Set(quiz.questions.map((question) => question.question_type))
      return `${quiz.questions.length} 题 · ${[...types].length} 种题型`
    }
    case 'reading': {
      const reading = normalizeReading(content)
      return `${reading.items.length} 条推荐`
    }
    case 'animation': {
      const animation = normalizeAnimation(content)
      const seconds = animation.scenes.reduce((total, scene) => total + scene.duration_seconds, 0)
      return `${animation.scenes.length} 个分镜 · ${seconds} 秒`
    }
    default:
      return ''
  }
}
</script>

<template>
  <div class="mm-page resources-page">
    <PageHeader
      eyebrow="学习资源"
      title="学习资源"
      :subtitle="`共 ${resourceTotal} 份；讲义、导图、测验、阅读与动画脚本均可查看真实引用。`"
    >
      <template #actions>
        <el-button @click="backToCourse">← 返回课程</el-button>
        <el-button v-if="canEdit" type="primary" @click="genOpen = !genOpen">
          {{ genOpen ? '收起生成' : '生成资源' }}
        </el-button>
      </template>
    </PageHeader>

    <section v-if="canEdit && genOpen" class="panel-section gen-card">
      <div class="gen-head">
        <h3>生成资源</h3>
        <span class="mm-muted hint">先选择知识点与资源类型；生成失败会明确说明，不会产生伪造内容。</span>
      </div>
      <div class="gen-row">
        <el-select
          v-model="generateForm.kp_id"
          filterable
          placeholder="选择知识点"
          style="width: 320px"
          class="kp-select"
        >
          <el-option
            v-for="point in points"
            :key="point.id"
            :label="kpLabel(point)"
            :value="point.id"
          />
        </el-select>
        <el-select v-model="generateForm.resource_type" style="width: 150px">
          <el-option v-for="type in TYPES" :key="type.value" :label="type.label" :value="type.value" />
        </el-select>
        <el-checkbox v-model="streamMode">显示生成过程</el-checkbox>
        <el-button type="primary" :loading="generating" @click="generate">
          {{ generating ? '生成中…' : '生成' }}
        </el-button>
        <span v-if="kpTitle" class="mm-muted current-kp">当前知识点：{{ kpTitle }}</span>
      </div>

      <el-alert
        v-if="refusedReason"
        type="warning"
        :closable="false"
        show-icon
        class="refused"
        title="暂时无法生成"
        :description="refusedReason"
      />

      <details v-if="canEdit && (trace.length || generating)" class="trace-wrap">
        <summary>查看生成过程</summary>
        <TracePanel :events="trace" :running="generating" />
      </details>

      <div v-if="lastResult" class="preview">
        <div class="preview-head">
          <div class="preview-title-wrap">
            <span class="preview-title">{{ lastResult.title }}</span>
            <el-tag size="small" effect="plain" :type="lastResult.status === 'approved' ? 'success' : 'info'">
              {{ STATUS_LABEL[lastResult.status] }}
            </el-tag>
          </div>
          <el-button text size="small" @click="openDetail(lastResult)">在弹窗中查看</el-button>
        </div>

        <el-alert
          v-if="lastResult.degraded"
          type="warning"
          :closable="false"
          show-icon
          class="degraded-note"
          title="本次内容为课程原文摘录"
          description="以下内容直接摘自课程资料，供备课参考。"
        />
        <el-alert
          v-if="lastResult.validation_error"
          type="error"
          :closable="false"
          show-icon
          title="内容检查未通过，请调整后重新生成"
          class="degraded-note"
        />

        <ResourceContent :resource="lastResult" :mindmap-height="560" class="preview-body" />
        <CitationList :citations="lastResult.citations" />
      </div>
    </section>

    <section class="panel-section list-card">
      <div class="list-bar">
        <span class="list-title">资源列表</span>
        <div class="filters">
          <el-input
            v-model="keyword"
            placeholder="搜索标题"
            clearable
            size="small"
            style="width: 160px"
          />
          <el-select
            v-model="filterType"
            clearable
            placeholder="全部类型"
            size="small"
            style="width: 130px"
            @change="refresh"
          >
            <el-option v-for="type in TYPES" :key="type.value" :label="type.label" :value="type.value" />
          </el-select>
          <el-select
            v-model="filterStatus"
            clearable
            placeholder="全部状态"
            size="small"
            style="width: 120px"
            @change="refresh"
          >
            <el-option label="待审核" value="draft" />
            <el-option label="已通过" value="approved" />
            <el-option label="已驳回" value="rejected" />
          </el-select>
        </div>
      </div>

      <div v-loading="loading" class="resource-grid">
        <div
          v-for="row in visibleResources"
          :key="row.id"
          class="resource-card"
          :class="`tone-${row.resource_type}`"
          @click="openDetail(row)"
        >
          <div class="card-top">
            <span class="type-icon">
              <el-icon><component :is="typeIcon(row.resource_type)" /></el-icon>
            </span>
            <div class="card-title">
              <div class="title-text">{{ row.title }}</div>
              <div class="mm-muted card-summary">{{ summaryOf(row) }}</div>
            </div>
            <el-tag
              size="small"
              :type="row.status === 'approved' ? 'success' : row.status === 'rejected' ? 'danger' : 'info'"
              effect="plain"
            >
              {{ STATUS_LABEL[row.status] }}
            </el-tag>
          </div>

          <div class="badge-row">
            <el-tag size="small" effect="plain">{{ TYPE_LABEL[row.resource_type] ?? row.resource_type }}</el-tag>
            <el-tag v-if="row.degraded" size="small" type="warning" effect="plain">原文摘录</el-tag>
            <el-tag v-if="row.validation_error" size="small" type="danger" effect="plain">检查未通过</el-tag>
            <span class="mm-muted citation-count">
              <el-icon><Link /></el-icon>
              {{ (row.citations || []).length }} 处参考
            </span>
          </div>

          <div class="card-actions" @click.stop>
            <el-button text size="small" @click="openDetail(row)">查看</el-button>
            <el-button
              v-if="canEdit && row.status !== 'approved'"
              text
              size="small"
              type="success"
              @click="review(row, 'approve')"
            >
              通过
            </el-button>
            <el-button
              v-if="canEdit && row.status !== 'rejected'"
              text
              size="small"
              type="warning"
              @click="review(row, 'reject')"
            >
              驳回
            </el-button>
            <el-button v-if="canEdit" text size="small" type="danger" @click="remove(row)">
              删除
            </el-button>
          </div>
        </div>
      </div>

      <EmptyState
        v-if="!loading && !visibleResources.length"
        :title="keyword || filterType || filterStatus ? '没有符合条件的资源' : '还没有学习资源'"
        :description="keyword || filterType || filterStatus ? '尝试更换筛选条件或清空搜索。' : canEdit ? '点击上方「生成资源」，选择知识点与资源类型开始。' : '老师还没有发布资源，请稍后再来。'"
        :tone="keyword || filterType || filterStatus ? 'filter' : 'empty'"
      >
        <el-button v-if="keyword || filterType || filterStatus" @click="keyword = ''; filterType = ''; filterStatus = ''; refresh()">清空筛选</el-button>
      </EmptyState>
    </section>

    <el-dialog v-model="detailDialog" width="min(1180px, 92vw)" top="5vh" class="resource-dialog">
      <template #header>
        <div class="dialog-head">
          <span class="dialog-title">{{ detail?.title }}</span>
          <el-tag v-if="detail" size="small" effect="plain">{{ TYPE_LABEL[detail.resource_type] }}</el-tag>
        </div>
      </template>
      <template v-if="detail">
        <div class="detail-meta">
          <el-tag size="small" effect="plain">{{ STATUS_LABEL[detail.status] }}</el-tag>
          <el-tag v-if="detail.degraded" size="small" type="warning" effect="plain">原文摘录</el-tag>
          <el-tag v-if="detail.validation_error" size="small" type="danger" effect="plain">检查未通过</el-tag>
          <span v-if="detail.review_note" class="mm-muted">审核意见：{{ detail.review_note }}</span>
        </div>

        <el-alert
          v-if="detail.degraded"
          type="warning"
          :closable="false"
          show-icon
          class="degraded-note"
          title="本次内容为课程原文摘录"
          description="以下内容直接摘自课程资料，供备课参考。"
        />
        <el-alert
          v-if="detail.validation_error"
          type="error"
          :closable="false"
          show-icon
          title="内容检查未通过，请调整后重新生成"
          class="degraded-note"
        />

        <div class="dialog-body">
          <ResourceContent :resource="detail" :mindmap-height="620" />
          <CitationList :citations="detail.citations" />
        </div>

        <div v-if="canEdit" class="dialog-actions">
          <el-button
            v-if="detail.status !== 'approved'"
            type="success"
            size="small"
            @click="review(detail, 'approve')"
          >
            审核通过
          </el-button>
          <el-button
            v-if="detail.status !== 'rejected'"
            type="warning"
            size="small"
            @click="review(detail, 'reject')"
          >
            驳回
          </el-button>
        </div>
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

.back-link {
  margin-left: 2px;
}

/* 生成区压成一行：标题与说明并排，省掉 el-card 默认 header 的整行高度 */
.gen-card {
  margin-bottom: 16px;
  padding: 14px 16px;
  border-radius: var(--mm-radius-panel);
  background: var(--mm-surface);
  border: 1px solid var(--mm-border);
}

.gen-head {
  display: flex;
  align-items: baseline;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 8px;
}

.gen-head h3 {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
}

/* 资源列表：标题与筛选并排，不留整行 header */
.list-card {
  border-radius: var(--mm-radius-panel);
  background: var(--mm-surface);
  border: 1px solid var(--mm-border);
  padding: 14px 16px;
}

.list-bar {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 12px;
}

.list-title {
  font-size: 14px;
  font-weight: 600;
  margin-right: auto;
}

.hint {
  font-size: 12px;
}

.gen-row {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}

.kp-select {
  max-width: 100%;
}

.current-kp {
  font-size: 12px;
}

.refused {
  margin-top: 12px;
}

.trace-wrap {
  margin-top: 12px;
  font-size: 12px;
  color: var(--mm-text-secondary);
}

.trace-wrap summary {
  cursor: pointer;
  width: fit-content;
}

.preview {
  margin-top: 14px;
  border: 1px solid var(--mm-border);
  border-radius: 8px;
  padding: 14px;
  background: var(--mm-surface);
}

.preview-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 10px;
  flex-wrap: wrap;
}

.preview-title-wrap {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.preview-title {
  font-weight: 600;
  font-size: 15px;
}

.degraded-note {
  margin-bottom: 10px;
}

.preview-body {
  /* 留够高度，导图（460px）在预览里也能完整显示；再长则内部滚动。 */
  max-height: 780px;
  overflow: auto;
  padding-right: 4px;
}

.filters {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

.resource-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(320px, 1fr));
  gap: 12px;
  min-height: 60px;
}

.resource-card {
  border: 1px solid var(--mm-border);
  border-left-width: 4px;
  border-radius: 8px;
  padding: 10px 12px;
  background: var(--mm-surface);
  cursor: pointer;
  transition: 0.15s;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.resource-card:hover {
  border-color: var(--mm-primary);
  box-shadow: 0 6px 18px var(--mm-focus-ring-soft);
}



.card-top {
  display: flex;
  align-items: flex-start;
  gap: 8px;
}

.type-icon {
  flex: 0 0 30px;
  width: 30px;
  height: 30px;
  border-radius: 8px;
  background: var(--mm-primary-soft);
  color: var(--mm-primary);
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 17px;
}

.card-title {
  flex: 1;
  min-width: 0;
}

.title-text {
  font-weight: 600;
  font-size: 14px;
  line-height: 1.45;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.card-summary {
  font-size: 12px;
  margin-top: 3px;
}

.badge-row {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.citation-count {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  font-size: 12px;
  margin-left: auto;
}

.card-actions {
  display: flex;
  align-items: center;
  gap: 2px;
  border-top: 1px dashed var(--mm-border);
  padding-top: 6px;
}

.dialog-head {
  display: flex;
  align-items: center;
  gap: 8px;
}

.dialog-title {
  font-weight: 600;
  font-size: 16px;
}

.detail-meta {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
  flex-wrap: wrap;
  font-size: 12px;
}

.dialog-body {
  /* 弹窗给内容更多高度：导图 620px + 元信息仍能一屏看全 */
  max-height: 74vh;
  overflow: auto;
  padding-right: 6px;
}

.dialog-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 12px;
  padding-top: 10px;
  border-top: 1px solid var(--mm-border);
}
</style>
