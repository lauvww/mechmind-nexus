<script setup lang="ts">
/** 普通面板与分区：标题、辅助动作、正文插槽、可选折叠。 */
import { ref } from 'vue'

const props = withDefaults(
  defineProps<{
    title?: string
    subtitle?: string
    padded?: boolean
    collapsible?: boolean
    defaultOpen?: boolean
  }>(),
  { padded: true, collapsible: false, defaultOpen: true },
)
const open = ref(props.defaultOpen)
</script>

<template>
  <section class="panel-section" :class="{ 'is-padded': padded }">
    <header v-if="title || $slots.actions || collapsible" class="panel-section-head">
      <div class="panel-section-titles">
        <button
          v-if="collapsible"
          type="button"
          class="panel-section-toggle"
          :aria-expanded="open"
          @click="open = !open"
        >
          <el-icon><ArrowDown v-if="open" /><ArrowRight v-else /></el-icon>
          <span class="panel-section-title">{{ title }}</span>
        </button>
        <span v-else class="panel-section-title">{{ title }}</span>
        <span v-if="subtitle" class="panel-section-subtitle">{{ subtitle }}</span>
      </div>
      <div v-if="$slots.actions" class="panel-section-actions"><slot name="actions" /></div>
    </header>
    <div v-show="open" class="panel-section-body">
      <slot />
    </div>
  </section>
</template>

<style scoped>
.panel-section {
  background: var(--mm-surface);
  border: 1px solid var(--mm-border);
  border-radius: var(--mm-radius-panel);
  min-width: 0;
}

.panel-section + .panel-section {
  margin-top: var(--mm-space-4);
}

.panel-section.is-padded > .panel-section-body {
  padding: var(--mm-space-4);
}

.panel-section-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--mm-space-3);
  padding: 12px 16px;
  border-bottom: 1px solid var(--mm-border);
}

.panel-section-titles {
  display: flex;
  align-items: baseline;
  gap: 8px;
  flex-wrap: wrap;
  min-width: 0;
}

.panel-section-title {
  margin: 0;
  font-size: var(--mm-font-size-section);
  font-weight: 600;
  color: var(--mm-text);
}

.panel-section-subtitle {
  font-size: 12px;
  color: var(--mm-text-muted);
}

.panel-section-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

.panel-section-toggle {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  border: none;
  background: transparent;
  padding: 0;
  cursor: pointer;
  color: var(--mm-text);
}

.panel-section-toggle:hover .panel-section-title {
  color: var(--mm-primary);
}
</style>
