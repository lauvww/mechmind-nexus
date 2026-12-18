<script setup lang="ts">
/** 状态标记：形状 + 文字 + 语义色，不只依赖颜色。 */
withDefaults(
  defineProps<{
    label: string
    tone?: 'neutral' | 'primary' | 'success' | 'warning' | 'danger' | 'info'
    size?: 'small' | 'default'
  }>(),
  { tone: 'neutral', size: 'default' },
)
</script>

<template>
  <span class="status-badge" :class="[`tone-${tone}`, `size-${size}`]">
    <span class="status-mark" aria-hidden="true"></span>
    <span class="status-label">{{ label }}</span>
  </span>
</template>

<style scoped>
.status-badge {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 2px 8px;
  border: 1px solid var(--badge-border);
  border-radius: var(--mm-radius-pill);
  background: var(--badge-bg);
  color: var(--badge-text);
  font-size: 12px;
  font-weight: 600;
  line-height: 1.5;
  white-space: nowrap;
}

.size-small {
  font-size: 11px;
  padding: 1px 6px;
}

.status-mark {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: currentColor;
  flex: none;
}

.tone-neutral {
  --badge-bg: var(--mm-surface-subtle);
  --badge-border: var(--mm-border);
  --badge-text: var(--mm-text-secondary);
}
.tone-primary {
  --badge-bg: var(--mm-primary-soft);
  --badge-border: var(--mm-selected-border);
  --badge-text: var(--mm-primary-active);
}
.tone-success {
  --badge-bg: var(--mm-success-bg);
  --badge-border: var(--mm-success-border);
  --badge-text: var(--mm-success);
}
.tone-warning {
  --badge-bg: var(--mm-warning-bg);
  --badge-border: var(--mm-warning-border);
  --badge-text: var(--mm-warning);
}
.tone-danger {
  --badge-bg: var(--mm-danger-bg);
  --badge-border: var(--mm-danger-border);
  --badge-text: var(--mm-danger);
}
.tone-info {
  --badge-bg: var(--mm-info-bg);
  --badge-border: var(--mm-info-border);
  --badge-text: var(--mm-info);
}
</style>
