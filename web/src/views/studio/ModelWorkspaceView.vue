<script setup lang="ts">
/**
 * 模型工作区：左侧停靠区（模型目录 / 零件），中央深色三维画布，右侧教学信息。
 * 列表仅取摘要；打开具体模型后才加载 Manifest、教学关联和相关实验。
 */
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import * as mech from '@/api/mechmind'
import * as experimentsApi from '@/api/experiments'
import * as teachingApi from '@/api/teachingResources'
import { useAuthStore } from '@/stores/auth'
import Asset3DViewer from '@/components/Asset3DViewer.vue'
import EngineeringLayout from '@/layouts/EngineeringLayout.vue'
import EmptyState from '@/components/ui/EmptyState.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import StatusBadge from '@/components/ui/StatusBadge.vue'
import { mediaUrl } from '@/utils/media'
import {
  TEACHING_ROLE_LABEL,
  TEACHING_ROLE_TONE,
  capabilityTags,
  manifestCapabilities,
  manifestNodes,
} from '@/utils/teachingResources'
import {
  contextBackLabel,
  contextBackRoute,
  contextQuery,
  readContext,
} from '@/utils/navigationContext'
import type {
  Asset3D,
  Asset3DSummary,
  AssetCategory,
  AssetTeachingLink,
  TeachingViewConfig,
} from '@/api/types'
import type { ExperimentPayload } from '@/api/experiments'

interface PartRow {
  name: string
  label: string
  isGroup?: boolean
  children?: PartRow[]
}

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()

const summaries = ref<Asset3DSummary[]>([])
const categories = ref<AssetCategory[]>([])
const listLoading = ref(false)
const listError = ref('')

const active = ref<Asset3D | null>(null)
const links = ref<AssetTeachingLink[]>([])
const relatedExperiments = ref<ExperimentPayload[]>([])
const detailLoading = ref(false)
const detailError = ref('')
let detailSeq = 0

const viewerRef = ref<InstanceType<typeof Asset3DViewer> | null>(null)
const partRows = ref<PartRow[]>([])
const selectedNode = ref<string | null>(null)
const leftTab = ref<'catalog' | 'parts'>('catalog')

const ctx = computed(() => readContext(route.query))
const search = ref(ctx.value.q ?? '')
const selectedCategoryId = ref<number | null>(ctx.value.category ?? null)

const assetId = computed<number | null>(() => {
  const value = Number(route.params.assetId)
  return Number.isInteger(value) && value > 0 ? value : null
})

const chapterContext = computed<{ courseUuid: string; kpId: number } | null>(() => {
  const c = ctx.value
  return c.courseUuid && c.kpId ? { courseUuid: c.courseUuid, kpId: c.kpId } : null
})

const backLabel = computed(() => {
  const c = ctx.value
  if (c.from) return contextBackLabel(c)
  return '模型列表'
})

interface CategoryNode {
  id: number
  name: string
  count: number
  children: CategoryNode[]
}

const categoryTree = computed<CategoryNode[]>(() => {
  const byParent = new Map<number | null, AssetCategory[]>()
  for (const row of categories.value) {
    byParent.set(row.parent_id, [...(byParent.get(row.parent_id) ?? []), row])
  }
  const directCount = new Map<number | null, number>()
  for (const asset of summaries.value) {
    const key = asset.category_id ?? null
    directCount.set(key, (directCount.get(key) ?? 0) + 1)
  }
  const build = (parent: number | null): CategoryNode[] =>
    (byParent.get(parent) ?? [])
      .slice()
      .sort((a, b) => a.sort - b.sort || a.id - b.id)
      .map((row) => {
        const children = build(row.id)
        const count =
          (directCount.get(row.id) ?? 0) + children.reduce((sum, child) => sum + child.count, 0)
        return { id: row.id, name: row.name, count, children }
      })
  return build(null)
})

