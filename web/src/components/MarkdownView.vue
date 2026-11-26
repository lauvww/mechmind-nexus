<script setup lang="ts">
/**
 * Markdown 渲染组件（薄壳）：解析与安全规则在 `utils/markdown.ts`。
 *
 * - `html: false`：LLM / OCR 文本中的标签一律转义，绝不执行；
 * - 外链新窗口 + `noopener noreferrer`；
 * - `$...$` / `$$...$$` 数学文本按原文等宽展示，不被 Markdown 语法吃掉；
 * - 远程图片不自动加载，渲染成可点的外链入口（离线演示不挂破图）。
 */
import { computed } from 'vue'
import { renderMarkdown } from '@/utils/markdown'

const props = withDefaults(
  defineProps<{
    content?: string | null
    /** 紧凑排版：用于聊天气泡、引用摘录、卡片内嵌。 */
    compact?: boolean
  }>(),
  { content: '', compact: false },
)

const html = computed(() => renderMarkdown(props.content))
</script>

<template>
  <div class="mm-markdown" :class="{ 'is-compact': compact }" v-html="html" />
</template>

<style scoped>
.mm-markdown {
  font-size: 14px;
  line-height: 1.75;
  color: var(--mm-text);
  word-break: break-word;
  overflow-wrap: anywhere;
}

.mm-markdown :deep(> :first-child) {
  margin-top: 0;
}

.mm-markdown :deep(> :last-child) {
  margin-bottom: 0;
}

.mm-markdown :deep(h1),
.mm-markdown :deep(h2),
.mm-markdown :deep(h3),
.mm-markdown :deep(h4),
.mm-markdown :deep(h5) {
  margin: 1.1em 0 0.5em;
  font-weight: 600;
  line-height: 1.4;
}

.mm-markdown :deep(h1) {
  font-size: 20px;
  padding-bottom: 6px;
  border-bottom: 1px solid var(--mm-border);
}

.mm-markdown :deep(h2) {
  font-size: 18px;
}

.mm-markdown :deep(h3) {
  font-size: 16px;
}

.mm-markdown :deep(h4) {
  font-size: 15px;
}

.mm-markdown :deep(p) {
  margin: 0.55em 0;
}

.mm-markdown :deep(ul),
.mm-markdown :deep(ol) {
  margin: 0.5em 0;
  padding-left: 1.6em;
}

.mm-markdown :deep(li) {
  margin: 0.22em 0;
}

.mm-markdown :deep(li > p) {
  margin: 0.2em 0;
}

.mm-markdown :deep(blockquote) {
  margin: 0.7em 0;
  padding: 6px 12px;
  border-left: 3px solid var(--mm-primary);
  background: #f8fafc;
  color: #374151;
}

.mm-markdown :deep(blockquote > :first-child) {
  margin-top: 0;
}

.mm-markdown :deep(blockquote > :last-child) {
  margin-bottom: 0;
}

.mm-markdown :deep(code) {
  font-family: 'JetBrains Mono', 'SFMono-Regular', Consolas, monospace;
  font-size: 12.5px;
  background: #f3f4f6;
  color: #b91c1c;
  padding: 1px 5px;
  border-radius: 4px;
}

.mm-markdown :deep(pre) {
  margin: 0.8em 0;
  padding: 12px 14px;
  background: #f6f8fa;
  border: 1px solid var(--mm-border);
  border-radius: 8px;
  overflow-x: auto;
}

.mm-markdown :deep(pre code) {
  display: block;
  background: transparent;
  color: inherit;
  padding: 0;
  font-size: 12.5px;
  line-height: 1.6;
}

.mm-markdown :deep(.mm-table-wrap) {
  margin: 0.8em 0;
  overflow-x: auto;
}

.mm-markdown :deep(table) {
  border-collapse: collapse;
  min-width: 60%;
  font-size: 13px;
}

.mm-markdown :deep(th),
.mm-markdown :deep(td) {
  border: 1px solid var(--mm-border);
  padding: 6px 10px;
  text-align: left;
  vertical-align: top;
}

.mm-markdown :deep(th) {
  background: #f8fafc;
  font-weight: 600;
  white-space: nowrap;
}

.mm-markdown :deep(hr) {
  border: none;
  border-top: 1px solid var(--mm-border);
  margin: 1.2em 0;
}

.mm-markdown :deep(a) {
  color: var(--mm-primary);
  text-decoration: none;
  border-bottom: 1px dashed rgba(31, 111, 235, 0.4);
}

.mm-markdown :deep(a:hover) {
  border-bottom-style: solid;
}

/* 远程图片不自动加载：显示为可点的外链标记。 */
.mm-markdown :deep(.mm-ext-image) {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 12px;
  color: #475569;
  background: #f1f5f9;
  border: 1px dashed #cbd5e1;
  border-radius: 5px;
  padding: 1px 8px;
  margin: 2px 0;
}

.mm-markdown :deep(.mm-ext-image::before) {
  content: '🖼';
  font-size: 12px;
}

/* 数学文本：等宽显示，不做公式排版；长公式可横向滚动。 */
.mm-markdown :deep(.mm-math) {
  font-family: 'JetBrains Mono', 'SFMono-Regular', Consolas, monospace;
  font-size: 12.5px;
  background: #eef2ff;
  color: #3730a3;
  padding: 1px 5px;
  border-radius: 4px;
  white-space: pre-wrap;
}

.mm-markdown :deep(.mm-math-inline-block) {
  white-space: normal;
}

.mm-markdown :deep(.mm-math-block) {
  display: block;
  margin: 0.8em 0;
  padding: 10px 12px;
  background: #f5f7ff;
  border: 1px dashed #c7d2fe;
  border-radius: 8px;
  overflow-x: auto;
  white-space: pre-wrap;
}

.mm-markdown.is-compact {
  font-size: 13px;
  line-height: 1.7;
}

.mm-markdown.is-compact :deep(h1) {
  font-size: 17px;
}

.mm-markdown.is-compact :deep(h2) {
  font-size: 16px;
}

.mm-markdown.is-compact :deep(h3) {
  font-size: 15px;
}
</style>
