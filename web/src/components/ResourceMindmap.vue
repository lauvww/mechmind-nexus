<script setup lang="ts">
/**
 * 思维导图资源卡片：markmap 渲染 + 节点统计。
 */
import { computed } from 'vue'
import MindmapView from '@/components/MindmapView.vue'
import { normalizeMindmap, type MindmapNodeData } from '@/utils/resourceContent'

const props = defineProps<{ content: Record<string, unknown> }>()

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
      共 {{ nodeCount }} 个节点 · {{ depth }} 层 · 支持滚轮缩放、点击节点折叠/展开
    </div>
    <MindmapView :title="mindmap.title" :children="mindmap.children" :height="460" />
  </div>
</template>

<style scoped>
.meta {
  font-size: 12px;
  margin-bottom: 8px;
}
</style>
