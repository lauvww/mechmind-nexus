<script setup lang="ts">
/**
 * 相关虚拟实验：展示知识点关联的已发布实验，点击进入实验工作区。
 * 无关联实验时不渲染任何占位。
 */
import { useRouter } from 'vue-router'
import type { TeachingExperimentItem } from '@/api/types'
import { contextQuery } from '@/utils/navigationContext'

const props = defineProps<{
  experiments?: TeachingExperimentItem[]
  courseUuid?: string
  knowledgePointId?: number
}>()

const router = useRouter()
const TYPE_LABEL: Record<string, string> = {
  kinematics: '机构运动',
  transmission: '传动关系',
  assembly: '结构装配',
  engineering_parameter: '工程参数',
}

function openExperiment(row: TeachingExperimentItem): void {
  void props.experiments
  const experimentId = row.experiment_id ?? row.id
  const query = contextQuery({
    from: 'chapter',
    courseUuid: props.courseUuid,
    kpId: props.knowledgePointId,
  })
  router.push({
    name: 'studio-experiment-run',
    params: { experimentId: String(experimentId) },
    query,
  })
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
        <span class="experiment-top">
          <span class="experiment-name">{{ row.name }}</span>
          <span v-if="row.experiment_type" class="experiment-type">
            {{ TYPE_LABEL[row.experiment_type] ?? row.experiment_type }}
          </span>
        </span>
        <span v-if="row.goal || row.description" class="mm-muted experiment-note">
          {{ row.learning_note || row.goal || row.description }}
        </span>
        <span class="experiment-enter">进入实验 →</span>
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
  grid-template-columns: repeat(auto-fill, minmax(230px, 1fr));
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
  background: var(--mm-surface);
  cursor: pointer;
}

.experiment-card:hover {
  border-color: var(--mm-primary);
}

.experiment-top {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.experiment-name {
  font-size: 13px;
  font-weight: 600;
}

.experiment-type {
  font-size: 11px;
  color: var(--mm-primary);
  background: var(--mm-primary-soft);
  border-radius: 4px;
  padding: 1px 5px;
}

.experiment-note {
  font-size: 12px;
  line-height: 1.5;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.experiment-enter {
  font-size: 12px;
  color: var(--mm-primary);
  margin-top: 2px;
}
</style>
