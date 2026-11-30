<script setup lang="ts">
/**
 * 思维导图资源卡片：markmap 渲染 + 节点统计。
 *
 * 高度可配：详情弹窗比列表预览宽得多，用同一个高度会让导图缩成一小块。
 */
import { computed } from 'vue'
import MindmapView from '@/components/MindmapView.vue'
import { normalizeMindmap, type MindmapNodeData } from '@/utils/resourceContent'

const props = defineProps<{
  content: Record<string, unknown>
  /** 导图画布高度（px）。 */
  height?: number
}>()

const mindmap = computed(() => normalizeMindmap(props.content))

function countNodes(nodes: MindmapNodeData[]): number {
  return nodes.reduce((total, node) => total + 1 + countNodes(node.children), 0)
}

function depthOf(nodes: MindmapNodeData[]): number {
  if (!nodes.length) return 0
  return 1 + Math.max(...nodes.map((node) => depthOf(node.children)))
}

const nodeCount = computed(() => countNodes(mindmap.value.children))
const depth = computed(() => depthOf(mindmap.value.children))
</script>

<template>
  <div class="mindmap-resource">
    <div class="mm-muted meta">
      共 {{ nodeCount }} 个节点 · {{ depth }} 层 · 滚轮缩放，右上角可全屏
    </div>
    <MindmapView
      :title="mindmap.title"
      :children="mindmap.children"
      :height="height ?? 460"
    />
  </div>
</template>

<style scoped>
.meta {
  font-size: 12px;
  margin-bottom: 6px;
}
</style>
