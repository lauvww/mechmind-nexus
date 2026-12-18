<script setup lang="ts">
/** 列表工具栏：搜索、筛选、已选条件、清空筛选与右侧操作。 */
defineProps<{ count?: number | null; countLabel?: string }>()
</script>

<template>
  <div class="toolbar" role="toolbar">
    <div class="toolbar-filters"><slot /></div>
    <div class="toolbar-right">
      <span v-if="count != null" class="toolbar-count">{{ count }} {{ countLabel ?? '项' }}</span>
      <slot name="actions" />
    </div>
  </div>
</template>

<style scoped>
.toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--mm-space-3);
  flex-wrap: wrap;
  margin-bottom: var(--mm-space-4);
}

.toolbar-filters {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  flex: 1;
  min-width: 0;
}

.toolbar-right {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.toolbar-count {
  font-size: 12.5px;
  color: var(--mm-text-muted);
  font-variant-numeric: tabular-nums;
}
</style>