function categoryIdsUnder(categoryId: number): Set<number> {
  const ids = new Set<number>([categoryId])
  const walk = (parent: number): void => {
    for (const row of categories.value) {
      if (row.parent_id === parent && !ids.has(row.id)) {
        ids.add(row.id)
        walk(row.id)
      }
    }
  }
  walk(categoryId)
  return ids
}

const filteredModels = computed<Asset3DSummary[]>(() => {
  const keyword = search.value.trim().toLowerCase()
  const categoryIds =
    selectedCategoryId.value != null ? categoryIdsUnder(selectedCategoryId.value) : null
  return summaries.value.filter((asset) => {
    if (categoryIds && (asset.category_id == null || !categoryIds.has(asset.category_id))) {
      return false
    }
    if (!keyword) return true
    return (
      asset.name.toLowerCase().includes(keyword) ||
      (asset.description ?? '').toLowerCase().includes(keyword)
    )
  })
})

const selectedCategoryName = computed(() => {
  if (selectedCategoryId.value == null) return '全部模型'
  return categories.value.find((row) => row.id === selectedCategoryId.value)?.name ?? '模型分类'
})

const capabilities = computed(() =>
  active.value ? manifestCapabilities(active.value.manifest) : null,
)
const capabilityTagList = computed(() => (capabilities.value ? capabilityTags(capabilities.value) : []))
const hasKinematics = computed(() => Boolean((active.value?.manifest as Record<string, any>)?.kinematics))
const hasMotions = computed(() => {
  const motions = (active.value?.manifest as Record<string, any>)?.motions
  return Array.isArray(motions) && motions.length > 0
})

const nodeLabels = computed(() => {
  const map = new Map<string, string>()
  for (const node of manifestNodes(active.value?.manifest ?? null)) map.set(node.name, node.label)
  return map
})

const activeTeachingLink = computed<AssetTeachingLink | null>(() => {
  const kpId = chapterContext.value?.kpId
  if (kpId != null) {
    const matched = links.value.find((row) => row.knowledge_point_id === kpId)
    if (matched) return matched
  }
  return (
    links.value.find(
      (row) =>
        (row.focus_nodes?.length ?? 0) > 0 ||
        Boolean(row.learning_note) ||
        Object.keys(row.node_notes ?? {}).length > 0,
    ) ?? null
  )
})

const teachingConfig = computed<TeachingViewConfig | null>(() => {
  const link = activeTeachingLink.value
  if (!link) return null
  const focusNodes = link.focus_nodes ?? []
  const nodeNotes = link.node_notes ?? {}
  const learningNote = link.learning_note ?? ''
  if (!focusNodes.length && !Object.keys(nodeNotes).length && !learningNote) return null
  return { focusNodes, nodeNotes, learningNote, defaultView: 'iso' }
})

const focusRows = computed(() => {
  const link = activeTeachingLink.value
  if (!link) return []
  const notes = link.node_notes ?? {}
  return (link.focus_nodes ?? []).map((name) => ({
    name,
    label: nodeLabels.value.get(name) ?? name,
    note: notes[name] ?? '',
  }))
})

const activeNodeLabel = computed(() => {
  if (!selectedNode.value) return ''
  return nodeLabels.value.get(selectedNode.value) ?? selectedNode.value
})

const activeNodeNote = computed(() => {
  if (!selectedNode.value) return ''
  return activeTeachingLink.value?.node_notes?.[selectedNode.value] ?? ''
})

function categoryName(categoryId: number | null): string {
  if (categoryId == null) return '未分类'
  return categories.value.find((row) => row.id === categoryId)?.name ?? '未分类'
}

function browseQuery(extra: Record<string, string> = {}): Record<string, string> {
  const c = ctx.value
  return {
    ...contextQuery({
      from: c.from,
      courseUuid: c.courseUuid,
      kpId: c.kpId,
      q: search.value.trim() || undefined,
      category: selectedCategoryId.value ?? undefined,
    }),
    ...extra,
  }
}

function selectCategory(node: CategoryNode): void {
  selectedCategoryId.value = selectedCategoryId.value === node.id ? null : node.id
}

