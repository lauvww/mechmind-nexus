<script setup lang="ts">
/** 自动保存状态：待保存 / 保存中 / 已保存 / 保存失败（可重试）。 */
import { computed } from 'vue'

const props = withDefaults(
  defineProps<{
    status: 'idle' | 'pending' | 'saving' | 'saved' | 'error'
    errorText?: string
  }>(),
  { errorText: '暂时未保存，请重试。你填写的内容仍在。' },
)
const emit = defineEmits<{ (e: 'retry'): void }>()

const label = computed(() => {
  switch (props.status) {
    case 'pending':
      return '待保存…'
    case 'saving':
      return '保存中…'
    case 'saved':
      return '进度已保存'
    case 'error':
      return '保存失败'
    default:
      return ''
  }
})
</script>

<template>
  <span v-if="status !== 'idle'" class="save-status" :class="`is-${status}`" role="status">
    <el-icon v-if="status === 'saving'" class="is-loading"><Loading /></el-icon>
    <el-icon v-else-if="status === 'saved'"><CircleCheck /></el-icon>
    <el-icon v-else-if="status === 'error'"><Warning /></el-icon>
    <span>{{ label }}</span>
    <template v-if="status === 'error'">
      <span class="save-error-text">{{ errorText }}</span>
      <el-button link type="primary" size="small" @click="emit('retry')">重试</el-button>
    </template>
  </span>
</template>

<style scoped>
.save-status {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 12px;
  color: var(--mm-text-muted);
  white-space: nowrap;
}

.save-status.is-saved {
  color: var(--mm-success);
}

.save-status.is-error {
  color: var(--mm-danger);
}

.save-error-text {
  color: var(--mm-text-secondary);
  font-weight: 400;
}
</style>
