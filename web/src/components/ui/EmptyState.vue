<script setup lang="ts">
/** 空状态：区分无内容、无筛选结果、尚未选择。 */
withDefaults(
  defineProps<{
    title: string
    description?: string
    tone?: 'empty' | 'filter' | 'select'
  }>(),
  { tone: 'empty' },
)
</script>

<template>
  <div class="empty-state" :class="`tone-${tone}`" role="status">
    <div class="empty-mark" aria-hidden="true">
      <el-icon :size="24">
        <Filter v-if="tone === 'filter'" />
        <Pointer v-else-if="tone === 'select'" />
        <Box v-else />
      </el-icon>
    </div>
    <div class="empty-title">{{ title }}</div>
    <p v-if="description" class="empty-desc">{{ description }}</p>
    <div v-if="$slots.default" class="empty-actions"><slot /></div>
  </div>
</template>

<style scoped>
.empty-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  text-align: center;
  padding: 32px 20px;
  color: var(--mm-text-secondary);
}

.empty-mark {
  width: 44px;
  height: 44px;
  border-radius: 50%;
  background: var(--mm-surface-subtle);
  color: var(--mm-text-muted);
  display: flex;
  align-items: center;
  justify-content: center;
  margin-bottom: 10px;
}

.empty-title {
  font-size: 14px;
  font-weight: 600;
  color: var(--mm-text);
}

.empty-desc {
  margin: 5px 0 0;
  max-width: 420px;
  font-size: 12.5px;
  line-height: 1.6;
  color: var(--mm-text-muted);
}

.empty-actions {
  margin-top: 14px;
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  justify-content: center;
}
</style>