function selectAsset(id: number): void {
  if (assetId.value === id) return
  void router.push({ name: 'studio-model', params: { assetId: String(id) }, query: browseQuery() })
}

function goBack(): void {
  const c = ctx.value
  if (c.from) {
    void router.push(contextBackRoute(c))
    return
  }
  if (assetId.value) {
    void router.push({ name: 'studio-models', query: browseQuery() })
  }
}

async function loadList(): Promise<void> {
  listLoading.value = true
  listError.value = ''
  try {
    const [assetRows, categoryRows] = await Promise.all([
      mech.listAssetSummaries(auth.isTeacher),
      mech.listAssetCategories(),
    ])
    summaries.value = assetRows
    categories.value = categoryRows
  } catch (error) {
    listError.value = (error as Error).message || '模型目录暂时无法加载。'
    summaries.value = []
    categories.value = []
  } finally {
    listLoading.value = false
  }
}

async function loadDetail(id: number): Promise<void> {
  const seq = ++detailSeq
  detailLoading.value = true
  detailError.value = ''
  active.value = null
  links.value = []
  relatedExperiments.value = []
  partRows.value = []
  selectedNode.value = null
  try {
    const [asset, linkResp, catalog] = await Promise.all([
      mech.getAsset(id),
      teachingApi.getAssetTeachingLinks(id).catch(() => null),
      experimentsApi.listCatalog({ asset_id: id }).catch(() => ({ experiments: [] })),
    ])
    if (seq !== detailSeq) return
    active.value = asset
    links.value = linkResp?.links ?? []
    relatedExperiments.value = catalog.experiments ?? []
  } catch (error: any) {
    if (seq !== detailSeq) return
    detailError.value =
      error?.response?.status === 404
        ? '模型不存在，或当前账号无权查看。'
        : (error as Error).message || '模型暂时无法打开。'
  } finally {
    if (seq === detailSeq) detailLoading.value = false
  }
}

function retryDetail(): void {
  if (assetId.value) void loadDetail(assetId.value)
}

function onPartsChange(rows: PartRow[]): void {
  partRows.value = rows
}

function onSelectionChange(name: string | null): void {
  selectedNode.value = name
}

function selectPartNode(row: PartRow): void {
  if (row.isGroup) return
  viewerRef.value?.selectNode?.(row.name)
  selectedNode.value = row.name
}

function highlightPart(name: string): void {
  viewerRef.value?.selectNode?.(name)
  selectedNode.value = name
}

function clearHighlight(): void {
  viewerRef.value?.clearTeachingHighlight?.()
  selectedNode.value = null
}

function restoreFocus(): void {
  viewerRef.value?.restoreTeachingFocus?.()
}

function openKnowledgePoint(link: AssetTeachingLink): void {
  void router.push({
    name: 'learn-chapter',
    params: {
      courseUuid: link.course_uuid,
      kpId: String(link.knowledge_point_id),
    },
  })
}

function experimentCourses(exp: ExperimentPayload): string {
  const names = Array.from(
    new Set((exp.knowledge_points ?? []).map((kp) => kp.course_name).filter(Boolean)),
  )
  return names.join(' / ') || '综合实验'
}

const TYPE_LABEL: Record<string, string> = {
  kinematics: '机构运动实验',
  transmission: '传动关系实验',
  assembly: '结构与装配实验',
  engineering_parameter: '工程参数实验',
}

function enterExperiment(exp: ExperimentPayload): void {
  const current = active.value
  if (!current) return
  const c = ctx.value
  const query = contextQuery({
    from: 'model',
    assetId: current.id,
    courseUuid: c.courseUuid,
    kpId: c.kpId,
    q: search.value.trim() || undefined,
    category: selectedCategoryId.value ?? undefined,
  })
  if (exp.my_latest_attempt?.status === 'in_progress') {
    query.attemptId = String(exp.my_latest_attempt.id)
  }
  void router.push({
    name: 'studio-experiment-run',
    params: { experimentId: String(exp.id) },
    query,
  })
}

