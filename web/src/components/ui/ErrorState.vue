<script setup lang="ts">
/** 页面/局部读取失败：保留上下文，说明影响并给出重试。 */
withDefaults(
  defineProps<{
    title?: string
    message?: string
    retryLabel?: string
  }>(),
  { title: '内容暂时无法加载', retryLabel: '重试' },
)
const emit = defineEmits<{ (e: 'retry'): void }>()
</script>

<template>
  <div class="error-state" role="alert">
    <div class="error-mark" aria-hidden="true"><el-icon :size="20"><WarningFilled /></el-icon></div>
    <div class="error-main">
      <div class="error-title">{{ title }}</div>
      <p v-if="message" class="error-message">{{ message }}</p>
      <p class="error-hint">当前内容未加载，不会显示为空数据；你可以重试或稍后再来。</p>
    </div>
    <el-button size="small" @click="emit('retry')">{{ retryLabel }}</el-button>
  </div>
</template>

<style scoped>
.error-state {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 14px 16px;
  border: 1px solid var(--mm-danger-border);
  border-radius: var(--mm-radius-panel);
  background: var(--mm-danger-bg);
  color: var(--mm-danger);
}

.error-mark {
  flex: none;
  margin-top: 1px;
}

.error-main {
  flex: 1;
  min-width: 0;
}

.error-title {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--mm-danger);
}

.error-message {
  margin: 3px 0 0;
  font-size: 12.5px;
  line-height: 1.5;
  color: var(--mm-text-secondary);
}

.error-hint {
  margin: 3px 0 0;
  font-size: 12px;
  color: var(--mm-text-muted);
}
</style>
