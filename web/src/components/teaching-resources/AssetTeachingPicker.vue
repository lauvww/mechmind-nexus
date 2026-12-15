<script setup lang="ts">
/** 教师端：从已有三维资产中选择模型关联到当前知识点（不重复上传/不改模型）。 */
import { computed, ref, watch } from 'vue'
import * as mech from '@/api/mechmind'
import { useAuthStore } from '@/stores/auth'
import Asset3DViewer from '@/components/Asset3DViewer.vue'
import { mediaUrl } from '@/utils/media'
import { capabilityTags, manifestCapabilities } from '@/utils/teachingResources'
import type { Asset3D, AssetCategory } from '@/api/types'

const props = defineProps<{
  modelValue: boolean
  excludedAssetIds?: number[]
}>()

const emit = defineEmits<{
  (e: 'update:modelValue', value: boolean): void
  (e: 'select', asset: Asset3D): void
}>()

const auth = useAuthStore()
const loading = ref(false)
const loadError = ref('')
const assets = ref<Asset3D[]>([])
const categories = ref<AssetCategory[]>([])
const keyword = ref('')
const categoryFilter = ref<string>('all')
const previewAsset = ref<Asset3D | null>(null)

const visible = computed({
  get: () => props.modelValue,
  set: (value: boolean) => emit('update:modelValue', value),
})

const excluded = computed(() => new Set(props.excludedAssetIds ?? []))

const categoryLabel = computed(() => {
  const byId = new Map(categories.value.map((row) => [row.id, row]))
  const path = (row: AssetCategory): string => {
    const parent = row.parent_id != null ? byId.get(row.parent_id) : null
    return parent ? `${parent.name} / ${row.name}` : row.name
  }
  return new Map(categories.value.map((row) => [row.id, path(row)]))
})

/** 分类筛选选项：顶级与子级都列出，带层级前缀。 */
const categoryOptions = computed(() => {
  const roots = categories.value.filter((row) => row.parent_id == null)
  const options: Array<{ value: string; label: string }> = [
    { value: 'all', label: '全部分类' },
    { value: 'unclassified', label: '未分类' },
  ]
  for (const root of roots) {
    options.push({ value: String(root.id), label: root.name })
    for (const child of categories.value.filter((row) => row.parent_id === root.id)) {
      options.push({ value: String(child.id), label: `　└ ${child.name}` })
    }
  }
  return options
})

const filteredAssets = computed(() => {
  const text = keyword.value.trim().toLowerCase()
  return assets.value.filter((asset) => {
    if (text && !asset.name.toLowerCase().includes(text)) return false
    if (categoryFilter.value === 'all') return true
    if (categoryFilter.value === 'unclassified') return asset.category_id == null
    return String(asset.category_id ?? '') === categoryFilter.value
  })
})

async function load(): Promise<void> {
  loading.value = true
  loadError.value = ''
  try {
    const [assetRows, categoryRows] = await Promise.all([
      mech.listAssets(undefined, auth.isTeacher),
      mech.listAssetCategories(),
    ])
    assets.value = assetRows
    categories.value = categoryRows
  } catch (error) {
    loadError.value = error instanceof Error ? error.message : '加载三维模型失败'
  } finally {
    loading.value = false
  }
}

watch(
  () => props.modelValue,
  (open) => {
    if (!open) {
      previewAsset.value = null
      return
    }
    keyword.value = ''
    categoryFilter.value = 'all'
    load()
  },
  { immediate: true },
)

function tagsOf(asset: Asset3D): string[] {
  return capabilityTags(manifestCapabilities(asset.manifest))
}

function choose(asset: Asset3D): void {
  if (excluded.value.has(asset.id)) return
  emit('select', asset)
}
</script>