function editActive(): void {
  if (!active.value) return
  void router.push({ name: 'teach-model-edit', params: { assetId: String(active.value.id) } })
}

watch(
  [search, selectedCategoryId],
  () => {
    const name = route.name === 'studio-models' || route.name === 'studio-model' ? route.name : null
    if (!name) return
    void router.replace({
      name,
      params: assetId.value ? { assetId: String(assetId.value) } : {},
      query: browseQuery(),
    })
  },
)

watch(
  assetId,
  (id) => {
    if (id) void loadDetail(id)
    else {
      detailSeq += 1
      active.value = null
      links.value = []
      relatedExperiments.value = []
      detailError.value = ''
      detailLoading.value = false
      partRows.value = []
      selectedNode.value = null
    }
  },
  { immediate: true },
)

watch(
  () => ctx.value.kpId,
  () => {
    selectedNode.value = null
  },
)

onMounted(loadList)
</script>

<template>
  <EngineeringLayout
    :left-width="256"
    :right-width="288"
    :min-center="640"
    storage-key="model-workspace"
    left-title="模型目录"
    right-title="模型信息"
  >
    <template #header>
      <div class="ws-header-left">
        <el-button v-if="ctx.from || assetId" text size="small" @click="goBack">
          <el-icon><ArrowLeft /></el-icon> {{ backLabel }}
        </el-button>
        <span class="ws-title">{{ active?.name ?? '模型探索' }}</span>
      </div>
      <div class="ws-header-right">
        <span class="mm-muted ws-sub">{{ summaries.length ? `${summaries.length} 个模型` : '' }}</span>
        <el-button
          v-if="active && auth.isTeacher && active.can_edit"
          size="small"
          @click="editActive"
        >
          编辑模型
        </el-button>
      </div>
    </template>

    <template #left>
      <div class="left-dock">
        <div class="dock-tabs" role="tablist" aria-label="左侧面板">
          <button
            type="button"
            role="tab"
            class="dock-tab"
            :class="{ active: leftTab === 'catalog' }"
            :aria-selected="leftTab === 'catalog'"
            @click="leftTab = 'catalog'"
          >
            模型目录
          </button>
          <button
            type="button"
            role="tab"
            class="dock-tab"
            :class="{ active: leftTab === 'parts' }"
            :aria-selected="leftTab === 'parts'"
            @click="leftTab = 'parts'"
          >
            零件
            <span v-if="partRows.length" class="tab-count">{{ partRows.length }}</span>
          </button>
        </div>

        <div v-if="leftTab === 'catalog'" class="dock-scroll">
          <el-input v-model="search" size="small" placeholder="搜索模型名称或说明" clearable>
            <template #prefix><el-icon><Search /></el-icon></template>
          </el-input>

          <div class="category-head">
            <span class="section-label">模型分类</span>
            <button
              type="button"
              class="category-all"
              :class="{ active: selectedCategoryId == null }"
              @click="selectedCategoryId = null"
            >
              全部
            </button>
          </div>
          <el-tree
            v-if="categoryTree.length"
            :data="categoryTree"
            node-key="id"
            :props="{ label: 'name', children: 'children' }"
            default-expand-all
            :expand-on-click-node="false"
            highlight-current
            :current-node-key="selectedCategoryId ?? undefined"
            @node-click="selectCategory"
          >
            <template #default="{ data }">
              <span class="cat-row" :class="{ active: selectedCategoryId === data.id }">
                <span class="cat-label">{{ data.name }}</span>
                <span class="mm-muted cat-count">{{ data.count }}</span>
              </span>
            </template>
          </el-tree>

          <div class="list-head">
            <span class="section-label">{{ selectedCategoryName }}</span>
            <span class="mm-muted">{{ filteredModels.length }} 个</span>
          </div>
          <div v-if="listLoading" class="list-state" v-loading="true">正在加载模型目录…</div>
          <ErrorState v-else-if="listError" title="模型目录暂时无法加载" :message="listError" @retry="loadList" />
          <EmptyState
            v-else-if="!filteredModels.length"
            title="没有符合条件的模型"
            description="尝试更换搜索词或清除分类筛选。"
            tone="filter"
          >
            <el-button size="small" @click="search = ''; selectedCategoryId = null">清空筛选</el-button>
          </EmptyState>
          <div v-else class="model-list">
            <button
              v-for="model in filteredModels"
              :key="model.id"
              type="button"
              class="model-item"
              :class="{ active: assetId === model.id }"
              @click="selectAsset(model.id)"
            >
              <span class="model-name">{{ model.name }}</span>
              <span class="model-meta">
                <span class="mm-muted">{{ categoryName(model.category_id) }}</span>
                <span v-if="model.status !== 'published'" class="status-note">
                  {{ model.status === 'draft' ? '草稿' : '已归档' }}
                </span>
              </span>
            </button>
          </div>
        </div>

        <div v-else class="dock-scroll">
          <div class="parts-head">
            <span class="section-label">当前模型零件</span>
            <span class="mm-muted">{{ active?.name ?? '未选择模型' }}</span>
          </div>
          <template v-if="!active">
            <EmptyState title="尚未选择模型" description="先在模型目录中选择一个模型。" tone="select" />
          </template>
          <template v-else-if="!partRows.length">
            <div class="mm-muted list-state">{{ detailLoading ? '正在读取模型零件…' : '暂未识别到零件列表。' }}</div>
          </template>
          <el-tree
            v-else
            :data="partRows"
            node-key="name"
            :props="{ label: 'label', children: 'children' }"
            :expand-on-click-node="false"
            default-expand-all
            highlight-current
            :current-node-key="selectedNode ?? undefined"
            @node-click="selectPartNode"
          >
            <template #default="{ data }">
              <span class="tree-row" :class="{ active: data.name === selectedNode }">
                <span class="tree-label">{{ data.label }}</span>
                <span v-if="!data.isGroup && focusRows.some((row) => row.name === data.name)" class="focus-mark">重点</span>
              </span>
            </template>
          </el-tree>
        </div>
      </div>
    </template>

    <template #right>
      <div class="right-dock">
        <div class="dock-scroll right-scroll">
          <template v-if="active">
            <section class="info-block">
              <div class="model-title">{{ active.name }}</div>
              <p v-if="active.description" class="model-desc">{{ active.description }}</p>
              <div v-if="capabilityTagList.length" class="tag-row">
                <span v-for="tag in capabilityTagList" :key="tag" class="cap-tag">{{ tag }}</span>
              </div>
            </section>

            <section class="info-block">
              <h3>运动与装配</h3>
              <p v-if="nodeLabels.size" class="info-note">模型包含 {{ nodeLabels.size }} 个零件节点，可在左侧「零件」页签逐项查看与选中。</p>
              <p v-if="hasKinematics" class="info-note">已配置约束图运动学：可在画布工具栏播放、暂停、复位或单步。</p>
              <p v-else-if="hasMotions" class="info-note">已配置声明式运动：可在画布工具栏播放、暂停或复位。</p>
              <p v-else class="info-note muted">该模型暂未配置运动演示。</p>
              <p v-if="capabilities?.assembly" class="info-note">支持装配演示，可在画布工具栏按步骤查看。</p>
            </section>

            <section v-if="teachingConfig" class="info-block">
              <div class="block-head">
                <h3>教学观察</h3>
                <el-button v-if="selectedNode" text size="small" @click="clearHighlight">清除高亮</el-button>
              </div>
              <p v-if="teachingConfig.learningNote" class="learning-note">{{ teachingConfig.learningNote }}</p>
              <div v-if="focusRows.length" class="focus-list">
                <button
                  v-for="row in focusRows"
                  :key="row.name"
                  type="button"
                  class="focus-item"
                  :class="{ active: selectedNode === row.name }"
                  @click="highlightPart(row.name)"
                >
                  <span class="focus-label">{{ row.label }}</span>
                  <span v-if="row.note" class="focus-note">{{ row.note }}</span>
                </button>
              </div>
              <div v-if="selectedNode" class="active-part">
                <div class="part-name">当前零件：{{ activeNodeLabel }}</div>
                <div class="part-note">{{ activeNodeNote || '该零件暂无单独教学说明。' }}</div>
              </div>
              <div v-if="focusRows.length" class="block-actions">
                <el-button size="small" text type="primary" @click="restoreFocus">恢复重点高亮</el-button>
              </div>
            </section>

            <section v-if="selectedNode && !teachingConfig" class="info-block">
              <h3>当前零件</h3>
              <div class="part-name">{{ activeNodeLabel }}</div>
              <div class="part-note">点击其他零件可查看高亮效果。</div>
            </section>

            <section v-if="links.length" class="info-block">
              <h3>相关章节</h3>
              <div class="kp-list">
                <button
                  v-for="link in links"
                  :key="link.id"
                  type="button"
                  class="kp-item"
                  :class="{ active: chapterContext?.kpId === link.knowledge_point_id }"
                  @click="openKnowledgePoint(link)"
                >
                  <span class="kp-top">
                    <span class="kp-title">{{ link.knowledge_point_title }}</span>
                    <StatusBadge
                      :label="TEACHING_ROLE_LABEL[link.display_role] ?? link.display_role"
                      :tone="TEACHING_ROLE_TONE[link.display_role] ?? 'info'"
                      size="small"
                    />
                  </span>
                  <span class="kp-course">{{ link.course_name }}</span>
                  <span v-if="link.learning_note" class="kp-note">{{ link.learning_note }}</span>
                </button>
              </div>
            </section>

            <section v-if="relatedExperiments.length" class="info-block">
              <h3>相关虚拟实验</h3>
              <div class="exp-list">
                <article v-for="exp in relatedExperiments" :key="exp.id" class="exp-item">
                  <div class="exp-top">
                    <span class="exp-title">{{ exp.title }}</span>
                    <span class="exp-type">{{ TYPE_LABEL[exp.experiment_type] ?? exp.experiment_type }}</span>
                  </div>
                  <div class="exp-meta">{{ experimentCourses(exp) }} · {{ exp.difficulty_label }}</div>
                  <p class="exp-desc">{{ exp.goal || exp.description }}</p>
                  <div class="exp-foot">
                    <span class="mm-muted">可调参数 {{ exp.parameter_count }} 个</span>
                    <el-button type="primary" size="small" @click="enterExperiment(exp)">
                      {{ exp.my_latest_attempt?.status === 'in_progress' ? '继续实验' : '进入实验' }}
                    </el-button>
                  </div>
                </article>
              </div>
            </section>
          </template>
          <EmptyState
            v-else
            title="尚未选择模型"
            description="从左侧模型目录选择一个模型后，这里会显示教学说明、相关章节与虚拟实验。"
            tone="select"
          />
        </div>
      </div>
    </template>

    <div class="canvas-area">
      <div v-if="detailLoading && !active" class="canvas-state">
        <el-icon class="is-loading"><Loading /></el-icon>
        <span>正在打开模型…</span>
      </div>
      <div v-else-if="detailError && !active" class="canvas-state">
        <ErrorState title="模型无法打开" :message="detailError" @retry="retryDetail" />
      </div>
      <Asset3DViewer
        v-else-if="active"
        :key="active.id"
        ref="viewerRef"
        :glb-path="mediaUrl(active.glb_path)"
        :manifest="active.manifest"
        :hotspots="active.hotspots"
        :teaching="teachingConfig"
        hide-panels
        @parts-change="onPartsChange"
        @selection-change="onSelectionChange"
      />
      <div v-else class="canvas-state">
        <EmptyState
          title="从左侧模型目录选择一个模型"
          description="列表只显示模型摘要；选择后才加载三维模型、结构观察与相关实验。"
          tone="select"
        />
      </div>
    </div>
  </EngineeringLayout>
