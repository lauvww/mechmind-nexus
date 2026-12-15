<script setup lang="ts">
/**
 * 相关虚拟实验（预留组件）。
 *
 * 虚拟实验模块由并行分支接入；当前后端返回空列表，本组件在无数据时
 * 完全不渲染，不显示假实验/占位入口。接入后只需传入关联实验列表即可展示。
 */
import type { TeachingExperimentItem } from '@/api/types'

const props = defineProps<{
  experiments?: TeachingExperimentItem[]
  kpId?: number
}>()

function openExperiment(row: TeachingExperimentItem): void {
  // 扩展位：虚拟实验模块接入后在此路由到实验详情（无需改本组件结构）
  void props.kpId
  void row
}
</script>

<template>
  <div v-if="experiments && experiments.length" class="related-experiments">
    <div class="section-head">
      <h3>相关虚拟实验</h3>
      <span class="mm-muted">{{ experiments.length }} 个实验</span>
    </div>
    <div class="experiment-list">
      <button
        v-for="row in experiments"
        :key="row.id"
        type="button"
        class="experiment-card"
        @click="openExperiment(row)"
      >
        <span class="experiment-name">{{ row.name }}</span>
        <span v-if="row.learning_note" class="mm-muted experiment-note">{{ row.learning_note }}</span>
      </button>
    </div>
  </div>
</template>

<style scoped>
.related-experiments {
  margin-top: 14px;
}

.section-head {
  display: flex;
  align-items: baseline;
  gap: 8px;
  margin-bottom: 8px;
}

.section-head h3 {
  margin: 0;
  font-size: 15px;
}

.experiment-list {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
  gap: 10px;
}

.experiment-card {
  display: flex;
  flex-direction: column;
  gap: 4px;
  text-align: left;
  padding: 10px 12px;
  border: 1px solid var(--mm-border);
  border-radius: 8px;
  background: #fff;
  cursor: pointer;
}

.experiment-name {
  font-size: 13px;
  font-weight: 600;
}

.experiment-note {
  font-size: 12px;
}
</style>