<template>
  <el-dialog v-model="visible" title="选择已有三维模型" width="880px" top="6vh" append-to-body>
    <div class="picker-toolbar">
      <el-input
        v-model="keyword"
        placeholder="按模型名称搜索"
        clearable
        size="small"
        style="width: 220px"
      />
      <el-select v-model="categoryFilter" size="small" style="width: 180px">
        <el-option v-for="opt in categoryOptions" :key="opt.value" :label="opt.label" :value="opt.value" />
      </el-select>
      <span class="mm-muted picker-count">共 {{ filteredAssets.length }} 个模型</span>
    </div>

    <el-alert v-if="loadError" type="error" :closable="false" :title="loadError" show-icon>
      <el-button size="small" @click="load">重试</el-button>
    </el-alert>
    <el-skeleton v-else-if="loading" :rows="4" animated />
    <el-empty v-else-if="!filteredAssets.length" description="没有符合条件的已有模型" :image-size="60" />
    <div v-else class="picker-list">
      <div v-for="asset in filteredAssets" :key="asset.id" class="picker-row">
        <div class="picker-thumb" aria-hidden="true">
          <svg viewBox="0 0 64 64" fill="none" stroke="currentColor" stroke-width="2.2">
            <path d="M32 8 54 20v24L32 56 10 44V20L32 8Z" />
            <path d="M10 20l22 12 22-12M32 32v24" />
          </svg>
        </div>
        <div class="picker-main">
          <div class="picker-name-row">
            <span class="picker-name">{{ asset.name }}</span>
            <el-tag size="small" effect="plain" :type="asset.status === 'published' ? 'success' : 'info'">
              {{ asset.status === 'published' ? '已发布' : asset.status === 'draft' ? '草稿' : '已归档' }}
            </el-tag>
          </div>
          <div class="picker-meta">
            <span class="mm-muted">{{ asset.category_id != null ? categoryLabel.get(asset.category_id) : '未分类' }}</span>
            <el-tag v-for="tag in tagsOf(asset)" :key="tag" size="small" effect="plain" type="info">{{ tag }}</el-tag>
          </div>
        </div>
        <div class="picker-actions">
          <el-button size="small" @click="previewAsset = asset">预览</el-button>
          <el-button
            size="small"
            type="primary"
            :disabled="excluded.has(asset.id)"
            @click="choose(asset)"
          >
            {{ excluded.has(asset.id) ? '已关联' : '添加' }}
          </el-button>
        </div>
      </div>
    </div>

    <template #footer>
      <el-button @click="visible = false">关闭</el-button>
    </template>

    <el-dialog
      :model-value="Boolean(previewAsset)"
      :title="`模型预览：${previewAsset?.name ?? ''}`"
      width="760px"
      append-to-body
      destroy-on-close
      @update:model-value="(value: boolean) => { if (!value) previewAsset = null }"
    >
      <Asset3DViewer
        v-if="previewAsset"
        :key="`preview-${previewAsset.id}`"
        :glb-path="mediaUrl(previewAsset.glb_path)"
        :manifest="previewAsset.manifest"
        :hotspots="previewAsset.hotspots"
        :height="420"
      />
    </el-dialog>
  </el-dialog>
</template>

<style scoped>
.picker-toolbar {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 10px;
}

.picker-count {
  font-size: 12px;
}

.picker-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-height: 56vh;
  overflow-y: auto;
  padding-right: 2px;
}

.picker-row {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 10px;
  border: 1px solid var(--mm-border);
  border-radius: 8px;
}

.picker-thumb {
  flex: none;
  width: 44px;
  height: 44px;
  border-radius: 6px;
  background: linear-gradient(135deg, #eef4ff, #e7ecf7);
  color: #4b6cb7;
  display: flex;
  align-items: center;
  justify-content: center;
}

.picker-thumb svg {
  width: 26px;
  height: 26px;
}

.picker-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.picker-name-row {
  display: flex;
  align-items: center;
  gap: 6px;
}

.picker-name {
  font-size: 13.5px;
  font-weight: 600;
}

.picker-meta {
  display: flex;
  align-items: center;
  gap: 5px;
  flex-wrap: wrap;
  font-size: 12px;
}

.picker-actions {
  flex: none;
  display: flex;
  gap: 6px;
}
</style>
