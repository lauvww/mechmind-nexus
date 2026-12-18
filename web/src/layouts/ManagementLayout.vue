<script setup lang="ts">
/** 教学与管理布局：以列表/表格为主宽，统一页面头与内容区。 */
</script>

<template>
  <div class="management-layout mm-page">
    <slot name="header" />
    <div v-if="$slots.tabs" class="management-tabs"><slot name="tabs" /></div>
    <div class="management-content"><slot /></div>
  </div>
</template>

<style scoped>
.management-layout {
  display: flex;
  flex-direction: column;
  min-width: 0;
}

.management-tabs {
  margin-bottom: var(--mm-space-4);
}

.management-content {
  min-width: 0;
}
</style>
