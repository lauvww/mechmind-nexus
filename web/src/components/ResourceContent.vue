<script setup lang="ts">
/**
 * 资源内容分发器：按 `resource_type` 选择对应的卡片视图。
 *
 * 资源预览、详情弹窗都复用这一个组件，保证五类结构化内容在任何入口
 * 看到的样子一致；未知类型退回可读的描述列表（绝不回 JSON 大段）。
 *
 * 注意：这里必须保持**单根节点**——多根组件无法接收父级传入的 class，
 * `class="preview-body"`（限高滚动）会静默失效。
 */
import { computed } from 'vue'
import ResourceDoc from '@/components/ResourceDoc.vue'
import ResourceMindmap from '@/components/ResourceMindmap.vue'
import ResourceQuiz from '@/components/ResourceQuiz.vue'
import ResourceReading from '@/components/ResourceReading.vue'
import ResourceAnimation from '@/components/ResourceAnimation.vue'
import type { Resource } from '@/api/types'

const props = defineProps<{
  resource: Pick<Resource, 'resource_type' | 'content'>
  /** 思维导图画布高度（px）：详情弹窗比列表预览宽，用同一个高度会显得很小。 */
  mindmapHeight?: number
}>()

const content = computed<Record<string, unknown>>(() => props.resource.content ?? {})

/** 未知类型的兜底：把顶层键值渲染成两列描述列表。 */
const fallbackRows = computed(() =>
  Object.entries(content.value)
    .filter(([, value]) => value !== null && value !== undefined && value !== '')
    .map(([key, value]) => ({
      key,
      value: typeof value === 'string' ? value : JSON.stringify(value),
    })),
)
</script>

<template>
  <div class="resource-content">
    <ResourceDoc v-if="resource.resource_type === 'doc'" :content="content" />
    <ResourceMindmap v-else-if="resource.resource_type === 'mindmap'" :content="content" :height="mindmapHeight" />
    <ResourceQuiz v-else-if="resource.resource_type === 'quiz'" :content="content" />
    <ResourceReading v-else-if="resource.resource_type === 'reading'" :content="content" />
    <ResourceAnimation v-else-if="resource.resource_type === 'animation'" :content="content" />
    <el-descriptions v-else :column="1" border size="small">
      <el-descriptions-item v-for="row in fallbackRows" :key="row.key" :label="row.key">
        {{ row.value }}
      </el-descriptions-item>
    </el-descriptions>
  </div>
</template>
