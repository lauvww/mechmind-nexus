<script setup lang="ts">
/** 学生章节工作区「三维教学资源」独立区域（无关联时不渲染占位）。 */
import { computed } from 'vue'
import type { TeachingExperimentItem, TeachingResourceItem } from '@/api/types'
import AssetTeachingCard from './AssetTeachingCard.vue'
import RelatedExperimentSection from './RelatedExperimentSection.vue'

const props = defineProps<{
  resources: TeachingResourceItem[]
  experiments?: TeachingExperimentItem[]
  courseUuid?: string
  knowledgePointId?: number
}>()

const emit = defineEmits<{
  (e: 'open', item: TeachingResourceItem): void
}>()

const visibleResources = computed(() =>
  props.resources.filter((row) => row.asset?.status === 'published'),
)
</script>

<template>
  <section
    v-if="visibleResources.length || (experiments && experiments.length)"
    class="section teaching-resources-section"
  >
    <template v-if="visibleResources.length">
      <div class="section-head">
        <h3>三维教学资源</h3>
        <span class="mm-muted">{{ visibleResources.length }} 个模型</span>
      </div>
      <div class="teaching-grid">
        <AssetTeachingCard
          v-for="item in visibleResources"
          :key="item.id"
          :item="item"
          @open="emit('open', $event)"
        />
      </div>
    </template>
    <RelatedExperimentSection
      :experiments="experiments"
      :course-uuid="courseUuid"
      :knowledge-point-id="knowledgePointId"
    />
  </section>
</template>

<style scoped>
.teaching-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(230px, 1fr));
  gap: 12px;
}
</style>
