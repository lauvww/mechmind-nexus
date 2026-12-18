<script setup lang="ts">
/**
 * 模型探索：左侧模型分类与列表，中间通用三维查看器，右侧模型信息、教学观察、
 * 相关知识点与相关虚拟实验。模型列表只取摘要，打开具体模型时才加载完整 Manifest、
 * 教学关联与该模型关联的实验。
 */
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import * as mech from '@/api/mechmind'
import * as experimentsApi from '@/api/experiments'
import * as teachingApi from '@/api/teachingResources'
import { useAuthStore } from '@/stores/auth'
import Asset3DViewer from '@/components/Asset3DViewer.vue'
import { mediaUrl } from '@/utils/media'
import {
  TEACHING_ROLE_LABEL,
  TEACHING_ROLE_TONE,
  capabilityTags,
  manifestCapabilities,
  manifestNodes,
} from '@/utils/teachingResources'
import type {
  Asset3D,
  Asset3DSummary,
  AssetCategory,
  AssetTeachingLink,
  TeachingViewConfig,
} from '@/api/types'
import type { ExperimentPayload } from '@/api/experiments'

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

function queryString(key: string): string {
  const raw = route.query[key]
  const value = Array.isArray(raw) ? raw[0] : raw
  return value == null ? '' : String(value)
}

const search = ref(queryString('q'))
const selectedCategoryId = ref<number | null>(
  (() => {
    const value = Number(queryString('category'))
    return Number.isInteger(value) && value > 0 ? value : null
  })(),
)
const leftOpen = ref(true)
const rightOpen = ref(true)

const assetId = computed<number | null>(() => {
  const value = Number(route.params.assetId)
  return Number.isInteger(value) && value > 0 ? value : null
})

const chapterContext = computed<{ courseUuid: string; kpId: number } | null>(() => {
  const courseUuid = String(route.query.courseUuid ?? '').trim()
  const kpId = Number(route.query.kpId ?? '')
  if (!courseUuid || !Number.isInteger(kpId) || kpId <= 0) return null
  return { courseUuid, kpId }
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
  for (const node of manifestNodes(active.value?.manifest ?? null)) {
    map.set(node.name, node.label)
  }
  return map
})

/** 从知识点进入时优先匹配该知识点的教学关联；否则取第一条带重点节点/说明的关联。 */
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
  return {
    focusNodes,
    nodeNotes,
    learningNote,
    defaultView: 'iso',
  }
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

function categoryName(categoryId: number | null): string {
  if (categoryId == null) return '未分类'
  return categories.value.find((row) => row.id === categoryId)?.name ?? '未分类'
}

function selectCategory(node: CategoryNode): void {
  selectedCategoryId.value = selectedCategoryId.value === node.id ? null : node.id
}

/** 保留章节返回上下文与当前模型浏览上下文（搜索词、分类）。 */
function contextQuery(extra: Record<string, string> = {}): Record<string, string> {
  const query: Record<string, string> = {}
  for (const key of ['from', 'courseUuid', 'kpId']) {
    const value = queryString(key)
    if (value) query[key] = value
  }
  if (search.value.trim()) query.q = search.value.trim()
  if (selectedCategoryId.value != null) query.category = String(selectedCategoryId.value)
  return { ...query, ...extra }
}

function selectAsset(id: number): void {
  if (assetId.value === id) return
  void router.push({ name: 'tc-model-detail', params: { assetId: String(id) }, query: contextQuery() })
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
    if (!assetId.value && assetRows.length) {
      await router.replace({
        name: 'tc-model-detail',
        params: { assetId: String(assetRows[0].id) },
        query: route.query,
      })
    }
  } catch (error) {
    listError.value = (error as Error).message || '模型列表加载失败'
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
  // 切换模型先清空旧状态，避免上一个模型的信息与查看器残留。
  active.value = null
  links.value = []
  relatedExperiments.value = []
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
        ? '模型不存在或当前账号无权查看'
        : (error as Error).message || '模型加载失败'
  } finally {
    if (seq === detailSeq) detailLoading.value = false
  }
}

function retryDetail(): void {
  if (assetId.value) void loadDetail(assetId.value)
}

function backToChapter(): void {
  const context = chapterContext.value
  if (!context) return
  void router.push({
    name: 'chapter-learn',
    params: {
      courseUuid: context.courseUuid,
      knowledgePointId: String(context.kpId),
    },
  })
}

