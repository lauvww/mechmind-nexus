<script setup lang="ts">
/** 模型资源管理：列表、筛选、预览、编辑、教学关联与删除。复杂编辑在独立页面。 */
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import * as mech from '@/api/mechmind'
import * as coursesApi from '@/api/courses'
import { useAuthStore } from '@/stores/auth'
import Asset3DViewer from '@/components/Asset3DViewer.vue'
import AssetTeachingLinksDialog from '@/components/teaching-resources/AssetTeachingLinksDialog.vue'
import PageHeader from '@/components/ui/PageHeader.vue'
import Toolbar from '@/components/ui/Toolbar.vue'
import EmptyState from '@/components/ui/EmptyState.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import StatusBadge from '@/components/ui/StatusBadge.vue'
import { mediaUrl } from '@/utils/media'
import type { Asset3D, Asset3DSummary, AssetCategory, Course } from '@/api/types'

const auth = useAuthStore()
const router = useRouter()

const assets = ref<Asset3DSummary[]>([])
const categories = ref<AssetCategory[]>([])
const courses = ref<Course[]>([])
const loading = ref(false)
const loadError = ref('')
const keyword = ref('')
const categoryFilter = ref<number | null>(null)
const statusFilter = ref('')

const linksOpen = ref(false)
const linksTarget = ref<Asset3DSummary | null>(null)

const previewOpen = ref(false)
const previewLoading = ref(false)
const previewAsset = ref<Asset3D | null>(null)
let previewSeq = 0

const courseMap = computed(() => new Map(courses.value.map((c) => [c.course_uuid, c.name])))
const categoryMap = computed(() => new Map(categories.value.map((c) => [c.id, c.name])))

const filtered = computed(() => {
  const text = keyword.value.trim().toLowerCase()
  return assets.value.filter((asset) => {
    if (categoryFilter.value != null && asset.category_id !== categoryFilter.value) return false
    if (statusFilter.value && asset.status !== statusFilter.value) return false
    if (!text) return true
    return asset.name.toLowerCase().includes(text) || (asset.description ?? '').toLowerCase().includes(text)
  })
})

function statusLabel(status: string): string {
  if (status === 'published') return '已发布'
  if (status === 'draft') return '草稿'
  return '已归档'
}

function statusTone(status: string): 'success' | 'warning' | 'neutral' {
  if (status === 'published') return 'success'
  if (status === 'draft') return 'warning'
  return 'neutral'
}

function clearFilters(): void {
  keyword.value = ''
  categoryFilter.value = null
  statusFilter.value = ''
}

onMounted(load)

async function load(): Promise<void> {
  loading.value = true
  loadError.value = ''
  try {
    const [assetRows, categoryRows, courseRows] = await Promise.all([
      mech.listAssetSummaries(auth.isTeacher),
      mech.listAssetCategories(),
      coursesApi.listCourses().catch(() => []),
    ])
    assets.value = assetRows
    categories.value = categoryRows
    courses.value = courseRows
  } catch (error) {
    loadError.value = (error as Error).message || '模型列表暂时无法加载。'
    assets.value = []
  } finally {
    loading.value = false
  }
}

function goCreate(): void {
  void router.push({ name: 'teach-model-new' })
}

function goEdit(asset: Asset3DSummary): void {
  void router.push({ name: 'teach-model-edit', params: { assetId: String(asset.id) } })
}

function openLinks(asset: Asset3DSummary): void {
  linksTarget.value = asset
  linksOpen.value = true
}

function onManageTeachingLink(payload: { courseUuid: string; knowledgePointId: number }): void {
  linksOpen.value = false
  void router.push({
    name: 'teach-course',
    params: { courseUuid: payload.courseUuid },
    query: { kp_id: String(payload.knowledgePointId) },
  })
}

async function openPreview(asset: Asset3DSummary): Promise<void> {
  const seq = ++previewSeq
  previewOpen.value = true
  previewLoading.value = true
  previewAsset.value = null
  try {
    const detail = await mech.getAsset(asset.id)
    if (seq === previewSeq) previewAsset.value = detail
  } catch (error) {
    if (seq === previewSeq) {
      ElMessage.error((error as Error).message || '模型暂时无法打开。')
      previewOpen.value = false
    }
  } finally {
    if (seq === previewSeq) previewLoading.value = false
  }
}

