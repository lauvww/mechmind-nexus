<script setup lang="ts">
/**
 * 重点观察零件选择器：从真实 Manifest nodes 多选并填写零件教学说明。
 * 不要求手填节点名；不存在的节点不会出现在选项中。
 */
import { computed } from 'vue'

const props = defineProps<{
  nodes: Array<{ name: string; label: string }>
  focusNodes: string[]
  nodeNotes: Record<string, string>
}>()

const emit = defineEmits<{
  (e: 'update:focusNodes', value: string[]): void
  (e: 'update:nodeNotes', value: Record<string, string>): void
}>()

const selected = computed(() => new Set(props.focusNodes))

function toggle(name: string, checked: boolean): void {
  const next = checked
    ? [...props.focusNodes.filter((item) => item !== name), name]
    : props.focusNodes.filter((item) => item !== name)
  emit('update:focusNodes', next)
  if (!checked && Object.prototype.hasOwnProperty.call(props.nodeNotes, name)) {
    const notes = { ...props.nodeNotes }
    delete notes[name]
    emit('update:nodeNotes', notes)
  }
}

function updateNote(name: string, value: string): void {
  const notes = { ...props.nodeNotes }
  if (value.trim()) notes[name] = value
  else delete notes[name]
  emit('update:nodeNotes', notes)
}

function noteFor(name: string): string {
  return props.nodeNotes[name] ?? ''
}
</script>

<template>
  <div class="focus-selector">
    <div v-if="!nodes.length" class="mm-muted empty-nodes">
      该模型 Manifest 没有声明零件节点，无法选择重点观察零件。
    </div>
    <template v-else>
      <div class="node-checks">
        <label v-for="node in nodes" :key="node.name" class="node-check" :class="{ checked: selected.has(node.name) }">
          <input
            type="checkbox"
            :checked="selected.has(node.name)"
            @change="toggle(node.name, ($event.target as HTMLInputElement).checked)"
          />
          <span class="node-label">{{ node.label }}</span>
          <span v-if="node.label !== node.name" class="node-name">{{ node.name }}</span>
        </label>
      </div>
      <div v-if="focusNodes.length" class="node-notes">
        <div v-for="name in focusNodes" :key="name" class="note-row">
          <span class="note-label">{{ nodes.find((node) => node.name === name)?.label || name }}</span>
          <el-input
            size="small"
            :model-value="noteFor(name)"
            maxlength="500"
            placeholder="该零件的教学说明（可选，留空回退 Manifest 标签）"
            @update:model-value="updateNote(name, $event)"
          />
        </div>
      </div>
    </template>
  </div>
</template>

<style scoped>
.focus-selector {
  display: flex;
  flex-direction: column;
  gap: 8px;
  width: 100%;
}

.empty-nodes {
  font-size: 12px;
  padding: 8px 0;
}

.node-checks {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.node-check {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 4px 8px;
  border: 1px solid var(--mm-border);
  border-radius: 6px;
  font-size: 12.5px;
  cursor: pointer;
  background: var(--mm-surface);
}

.node-check.checked {
  border-color: var(--mm-primary);
  background: var(--mm-primary-soft);
  color: var(--mm-primary);
}

.node-name {
  font-size: 11px;
  color: var(--mm-muted, var(--mm-text-muted));
}

.node-notes {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding-top: 4px;
}

.note-row {
  display: grid;
  grid-template-columns: 110px 1fr;
  align-items: center;
  gap: 8px;
}

.note-label {
  font-size: 12.5px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
</style>