function openKnowledgePoint(link: AssetTeachingLink): void {
  void router.push({
    name: 'chapter-learn',
    params: {
      courseUuid: link.course_uuid,
      knowledgePointId: String(link.knowledge_point_id),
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
  const query: Record<string, string> = { from: 'model', assetId: String(current.id) }
  const context = chapterContext.value
  if (context) {
    query.courseUuid = context.courseUuid
    query.kpId = String(context.kpId)
  }
  if (search.value.trim()) query.modelQ = search.value.trim()
  if (selectedCategoryId.value != null) query.modelCategory = String(selectedCategoryId.value)
  if (exp.my_latest_attempt?.status === 'in_progress') {
    query.attemptId = String(exp.my_latest_attempt.id)
  }
  void router.push({
    name: 'tc-experiment-run',
    params: { experimentId: String(exp.id) },
    query,
  })
}

// 搜索词与分类同步到 URL，模型→实验→返回模型时保持原浏览上下文。
watch([search, selectedCategoryId], () => {
  const name = route.name === 'tc-model-detail' || route.name === 'tc-models' ? route.name : null
  if (!name) return
  void router.replace({
    name,
    params: assetId.value ? { assetId: String(assetId.value) } : {},
    query: contextQuery(),
  })
})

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
    }
  },
  { immediate: true },
)

onMounted(loadList)
</script>