async function remove(asset: Asset3DSummary): Promise<void> {
  try {
    await ElMessageBox.confirm(`删除三维模型「${asset.name}」？已关联的教学知识点与实验绑定需要另行确认。`, '确认删除', {
      type: 'warning',
      confirmButtonText: '删除',
      cancelButtonText: '取消',
    })
  } catch {
    return
  }
  try {
    await mech.deleteAsset(asset.id)
    ElMessage.success('模型已删除')
    if (linksTarget.value?.id === asset.id) linksOpen.value = false
    await load()
  } catch {
    // 拦截器已提示原因
  }
}
</script>

<template>
  <div class="mm-page model-manage-page">
    <PageHeader
      eyebrow="教学管理"
      title="模型管理"
      subtitle="维护三维教学模型、显示配置与教学关联；具体编辑在独立页面完成，发布前校验与资产权限由后端保证。"
    >
      <template #actions>
        <el-button @click="router.push({ name: 'studio-models' })">打开模型探索</el-button>
        <el-button type="primary" @click="goCreate"><el-icon><Plus /></el-icon> 新增模型</el-button>
      </template>
    </PageHeader>

    <Toolbar :count="filtered.length" count-label="个模型">
      <el-input v-model="keyword" placeholder="搜索模型名称或说明" clearable style="width: 240px">
        <template #prefix><el-icon><Search /></el-icon></template>
      </el-input>
      <el-select v-model="categoryFilter" clearable placeholder="全部目录" style="width: 180px">
        <el-option v-for="cat in categories" :key="cat.id" :label="cat.name" :value="cat.id" />
      </el-select>
      <el-select v-model="statusFilter" clearable placeholder="全部状态" style="width: 130px">
        <el-option label="草稿" value="draft" />
        <el-option label="已发布" value="published" />
        <el-option label="已归档" value="archived" />
      </el-select>
      <el-button v-if="keyword || categoryFilter != null || statusFilter" text @click="clearFilters">清空筛选</el-button>
    </Toolbar>

    <ErrorState v-if="loadError" title="模型列表暂时无法加载" :message="loadError" @retry="load" />

    <section v-else class="panel-section table-panel">
      <el-table v-loading="loading" :data="filtered" size="default" empty-text=" ">
        <el-table-column label="模型" min-width="260">
          <template #default="{ row }">
            <div class="model-name">{{ row.name }}</div>
            <div class="cell-sub">{{ row.description || '暂无说明' }}</div>
          </template>
        </el-table-column>
        <el-table-column label="所属目录" min-width="140">
          <template #default="{ row }">{{ categoryMap.get(row.category_id) ?? '未分类' }}</template>
        </el-table-column>
        <el-table-column label="所属课程" min-width="160">
          <template #default="{ row }">{{ row.course_uuid ? (courseMap.get(row.course_uuid) ?? row.course_uuid) : '全局资源' }}</template>
        </el-table-column>
        <el-table-column label="状态" width="100">
          <template #default="{ row }">
            <StatusBadge :label="statusLabel(row.status)" :tone="statusTone(row.status)" size="small" />
          </template>
        </el-table-column>
        <el-table-column label="操作" width="280" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" size="small" @click="openPreview(row)">预览</el-button>
            <el-button link type="primary" size="small" @click="openLinks(row)">教学关联</el-button>
            <el-button link type="primary" size="small" @click="goEdit(row)">编辑</el-button>
            <el-button link type="danger" size="small" @click="remove(row)">删除</el-button>
          </template>
        </el-table-column>
        <template #empty>
          <EmptyState
            v-if="!loading"
            :title="assets.length ? '没有符合条件的模型' : '还没有三维模型'"
            :description="assets.length ? '尝试更换搜索词或清除筛选。' : '点击右上角「新增模型」添加 GLB 或参数化图元模型。'"
            :tone="assets.length ? 'filter' : 'empty'"
          />
        </template>
      </el-table>
    </section>

    <el-dialog v-model="previewOpen" :title="`模型预览：${previewAsset?.name ?? linksTarget?.name ?? ''}`" width="min(1080px, 94vw)" destroy-on-close>
      <div v-loading="previewLoading" class="preview-wrap">
        <Asset3DViewer
          v-if="previewAsset"
          :glb-path="mediaUrl(previewAsset.glb_path)"
          :manifest="previewAsset.manifest"
          :hotspots="previewAsset.hotspots"
          :title="previewAsset.name"
          :height="500"
        />
      </div>
    </el-dialog>

    <AssetTeachingLinksDialog
      v-model="linksOpen"
      :asset-id="linksTarget?.id ?? null"
      :asset-name="linksTarget?.name"
      @manage="onManageTeachingLink"
    />
  </div>
</template>

<style scoped>
.table-panel {
  padding: 4px 0;
  overflow: hidden;
}

.model-name {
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

.preview-wrap {
  min-height: 360px;
}
</style>
