<script setup lang="ts">
/**
 * 执行轨迹展示组件。
 *
 * 用法：
 *   <TracePanel :events="trace" :running="loading" />
 *
 * 事件类型与后端 `TraceRecorder` 一致；不同状态用不同颜色，
 * 让"降级/拒答/报错"在视觉上立刻可辨（这也是防幻觉的产品化体现）。
 *
 * **默认折叠**：轨迹是过程信息，不是学习者要看的结果。展开时 4 步就要占掉
 * 大半屏，把真正生成的内容挤下去。生成中自动展开（这时过程就是用户唯一能看
 * 的东西），生成结束自动收起；用户手动展开后不再干预。
 */
import { computed, ref, watch } from 'vue'
import type { TraceEvent } from '@/api/types'

const props = defineProps<{
  events: TraceEvent[]
  running?: boolean
}>()

const LABELS: Record<string, string> = {
  agent_start: '开始',
  retrieval: '查找资料',
  llm_call: '生成内容',
  validation: '内容检查',
  agent_end: '完成',
  refusal: '无法回答',
  degraded: '原文摘录',
  error: '异常',
}

const BADGE_CLASS: Record<string, string> = {
  refusal: 'is-bad',
  error: 'is-bad',
  degraded: 'is-warn',
  agent_end: 'is-ok',
  validation: 'is-ok',
}

const items = computed(() => props.events ?? [])
const expanded = ref(Boolean(props.running))
/** 用户手动开合过就不再自动跟随，避免生成结束时把用户展开的面板收掉。 */
let userToggled = false

watch(
  () => props.running,
  (running) => {
    if (userToggled) return
    expanded.value = Boolean(running)
  },
)

function toggle(): void {
  userToggled = true
  expanded.value = !expanded.value
}

function label(type: string): string {
  return LABELS[type] ?? type
}

/** 摘要里只保留面向使用者的说法。 */
function summary(text: string): string {
  return text
    .replace(/课程知识库资料/g, '课程资料')
    .replace(/知识库资料/g, '课程资料')
    .replace(/知识库/g, '课程资料')
    .replace(/检索/g, '查找')
    .replace(/画像/g, '学习情况')
    .replace(/LLM/g, '智能服务')
    .replace(/降级/g, '原文摘录')
}

function badgeClass(type: string): string {
  return BADGE_CLASS[type] ?? ''
}
</script>

<template>
  <div class="trace-panel">
    <div class="trace-head" role="button" tabindex="0" @click="toggle" @keydown.enter="toggle">
      <span class="head-label">处理过程</span>
      <el-tag v-if="running" size="small" type="warning" effect="plain">处理中…</el-tag>
      <span v-else class="mm-muted head-count">{{ items.length }} 步</span>
      <span class="toggle-icon" :class="{ open: expanded }" />
    </div>
    <div v-show="expanded" class="trace-body-wrap">
      <div v-if="!items.length" class="mm-muted empty">尚无轨迹</div>
      <div v-for="(event, index) in items" :key="index" class="mm-trace-item">
        <span class="mm-trace-badge" :class="badgeClass(event.type)">{{ label(event.type) }}</span>
        <div class="trace-body">
          <div>{{ summary(event.summary) }}</div>
          <span class="mm-muted trace-meta">{{ event.elapsed_ms }} ms</span>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.trace-panel {
  border: 1px solid var(--mm-border);
  border-radius: 8px;
  background: var(--mm-surface);
}

.trace-head {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 7px 12px;
  font-weight: 600;
  font-size: 13px;
  cursor: pointer;
  user-select: none;
}

.head-label {
  color: var(--mm-text);
}

.head-count {
  font-weight: 400;
}

.toggle-icon {
  margin-left: auto;
  width: 6px;
  height: 6px;
  border-right: 1.5px solid var(--mm-muted);
  border-bottom: 1.5px solid var(--mm-muted);
  transform: rotate(45deg);
  transition: transform 0.15s ease;
}

.toggle-icon.open {
  transform: rotate(-135deg);
}

.trace-body-wrap {
  padding: 0 12px 10px;
  border-top: 1px dashed var(--mm-border);
}

.empty {
  font-size: 12px;
  padding: 6px 0;
}

.trace-body {
  flex: 1;
  font-size: 13px;
}

.trace-meta {
  font-size: 11px;
}
</style>
