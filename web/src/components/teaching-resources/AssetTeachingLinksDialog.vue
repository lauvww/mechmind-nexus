<script setup lang="ts">
/** 三维资产详情：查看已关联课程/知识点/角色/数量，并跳转课程维护关联管理。 */
import { computed, ref, watch } from 'vue'
import * as teachingApi from '@/api/teachingResources'
import { TEACHING_ROLE_LABEL, TEACHING_ROLE_TONE } from '@/utils/teachingResources'
import type { AssetTeachingLinksResponse } from '@/api/types'

const props = defineProps<{
  modelValue: boolean
  assetId: number | null
  assetName?: string
}>()

const emit = defineEmits<{
  (e: 'update:modelValue', value: boolean): void
  (e: 'manage', payload: { courseUuid: string; knowledgePointId: number }): void
}>()

const visible = computed({
  get: () => props.modelValue,
  set: (value: boolean) => emit('update:modelValue', value),
})

const loading = ref(false)
const loadError = ref('')
const data = ref<AssetTeachingLinksResponse | null>(null)

async function load(): Promise<void> {
  if (!props.assetId) return
  loading.value = true
  loadError.value = ''
  try {
    data.value = await teachingApi.getAssetTeachingLinks(props.assetId)
  } catch (error) {
    loadError.value = error instanceof Error ? error.message : '加载关联信息失败'
    data.value = null
  } finally {
    loading.value = false
  }
}

watch(
  () => [props.modelValue, props.assetId] as const,
  ([open]) => {
    if (open) load()
  },
  { immediate: true },
)
</script>

<template>
  <el-dialog
    v-model="visible"
    :title="`教学关联 · ${assetName || data?.asset_name || ''}`"
    width="760px"
    top="8vh"
  >
    <el-skeleton v-if="loading" :rows="3" animated />
    <el-alert v-else-if="loadError" type="error" :closable="false" :title="loadError" show-icon>
      <el-button size="small" @click="load">重试</el-button>
    </el-alert>
    <template v-else-if="data">
      <div class="summary-row">
        <div class="summary-cell">
          <span class="summary-num">{{ data.course_count }}</span>
          <span class="mm-muted">关联课程</span>
        </div>
        <div class="summary-cell">
          <span class="summary-num">{{ data.knowledge_point_count }}</span>
          <span class="mm-muted">关联知识点</span>
        </div>
        <div class="summary-cell">
          <span class="summary-num">{{ data.count }}</span>
          <span class="mm-muted">关联总数</span>
        </div>
        <div class="role-counts">
          <el-tag v-for="(count, role) in data.role_counts" :key="role" size="small" effect="plain" :type="TEACHING_ROLE_TONE[String(role)] ?? 'info'">
            {{ TEACHING_ROLE_LABEL[String(role)] ?? role }} {{ count }}
          </el-tag>
        </div>
      </div>

      <el-empty v-if="!data.links.length" description="该模型尚未关联到任何知识点" :image-size="60" />
      <el-table v-else :data="data.links" size="small" max-height="420">
        <el-table-column prop="course_name" label="课程" min-width="120" show-overflow-tooltip />
        <el-table-column label="知识点" min-width="200" show-overflow-tooltip>
          <template #default="{ row }">
            <span class="mm-muted">第{{ row.chapter_no }}章</span>
            {{ row.knowledge_point_title }}
          </template>
        </el-table-column>
        <el-table-column label="角色" width="96">
          <template #default="{ row }">
            <el-tag size="small" effect="plain" :type="TEACHING_ROLE_TONE[row.display_role] ?? 'info'">
              {{ TEACHING_ROLE_LABEL[row.display_role] ?? row.display_role }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="顺序" prop="display_order" width="64" />
        <el-table-column label="操作" width="120">
          <template #default="{ row }">
            <el-button
              v-if="row.can_manage"
              text
              type="primary"
              size="small"
              @click="emit('manage', { courseUuid: row.course_uuid, knowledgePointId: row.knowledge_point_id })"
            >
              关联管理
            </el-button>
            <span v-else class="mm-muted small">仅查看</span>
          </template>
        </el-table-column>
      </el-table>
    </template>
    <template #footer>
      <el-button @click="visible = false">关闭</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.summary-row {
  display: flex;
  align-items: center;
  gap: 18px;
  flex-wrap: wrap;
  margin-bottom: 12px;
}

.summary-cell {
  display: flex;
  flex-direction: column;
  align-items: center;
  min-width: 64px;
  font-size: 12px;
}

.summary-num {
  font-size: 20px;
  font-weight: 600;
  color: var(--mm-primary);
}

.role-counts {
  display: flex;
  gap: 5px;
  flex-wrap: wrap;
  margin-left: auto;
}

.small {
  font-size: 12px;
}
</style>
