<script setup lang="ts">
import { computed } from 'vue'
import { RouterView, useRoute } from 'vue-router'

const route = useRoute()

/**
 * 普通页面仍按 fullPath 重建，避免复用组件时保留上一门课程的旧状态。
 * 三维教学中心内部切换模型/实验目录/历史时复用外层布局，不重建应用壳；
 * 模型探索监听 assetId 变化按需加载，实验工作区则按完整路径独立重建。
 */
const viewKey = computed(() => {
  if (route.name === 'tc-experiment-run') return route.fullPath
  if (route.path.startsWith('/teaching-center')) return 'teaching-center'
  return route.fullPath
})
</script>

<template>
  <RouterView :key="viewKey" />
</template>