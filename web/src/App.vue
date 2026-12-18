<script setup lang="ts">
import { computed } from 'vue'
import { RouterView, useRoute } from 'vue-router'

const route = useRoute()

/**
 * 普通页面按 fullPath 重建，避免复用组件时保留上一门课程或任务状态。
 * 模型工作区在模型之间切换时复用同一实例（由页面监听 assetId 清理旧场景）；
 * 实验运行工作区按完整路径独立重建。
 */
const viewKey = computed(() => {
  if (route.name === 'studio-models' || route.name === 'studio-model') return 'studio-workspace'
  if (route.name === 'studio-experiment-run') return route.fullPath
  return route.fullPath
})
</script>

<template>
  <RouterView :key="viewKey" />
</template>