<template>
  <div class="model-explore">
    <aside v-if="leftOpen" class="explore-panel left-panel">
      <div class="panel-head">
        <div>
          <h2>模型探索</h2>
          <span class="mm-muted">{{ summaries.length }} 个模型</span>
        </div>
        <el-button text size="small" @click="leftOpen = false">收起</el-button>
      </div>

      <div class="panel-scroll">
        <el-input v-model="search" size="small" placeholder="搜索模型名称 / 说明" clearable>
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
        <div v-if="listLoading" class="list-state" v-loading="true">正在加载模型列表…</div>
        <el-alert
          v-else-if="listError"
          type="error"
          :closable="false"
          :title="listError"
          show-icon
        />
        <el-empty
          v-else-if="!filteredModels.length"
          description="没有符合条件的模型"
          :image-size="56"
        />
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
              <el-tag v-if="model.status !== 'published'" size="small" type="info" effect="plain">
                {{ model.status === 'draft' ? '草稿' : '已归档' }}
              </el-tag>
            </span>
          </button>
        </div>
      </div>
    </aside>
    <button v-else type="button" class="panel-toggle" @click="leftOpen = true">展开模型目录</button>

    <section class="viewer-area">
      <div v-if="detailLoading && !active" class="state-box" v-loading="true">
        正在加载模型与 Manifest…
      </div>
      <el-result
        v-else-if="detailError && !active"
        icon="error"
        title="模型无法打开"
        :sub-title="detailError"
      >
        <template #extra>
          <el-button type="primary" @click="retryDetail">重试</el-button>
        </template>
      </el-result>
      <Asset3DViewer
        v-else-if="active"
        :glb-path="mediaUrl(active.glb_path)"
        :manifest="active.manifest"
        :hotspots="active.hotspots"
        :title="active.name"
        :teaching="teachingConfig"
      >
        <template #actions>
          <el-button v-if="chapterContext" size="small" @click="backToChapter">
            返回章节
          </el-button>
          <el-button size="small" @click="rightOpen = !rightOpen">
            {{ rightOpen ? '收起信息' : '模型信息' }}
          </el-button>
        </template>
      </Asset3DViewer>
      <el-empty v-else description="从左侧选择一个模型开始探索" />
    </section>

    <aside v-if="rightOpen" class="explore-panel right-panel">
      <div class="panel-head">
        <h2>模型信息</h2>
        <el-button text size="small" @click="rightOpen = false">收起</el-button>
      </div>
      <div class="panel-scroll">
        <template v-if="active">
          <div class="info-block">
            <div class="model-title">{{ active.name }}</div>
            <div v-if="active.description" class="model-desc">{{ active.description }}</div>
            <div v-if="capabilityTagList.length" class="tag-row">
              <el-tag v-for="tag in capabilityTagList" :key="tag" size="small" effect="plain">
                {{ tag }}
              </el-tag>
            </div>
            <el-button
              v-if="chapterContext"
              size="small"
              text
              type="primary"
              class="back-link"
              @click="backToChapter"
            >
              ← 返回原章节
            </el-button>
          </div>

          <div class="info-section">
            <h3>结构观察</h3>
            <p class="section-note">
              支持零件树与零件拾取、爆炸视图、剖切、基准面和装配步骤；可在模型上方工具栏操作。
            </p>
          </div>

          <div class="info-section">
            <h3>运动演示</h3>
            <p v-if="hasKinematics" class="section-note">
              已配置约束图运动学（kinematics），可在模型工具栏播放、暂停、单步或拖动转角。
            </p>
            <p v-else-if="hasMotions" class="section-note">
              已配置声明式运动（motions），可在模型工具栏播放或逐步查看。
            </p>
            <p v-else class="section-note muted">该模型暂未配置运动演示。</p>
          </div>

          <div v-if="focusRows.length || activeTeachingLink?.learning_note" class="info-section">
            <h3>重点结构</h3>
            <p v-if="activeTeachingLink?.learning_note" class="learning-note">
              {{ activeTeachingLink.learning_note }}
            </p>
            <div v-if="focusRows.length" class="focus-list">
              <div v-for="row in focusRows" :key="row.name" class="focus-item">
                <div class="focus-label">{{ row.label }}</div>
                <div v-if="row.note" class="focus-note">{{ row.note }}</div>
              </div>
            </div>
          </div>

          <div v-if="links.length" class="info-section">
            <h3>相关知识点</h3>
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
                  <el-tag
                    size="small"
                    :type="TEACHING_ROLE_TONE[link.display_role] ?? 'info'"
                    effect="plain"
                  >
                    {{ TEACHING_ROLE_LABEL[link.display_role] ?? link.display_role }}
                  </el-tag>
                </span>
                <span class="kp-course mm-muted">{{ link.course_name }}</span>
                <span v-if="link.learning_note" class="kp-note">{{ link.learning_note }}</span>
              </button>
            </div>
          </div>

          <div v-if="relatedExperiments.length" class="info-section">
            <h3>相关虚拟实验</h3>
            <div class="exp-list">
              <article v-for="exp in relatedExperiments" :key="exp.id" class="exp-item">
                <div class="exp-top">
                  <span class="exp-title">{{ exp.title }}</span>
                  <el-tag size="small" effect="plain">
                    {{ TYPE_LABEL[exp.experiment_type] ?? exp.experiment_type }}
                  </el-tag>
                </div>
                <div class="exp-meta mm-muted">
                  {{ experimentCourses(exp) }} · {{ exp.difficulty_label }}
                </div>
                <p class="exp-desc">{{ exp.goal || exp.description }}</p>
                <div v-if="exp.knowledge_points?.length" class="tag-row">
                  <el-tag
                    v-for="kp in exp.knowledge_points"
                    :key="kp.id"
                    size="small"
                    effect="plain"
                    type="info"
                  >
                    {{ kp.title }}
                  </el-tag>
                </div>
                <div class="exp-foot">
                  <span class="mm-muted">可调参数 {{ exp.parameter_count }} 个</span>
                  <el-button type="primary" size="small" @click="enterExperiment(exp)">
                    {{ exp.my_latest_attempt?.status === 'in_progress' ? '继续实验' : '进入实验' }}
                  </el-button>
                </div>
              </article>
            </div>
          </div>
        </template>
        <el-empty v-else description="选择一个模型查看详细信息" :image-size="56" />
      </div>
    </aside>
  </div>
</template>

<style scoped>
.model-explore {
  display: flex;
  align-items: stretch;
  height: calc(100vh - 106px);
  min-height: 540px;
  padding: 12px 16px 16px;
  gap: 12px;
  box-sizing: border-box;
}

.explore-panel {
  display: flex;
  flex-direction: column;
  background: #fff;
  border: 1px solid var(--mm-border);
  border-radius: 10px;
  min-height: 0;
  overflow: hidden;
}

.left-panel {
  width: 268px;
  flex: none;
}

.right-panel {
  width: 310px;
  flex: none;
}

.panel-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 10px 12px;
  border-bottom: 1px solid #eef0f4;
  flex: none;
}

.panel-head h2 {
  margin: 0;
  font-size: 14px;
}

.panel-head > div {
  display: flex;
  align-items: baseline;
  gap: 6px;
}

.panel-scroll {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 10px 12px 14px;
}

.section-label {
  font-size: 12px;
  font-weight: 600;
  color: #475569;
}

.category-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin: 12px 0 4px;
}

