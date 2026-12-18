<script setup lang="ts">
/** 实验管理：列表、状态筛选、发布/下架、预览与进入独立配置编辑页。 */
import { computed, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import Asset3DViewer from '@/components/Asset3DViewer.vue'
import * as api from '@/api/experiments'
import type { ExperimentPayload } from '@/api/experiments'
import PageHeader from '@/components/ui/PageHeader.vue'
import Toolbar from '@/components/ui/Toolbar.vue'
import EmptyState from '@/components/ui/EmptyState.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import StatusBadge from '@/components/ui/StatusBadge.vue'
import { mediaUrl } from '@/utils/media'

const router = useRouter()
const loading = ref(false)
const rows = ref<ExperimentPayload[]>([])
const loadError = ref('')
const statusFilter = ref('')
const keyword = ref('')

const previewVisible = ref(false)
const previewLoading = ref(false)
const previewExp = ref<ExperimentPayload | null>(null)
const previewError = ref('')
const previewRow = ref<ExperimentPayload | null>(null)
let previewSeq = 0

const filtered = computed(() => {
  const text = keyword.value.trim().toLowerCase()
  return rows.value.filter((row) => {
    if (!text) return true
    return (
      row.title.toLowerCase().includes(text) ||
      (row.description ?? '').toLowerCase().includes(text) ||
      (row.asset_name ?? '').toLowerCase().includes(text)
    )
  })
})

const previewUrl = computed(() => mediaUrl(previewExp.value?.asset_glb_path ?? ''))
const previewManifest = computed(() => previewExp.value?.asset?.manifest ?? null)

const TYPE_LABEL: Record<string, string> = {
  kinematics: '机构运动实验',
  transmission: '传动关系实验',
  assembly: '结构与装配实验',
  engineering_parameter: '工程参数实验',
}

function statusLabel(status: string): string {
  if (status === 'published') return '已发布'
  if (status === 'draft') return '草稿'
  if (status === 'offline') return '已下架'
  return status
}

function statusTone(status: string): 'success' | 'warning' | 'info' {
  if (status === 'published') return 'success'
  if (status === 'draft') return 'info'
  return 'warning'
}

onMounted(load)
watch(statusFilter, load)

async function load(): Promise<void> {
  loading.value = true
  loadError.value = ''
  try {
    const params: Record<string, any> = {}
    if (statusFilter.value) params.status = statusFilter.value
    rows.value = (await api.listManage(params)).experiments
  } catch (error) {
    loadError.value = (error as Error).message || '实验列表暂时无法加载。'
    rows.value = []
  } finally {
    loading.value = false
  }
}

function goCreate(): void {
  void router.push({ name: 'teach-experiment-new' })
}

function goEdit(row: ExperimentPayload): void {
  void router.push({ name: 'teach-experiment-edit', params: { experimentId: String(row.id) } })
}

async function publish(row: ExperimentPayload): Promise<void> {
  try {
    await api.publishExperiment(row.id)
    ElMessage.success('实验已发布')
    await load()
  } catch {
    // 拦截器已给出校验失败原因
  }
}

async function offline(row: ExperimentPayload): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `下架后学生将无法在虚拟实验目录看到「${row.title}」，已有实验记录仍保留可查。确定下架？`,
      '下架实验',
      { type: 'warning', confirmButtonText: '下架', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    await api.offlineExperiment(row.id)
    ElMessage.success('实验已下架')
    await load()
  } catch {
    // ignore
  }
}

async function openPreview(row: ExperimentPayload): Promise<void> {
  const seq = ++previewSeq
  previewVisible.value = true
  previewLoading.value = true
  previewError.value = ''
  previewExp.value = null
  previewRow.value = row
  try {
    const data = await api.previewExperiment(row.id)
    if (seq !== previewSeq) return
    previewExp.value = data.experiment
  } catch (error) {
    if (seq === previewSeq) previewError.value = (error as Error).message || '预览加载失败。'
  } finally {
    if (seq === previewSeq) previewLoading.value = false
  }
}

function enterPreviewWorkspace(row: ExperimentPayload): void {
  previewVisible.value = false
  void router.push({
    name: 'studio-experiment-run',
    params: { experimentId: String(row.id) },
    query: { preview: '1', from: 'manage' },
  })
}

