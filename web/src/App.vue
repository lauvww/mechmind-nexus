<script setup lang="ts">
import { RouterView } from 'vue-router'
</script>

<template>
  <!--
    :key 让路由参数变化时强制重建页面组件。
    没有它时，从 /courses/A/resources 切到 /courses/B/resources 会复用组件实例，
    onMounted 不再执行，页面会留着上一门课程的数据——更危险的是
    CourseDetail 的"发布/转草稿"会用旧课程的状态去改新课程。
  -->
  <RouterView :key="$route.fullPath" />
</template>