.category-all {
  border: none;
  background: transparent;
  font-size: 12px;
  color: #64748b;
  cursor: pointer;
  padding: 2px 6px;
  border-radius: 5px;
}

.category-all.active,
.category-all:hover {
  color: #1d4ed8;
  background: #eff6ff;
}

.cat-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  width: 100%;
  padding-right: 4px;
  font-size: 12.5px;
}

.cat-row.active .cat-label {
  color: #1d4ed8;
  font-weight: 600;
}

.cat-count {
  font-size: 11px;
}

.list-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin: 14px 0 6px;
  padding-top: 10px;
  border-top: 1px dashed #e2e8f0;
}

.list-state {
  min-height: 80px;
  font-size: 12px;
  color: #64748b;
  display: flex;
  align-items: center;
  justify-content: center;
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
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  background: #fff;
  cursor: pointer;
}

.model-item:hover {
  border-color: #bfdbfe;
  background: #f8fbff;
}

.model-item.active {
  border-color: #1d4ed8;
  background: #eff6ff;
}

.model-name {
  font-size: 13px;
  font-weight: 600;
  color: #0f172a;
}

.model-meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  font-size: 11px;
}

.panel-toggle {
  align-self: flex-start;
  border: 1px solid var(--mm-border);
  background: #fff;
  border-radius: 8px;
  padding: 7px 10px;
  font-size: 12px;
  cursor: pointer;
  writing-mode: vertical-rl;
  color: #475569;
}

.viewer-area {
  flex: 1;
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
}

.viewer-area :deep(.viewer) {
  height: 100%;
}

.state-box {
  flex: 1;
  display: flex;
  align-items: center;
  justify-content: center;
  background: #fff;
  border: 1px solid var(--mm-border);
  border-radius: 10px;
  color: #64748b;
  font-size: 13px;
}

.info-block {
  padding-bottom: 10px;
  border-bottom: 1px solid #eef0f4;
}

.model-title {
  font-size: 15px;
  font-weight: 700;
  color: #0f172a;
  margin-bottom: 4px;
}

.model-desc {
  font-size: 12.5px;
  line-height: 1.65;
  color: #475569;
  margin-bottom: 8px;
  white-space: pre-wrap;
}

.tag-row {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}

.back-link {
  margin-top: 6px;
  padding-left: 0;
}

.info-section {
  padding: 10px 0;
  border-bottom: 1px solid #eef0f4;
}

.info-section:last-child {
  border-bottom: none;
}

.info-section h3 {
  margin: 0 0 6px;
  font-size: 13px;
  color: #1e293b;
}

.section-note {
  margin: 0;
  font-size: 12px;
  line-height: 1.65;
  color: #475569;
}

.section-note.muted {
  color: #94a3b8;
}

.learning-note {
  margin: 0 0 8px;
  padding: 7px 8px;
  border-radius: 6px;
  background: #eff6ff;
  color: #1e40af;
  font-size: 12px;
  line-height: 1.6;
}

.focus-list {
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.focus-item {
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  padding: 5px 8px;
  background: #f8fafc;
}

.focus-label {
  font-size: 12.5px;
  font-weight: 600;
  color: #0f172a;
}

.focus-note {
  margin-top: 2px;
  font-size: 11.5px;
  line-height: 1.5;
  color: #64748b;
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
  border: 1px solid #e2e8f0;
  border-radius: 7px;
  padding: 7px 8px;
  background: #fff;
  cursor: pointer;
}

.kp-item:hover,
.kp-item.active {
  border-color: #93c5fd;
  background: #f8fbff;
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
  color: #0f172a;
}

.kp-course {
  font-size: 11px;
}

.kp-note {
  font-size: 11.5px;
  line-height: 1.5;
  color: #475569;
}

.exp-item {
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  padding: 8px 9px;
  background: #fff;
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
  color: #0f172a;
}

.exp-meta {
  font-size: 11px;
}

.exp-desc {
  margin: 0;
  font-size: 11.5px;
  line-height: 1.55;
  color: #475569;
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
  margin-top: 2px;
  font-size: 11px;
}

@media (max-width: 1100px) {
  .model-explore {
    height: auto;
    min-height: 0;
    flex-wrap: wrap;
  }
  .left-panel,
  .right-panel {
    width: 100%;
    max-height: 360px;
  }
  .viewer-area {
    width: 100%;
    height: 560px;
    flex: none;
  }
}
</style>