function goCenter(): void {
  void router.push({ name: 'studio-experiments' })
}
</script>

<template>
  <div class="mm-page experiment-manage-page">
    <PageHeader
      eyebrow="教学管理"
      title="实验管理"
      subtitle="管理虚拟实验的绑定模型、参数、问题、评分与发布状态；配置编辑在独立页面完成，发布前由后端校验资产与求解器可用性。"
    >
      <template #actions>
        <el-button @click="goCenter">返回虚拟实验目录</el-button>
        <el-button type="primary" @click="goCreate"><el-icon><Plus /></el-icon> 新建实验</el-button>
      </template>
    </PageHeader>

    <Toolbar :count="filtered.length" count-label="个实验">
      <el-input v-model="keyword" placeholder="搜索实验、说明或关联模型" clearable style="width: 250px">
        <template #prefix><el-icon><Search /></el-icon></template>
      </el-input>
      <el-radio-group v-model="statusFilter" size="small">
        <el-radio-button value="">全部</el-radio-button>
        <el-radio-button value="draft">草稿</el-radio-button>
        <el-radio-button value="published">已发布</el-radio-button>
        <el-radio-button value="offline">已下架</el-radio-button>
      </el-radio-group>
    </Toolbar>

    <ErrorState v-if="loadError" title="实验列表暂时无法加载" :message="loadError" @retry="load" />

    <section v-else class="panel-section table-panel">
      <el-table v-loading="loading" :data="filtered" empty-text=" ">
        <el-table-column label="实验" min-width="220">
          <template #default="{ row }">
            <div class="cell-title">{{ row.title }}</div>
            <div class="cell-sub">{{ row.description || '暂无简介' }}</div>
          </template>
        </el-table-column>
        <el-table-column label="类型 / 难度" width="118">
          <template #default="{ row }">
            <div>{{ TYPE_LABEL[row.experiment_type] ?? row.experiment_type }}</div>
            <div class="cell-sub">{{ row.difficulty_label }}</div>
          </template>
        </el-table-column>
        <el-table-column label="关联模型" min-width="140">
          <template #default="{ row }">
            <div>{{ row.asset_name }}</div>
            <div class="cell-sub">{{ row.motion_system === 'kinematics' ? '约束图运动学' : row.motion_system === 'motions' ? '声明式运动' : '未配置运动' }}</div>
          </template>
        </el-table-column>
        <el-table-column label="关联知识点" min-width="140">
          <template #default="{ row }">
            <div v-if="!row.knowledge_points?.length" class="cell-sub">未关联</div>
            <div v-for="kp in row.knowledge_points || []" :key="kp.id" class="cell-sub">
              {{ kp.course_name }} · {{ kp.title }}
            </div>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="86">
          <template #default="{ row }">
            <StatusBadge :label="statusLabel(row.status)" :tone="statusTone(row.status)" size="small" />
          </template>
        </el-table-column>
        <el-table-column label="记录数" width="78" align="center">
          <template #default="{ row }">
            <span class="mm-num">{{ row.submitted_count ?? 0 }} / {{ row.attempt_count ?? 0 }}</span>
            <div class="cell-sub">已提交/全部</div>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="228" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" size="small" @click="goEdit(row)">编辑</el-button>
            <el-button link type="primary" size="small" @click="openPreview(row)">预览</el-button>
            <el-button v-if="row.status !== 'published'" link type="success" size="small" @click="publish(row)">发布</el-button>
            <el-button v-else link type="warning" size="small" @click="offline(row)">下架</el-button>
            <el-button link type="primary" size="small" @click="enterPreviewWorkspace(row)">运行预览</el-button>
          </template>
        </el-table-column>
        <template #empty>
          <EmptyState
            v-if="!loading"
            :title="rows.length ? '没有符合条件的实验' : '还没有虚拟实验'"
            :description="rows.length ? '尝试清空状态筛选或更换搜索关键词。' : '点击右上角「新建实验」，选择模型并配置参数与评分。'"
            :tone="rows.length ? 'filter' : 'empty'"
          >
            <el-button v-if="rows.length" size="small" @click="keyword = ''; statusFilter = ''">清空筛选</el-button>
            <el-button v-else type="primary" size="small" @click="goCreate">新建实验</el-button>
          </EmptyState>
        </template>
      </el-table>
    </section>

    <el-dialog v-model="previewVisible" title="实验预览" width="min(980px, 94vw)" destroy-on-close>
      <div v-loading="previewLoading" class="preview-body">
        <ErrorState
          v-if="previewError"
          title="实验预览暂时无法加载"
          :message="previewError"
          @retry="previewRow ? openPreview(previewRow) : undefined"
        />
        <template v-else-if="previewExp">
          <div class="preview-grid">
            <div class="preview-viewer">
              <Asset3DViewer
                :glb-path="previewUrl"
                :manifest="previewManifest"
                :external-motion="true"
                :height="420"
              />
            </div>
            <div class="preview-info">
              <h3>{{ previewExp.title }}</h3>
              <div class="tag-row">
                <StatusBadge :label="TYPE_LABEL[previewExp.experiment_type] ?? previewExp.experiment_type" tone="primary" size="small" />
                <StatusBadge :label="previewExp.difficulty_label" tone="neutral" size="small" />
                <StatusBadge :label="statusLabel(previewExp.status)" :tone="statusTone(previewExp.status)" size="small" />
              </div>
              <p class="preview-goal">{{ previewExp.goal || previewExp.description || '暂无实验目标说明。' }}</p>
              <div class="preview-meta">关联模型：{{ previewExp.asset_name }}</div>
              <div class="preview-meta">关联知识点：{{ (previewExp.knowledge_points ?? []).map((kp) => kp.title).join('、') || '未关联' }}</div>
              <div class="preview-meta">可调参数 {{ previewExp.config?.parameters?.length ?? 0 }} 个 · 输出 {{ previewExp.config?.outputs?.length ?? 0 }} 项</div>
              <div class="preview-meta">
                预测题 {{ previewExp.config?.questions?.prediction?.length ?? 0 }} 道 ·
                分析题 {{ previewExp.config?.questions?.analysis?.length ?? 0 }} 道 ·
                评分项 {{ previewExp.config?.evaluation?.criteria?.length ?? 0 }} 项
              </div>
              <p class="preview-note">预览只展示已保存配置；发布前请以系统校验结果为准。</p>
            </div>
          </div>
        </template>
      </div>
      <template #footer>
        <el-button @click="previewVisible = false">关闭</el-button>
        <el-button v-if="previewExp" type="primary" @click="enterPreviewWorkspace(previewExp)">进入运行预览</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.table-panel {
  padding: 4px 0;
  overflow: hidden;
}

