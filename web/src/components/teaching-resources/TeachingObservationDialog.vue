<script setup lang="ts">
/** 教学观察弹窗：复用 Asset3DViewer 的教学观察模式，关闭即销毁释放 GPU。 */
import { computed } from 'vue'
import Asset3DViewer from '@/components/Asset3DViewer.vue'
import { mediaUrl } from '@/utils/media'
import {
  TEACHING_ROLE_LABEL,
  TEACHING_ROLE_TONE,
  capabilityTags,
  manifestCapabilities,
} from '@/utils/teachingResources'
import type { TeachingResourceItem, TeachingViewConfig } from '@/api/types'

const props = defineProps<{
  modelValue: boolean
  resource: TeachingResourceItem | null
}>()

const emit = defineEmits<{
  (e: 'update:modelValue', value: boolean): void
}>()

const visible = computed({
  get: () => props.modelValue,
  set: (value: boolean) => emit('update:modelValue', value),
})

const teachingConfig = computed<TeachingViewConfig | null>(() => {
  const row = props.resource
  if (!row) return null
  return {
    focusNodes: row.focus_nodes,
    nodeNotes: row.node_notes,
    learningNote: row.learning_note,
    defaultView: 'iso',
  }
})

const capabilities = computed(() =>
  props.resource ? manifestCapabilities(props.resource.asset.manifest) : null,
)
const tags = computed(() => (capabilities.value ? capabilityTags(capabilities.value) : []))
const viewerHeight = Math.max(380, Math.min(640, Math.round(window.innerHeight * 0.66)))
</script>

<template>
  <el-dialog
    v-model="visible"
    :title="resource ? `三维教学观察 · ${resource.asset.name}` : '三维教学观察'"
    width="92%"
    top="4vh"
    destroy-on-close
    class="teaching-observation-dialog"
  >
    <template v-if="resource">
      <div class="observation-meta">
        <el-tag size="small" :type="TEACHING_ROLE_TONE[resource.display_role] ?? 'info'" effect="plain">
          {{ TEACHING_ROLE_LABEL[resource.display_role] ?? resource.display_role }}
        </el-tag>
        <el-tag v-for="tag in tags" :key="tag" size="small" effect="plain" type="info">{{ tag }}</el-tag>
        <span v-if="resource.invalid_focus_nodes?.length" class="mm-muted missing-note">
          已忽略 Manifest 中不存在的重点节点
        </span>
      </div>
      <Asset3DViewer
        :key="`teach-${resource.knowledge_point_id}-${resource.id}`"
        :glb-path="mediaUrl(resource.asset.glb_path)"
        :manifest="resource.asset.manifest"
        :hotspots="resource.asset.hotspots"
        :title="resource.asset.name"
        :teaching="teachingConfig"
        :height="viewerHeight"
      />
    </template>
  </el-dialog>
</template>

<style scoped>
.observation-meta {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  margin-bottom: 8px;
}

.missing-note {
  font-size: 12px;
}
</style>