</template>

<style scoped>
.ws-header-left,
.ws-header-right {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.ws-title {
  font-size: 14px;
  font-weight: 600;
  color: var(--mm-text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ws-sub {
  font-size: 12px;
  white-space: nowrap;
}

.left-dock,
.right-dock {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
}

.dock-tabs {
  flex: none;
  display: flex;
  border-bottom: 1px solid var(--mm-border);
}

.dock-tab {
  flex: 1;
  border: none;
  background: transparent;
  padding: 9px 8px;
  font-size: 13px;
  font-weight: 500;
  color: var(--mm-text-secondary);
  cursor: pointer;
  border-bottom: 2px solid transparent;
}

.dock-tab:hover {
  color: var(--mm-text);
  background: var(--mm-hover-bg);
}

.dock-tab.active {
  color: var(--mm-primary);
  font-weight: 600;
  border-bottom-color: var(--mm-primary);
}

.tab-count {
  margin-left: 3px;
  font-size: 11px;
  color: var(--mm-text-muted);
}

.dock-scroll {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 10px 12px 16px;
}

.right-scroll {
  padding: 4px 14px 20px;
}

.category-head,
.list-head,
.parts-head,
.block-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}

.category-head {
  margin: 12px 0 4px;
}

.list-head,
.parts-head {
  margin: 14px 0 6px;
  padding-top: 10px;
  border-top: 1px dashed var(--mm-border);
}

.section-label {
  font-size: 12px;
  font-weight: 600;
  color: var(--mm-text-secondary);
}

.category-all {
  border: none;
  background: transparent;
  font-size: 12px;
  color: var(--mm-text-muted);
  cursor: pointer;
  padding: 2px 6px;
  border-radius: 4px;
}

.category-all.active,
.category-all:hover {
  color: var(--mm-primary);
  background: var(--mm-primary-soft);
}

.cat-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  width: 100%;
  font-size: 12.5px;
}

.cat-row.active .cat-label {
  color: var(--mm-primary);
  font-weight: 600;
}

.cat-count {
  font-size: 11px;
}

.list-state {
  min-height: 100px;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 12.5px;
  color: var(--mm-text-muted);
}

.model-list {
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.model-item {
  display: flex;
  flex-direction: column;
  gap: 3px;
  width: 100%;
  text-align: left;
  padding: 8px 9px;
  border: 1px solid var(--mm-border);
  border-radius: 6px;
  background: var(--mm-surface);
  cursor: pointer;
  transition:
    border-color var(--mm-duration-fast) var(--mm-ease-standard),
    background-color var(--mm-duration-fast) var(--mm-ease-standard);
}

.model-item:hover {
  border-color: var(--mm-selected-border);
  background: var(--mm-hover-bg);
}

.model-item.active {
  border-color: var(--mm-primary);
  background: var(--mm-primary-soft);
}

.model-name {
  font-size: 13px;
  font-weight: 600;
  color: var(--mm-text);
}

.model-meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  font-size: 11px;
}

.status-note {
  color: var(--mm-warning);
}

.tree-row {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  min-width: 0;
}

.tree-row.active .tree-label {
  color: var(--mm-primary);
  font-weight: 600;
}

.tree-label {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.focus-mark {
  flex: none;
  font-size: 10px;
  color: var(--mm-primary);
  border: 1px solid var(--mm-selected-border);
  border-radius: 3px;
  padding: 0 3px;
  line-height: 1.5;
}

.info-block {
  padding: 12px 0;
  border-bottom: 1px solid var(--el-border-color-lighter);
}

.info-block:last-child {
  border-bottom: none;
}

.info-block h3 {
  margin: 0 0 8px;
  font-size: 13.5px;
  font-weight: 600;
}

.model-title {
  font-size: 15px;
  font-weight: 600;
  color: var(--mm-text);
  margin-bottom: 4px;
}

.model-desc {
  margin: 0 0 8px;
  font-size: 12.5px;
  line-height: 1.65;
  color: var(--mm-text-secondary);
  white-space: pre-wrap;
}

.tag-row {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}

.cap-tag {
  font-size: 11.5px;
  color: var(--mm-text-secondary);
  background: var(--mm-surface-subtle);
  border: 1px solid var(--mm-border);
  border-radius: 4px;
  padding: 1px 6px;
}

.info-note {
  margin: 0 0 4px;
  font-size: 12.5px;
  line-height: 1.65;
  color: var(--mm-text-secondary);
}

.info-note.muted {
  color: var(--mm-text-muted);
}

.learning-note {
  margin: 0 0 8px;
  padding: 8px 9px;
  border-radius: 6px;
  background: var(--mm-primary-soft);
  border: 1px solid var(--mm-selected-border);
  color: var(--mm-primary-active);
  font-size: 12.5px;
  line-height: 1.65;
  white-space: pre-wrap;
}

.focus-list {
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.focus-item {
  display: flex;
  flex-direction: column;
  gap: 2px;
  width: 100%;
  text-align: left;
  padding: 6px 8px;
  border: 1px solid var(--mm-border);
  border-radius: 6px;
  background: var(--mm-surface);
  cursor: pointer;
}

.focus-item:hover,
.focus-item.active {
  border-color: var(--mm-primary);
  background: var(--mm-primary-soft);
}

.focus-label {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--mm-text);
}

.focus-note {
  font-size: 12px;
  line-height: 1.55;
  color: var(--mm-text-secondary);
}

.active-part {
  margin-top: 8px;
  padding: 8px 9px;
  border-radius: 6px;
  background: var(--mm-surface-subtle);
}

.part-name {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--mm-text);
}

.part-note {
  margin-top: 2px;
  font-size: 12px;
  line-height: 1.6;
  color: var(--mm-text-secondary);
  white-space: pre-wrap;
}

.block-actions {
  margin-top: 6px;
}

.kp-list,
.exp-list {
  display: flex;
  flex-direction: column;
  gap: 7px;
}

.kp-item {
  display: flex;
  flex-direction: column;
  gap: 3px;
  text-align: left;
  border: 1px solid var(--mm-border);
  border-radius: 6px;
  padding: 7px 8px;
  background: var(--mm-surface);
  cursor: pointer;
}

.kp-item:hover,
.kp-item.active {
  border-color: var(--mm-selected-border);
  background: var(--mm-hover-bg);
}

.kp-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}