.cell-title {
  font-weight: 600;
  color: var(--mm-text);
  font-size: 13.5px;
}

.cell-sub {
  margin-top: 2px;
  font-size: 12px;
  color: var(--mm-text-muted);
  line-height: 1.5;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.preview-body {
  min-height: 260px;
}

.preview-grid {
  display: grid;
  grid-template-columns: minmax(0, 1.35fr) minmax(240px, 0.65fr);
  gap: 18px;
  align-items: start;
}

.preview-viewer {
  height: 420px;
  border: 1px solid var(--mm-border);
  border-radius: var(--mm-radius-panel);
  overflow: hidden;
  background: var(--mm-canvas-bg);
}

.preview-info h3 {
  margin: 0 0 8px;
  font-size: 16px;
  font-weight: 600;
}

.tag-row {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
  margin-bottom: 10px;
}

.preview-goal {
  margin: 0 0 10px;
  font-size: 12.5px;
  line-height: 1.65;
  color: var(--mm-text-secondary);
  white-space: pre-wrap;
}

.preview-meta {
  font-size: 12.5px;
  line-height: 1.8;
  color: var(--mm-text-secondary);
}

.preview-note {
  margin: 12px 0 0;
  padding: 8px 9px;
  border-radius: 6px;
  background: var(--mm-info-bg);
  border: 1px solid var(--mm-info-border);
  color: var(--mm-info);
  font-size: 12px;
  line-height: 1.55;
}

@media (max-width: 800px) {
  .preview-grid {
    grid-template-columns: 1fr;
  }
}
</style>
