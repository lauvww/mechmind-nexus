<script setup lang="ts">
/** 学生章节工作区「三维教学资源」独立区域（无关联时不渲染占位）。 */
import { computed } from 'vue'
import type { TeachingExperimentItem, TeachingResourceItem } from '@/api/types'
import AssetTeachingCard from './AssetTeachingCard.vue'
import RelatedExperimentSection from './RelatedExperimentSection.vue'

const props = defineProps<{
  resources: TeachingResourceItem[]
  experiments?: TeachingExperimentItem[]
  kpId?: number
}>()

const emit = defineEmits<{
  (e: 'open', item: TeachingResourceItem): void
}>()

const visibleResources = computed(() =>
  props.resources.filter((row) => row.asset?.status === 'published'),
)
</script>

<template>
  <section v-if="visibleResources.length" class="section teaching-resources-section">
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
    <!-- 预留：实验模块接入后由后端返回 experiments，当前为空不渲染 -->
    <RelatedExperimentSection :experiments="experiments" :kp-id="kpId" />
  </section>
</template>

<style scoped>
.teaching-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(230px, 1fr));
  gap: 12px;
}
</style>
