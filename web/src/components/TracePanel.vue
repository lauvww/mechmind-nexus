<script setup lang="ts">
/**
 * 执行轨迹展示组件。
 *
 * 用法：
 *   <TracePanel :events="trace" :running="loading" />
 *
 * 事件类型与后端 `TraceRecorder` 一致；不同状态用不同颜色，
 * 让"降级/拒答/报错"在视觉上立刻可辨（这也是防幻觉的产品化体现）。
 */
import { computed } from 'vue'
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
    <div class="trace-head">
      <span>处理过程</span>
      <el-tag v-if="running" size="small" type="warning" effect="plain">处理中…</el-tag>
      <el-tag v-else size="small" type="info" effect="plain">{{ items.length }} 步</el-tag>
    </div>
    <div v-if="!items.length" class="mm-muted empty">尚无轨迹</div>
    <div v-for="(event, index) in items" :key="index" class="mm-trace-item">
      <span class="mm-trace-badge" :class="badgeClass(event.type)">{{ label(event.type) }}</span>
      <div class="trace-body">
        <div>{{ summary(event.summary) }}</div>
        <div class="mm-muted trace-meta">{{ event.elapsed_ms }} ms</div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.trace-panel {
  border: 1px solid var(--mm-border);
  border-radius: 8px;
  padding: 10px 12px;
  background: #fff;
}

.trace-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-weight: 600;
  font-size: 13px;
  margin-bottom: 6px;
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
