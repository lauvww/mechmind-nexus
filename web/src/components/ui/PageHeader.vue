<script setup lang="ts">
/** 页面头：位置/标题/上下文 + 一个主要动作区域。 */
defineProps<{
  title: string
  subtitle?: string
  eyebrow?: string
}>()
</script>

<template>
  <header class="page-header">
    <div class="page-header-main">
      <div v-if="eyebrow" class="page-header-eyebrow">{{ eyebrow }}</div>
      <h1 class="page-header-title">{{ title }}</h1>
      <p v-if="subtitle" class="page-header-subtitle">{{ subtitle }}</p>
      <div v-if="$slots.meta" class="page-header-meta"><slot name="meta" /></div>
    </div>
    <div v-if="$slots.actions" class="page-header-actions"><slot name="actions" /></div>
  </header>
</template>

<style scoped>
.page-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--mm-space-4);
  flex-wrap: wrap;
  margin-bottom: var(--mm-space-6);
}

.page-header-main {
  min-width: 0;
  flex: 1;
}

.page-header-eyebrow {
  font-size: 12px;
  font-weight: 600;
  color: var(--mm-primary);
  letter-spacing: 0.04em;
  margin-bottom: 4px;
}

.page-header-title {
  margin: 0;
  font-size: var(--mm-font-size-page-title);
  font-weight: 600;
  line-height: 1.3;
  color: var(--mm-text);
}

.page-header-subtitle {
  margin: 6px 0 0;
  max-width: 760px;
  color: var(--mm-text-secondary);
  font-size: 13px;
  line-height: 1.6;
}

.page-header-meta {
  margin-top: 10px;
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.page-header-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

@media (max-width: 768px) {
  .page-header {
    margin-bottom: var(--mm-space-4);
  }
  .page-header-title {
    font-size: 22px;
  }
}
</style>