.kp-title {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--mm-text);
  text-align: left;
}

.kp-course {
  font-size: 11.5px;
  color: var(--mm-text-muted);
}

.kp-note {
  font-size: 11.5px;
  line-height: 1.5;
  color: var(--mm-text-secondary);
}

.exp-item {
  border: 1px solid var(--mm-border);
  border-radius: 6px;
  padding: 8px 9px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.exp-top {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 6px;
}

.exp-title {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--mm-text);
}

.exp-type {
  font-size: 10.5px;
  color: var(--mm-primary);
  background: var(--mm-primary-soft);
  border-radius: 3px;
  padding: 1px 4px;
  white-space: nowrap;
}

.exp-meta {
  font-size: 11px;
  color: var(--mm-text-muted);
}

.exp-desc {
  margin: 0;
  font-size: 11.5px;
  line-height: 1.55;
  color: var(--mm-text-secondary);
  display: -webkit-box;
  -webkit-line-clamp: 3;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.exp-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  font-size: 11px;
  margin-top: 2px;
}

.canvas-area {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  background: var(--mm-canvas-bg);
}

.canvas-state {
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 8px;
  color: var(--mm-canvas-muted);
  padding: 24px;
  background: var(--mm-canvas-bg);
}

.canvas-state :deep(.empty-state) {
  color: var(--mm-canvas-text);
}

.canvas-state :deep(.empty-title) {
  color: var(--mm-canvas-text);
}

.canvas-state :deep(.empty-desc) {
  color: var(--mm-canvas-muted);
}

.canvas-state :deep(.empty-mark) {
  background: var(--mm-canvas-panel);
  color: var(--mm-canvas-muted);
}
</style>
