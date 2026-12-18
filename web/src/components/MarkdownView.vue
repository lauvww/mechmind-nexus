<script setup lang="ts">
/**
 * Markdown 渲染组件（薄壳）：解析与安全规则在 `utils/markdown.ts`。
 *
 * - 知识库离线转换带来的 `<table>` 等结构标签会被渲染，再经 DOMPurify 白名单
 *   净化；script / iframe / 远程 img 一律剥掉；
 * - 外链新窗口 + `noopener noreferrer`；
 * - `$...$` / `$$...$$` 数学公式由标准 `@mdit/plugin-katex` 渲染；
 * - 远程图片不自动加载，渲染成可点的外链入口（离线演示不挂破图）。
 */
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import renderMathInElement from 'katex/contrib/auto-render'
import { renderMarkdown } from '@/utils/markdown'

const props = withDefaults(
  defineProps<{
    content?: string | null
    /** 紧凑排版：用于聊天气泡、引用摘录、卡片内嵌。 */
    compact?: boolean
    /** 本次真实 citations 的编号映射：证据编号数字 -> 引用数组位置。 */
    citationMap?: Record<string, number>
  }>(),
  { content: '', compact: false, citationMap: undefined },
)
const emit = defineEmits<{ (e: 'citation-click', position: number): void }>()

const html = computed(() => renderMarkdown(props.content))
const root = ref<HTMLElement | null>(null)

/**
 * 知识库里的 `<table>` 是原始 HTML，Markdown 的 KaTeX 插件不会进入 HTML 块。
 * 表格单元格里的 `$...$` 渲染后仍是源码；挂载后对真实 DOM 再做一次 KaTeX
 * auto-render，把 HTML 表格和普通 Markdown 里的公式统一成同一套排版。
 */
function renderEmbeddedMath(): void {
  if (!root.value) return
  renderMathInElement(root.value, {
    delimiters: [
      { left: '$$', right: '$$', display: true },
      { left: '$', right: '$', display: false },
    ],
    throwOnError: false,
    strict: false,
    ignoredTags: ['script', 'noscript', 'style', 'textarea', 'pre', 'code', 'option'],
  })
}

/** 把已通过服务端校验的引用标记映射成可点击短序号；未知标记保持原文。 */
function enhanceCitationMarkers(): void {
  if (!root.value || !props.citationMap) return
  const map = props.citationMap
  const walker = document.createTreeWalker(root.value, NodeFilter.SHOW_TEXT)
  const nodes: Text[] = []
  let current = walker.nextNode() as Text | null
  while (current) {
    const parent = current.parentElement
    if (
      parent &&
      !parent.closest('pre, code, .katex, button, .citation-ref') &&
      /\[(?:[Ee])?\d+\]/.test(current.nodeValue ?? '')
    ) {
      nodes.push(current)
    }
    current = walker.nextNode() as Text | null
  }
  for (const node of nodes) {
    const text = node.nodeValue ?? ''
    const fragment = document.createDocumentFragment()
    const regex = /\[(?:[Ee])?(\d+)\]/g
    let last = 0
    let match: RegExpExecArray | null
    while ((match = regex.exec(text))) {
      if (match.index > last) {
        fragment.appendChild(document.createTextNode(text.slice(last, match.index)))
      }
      const position = map[String(Number(match[1]))]
      if (position === undefined) {
        fragment.appendChild(document.createTextNode(match[0]))
      } else {
        const button = document.createElement('button')
        button.type = 'button'
        button.className = 'citation-ref'
        button.dataset.citePosition = String(position)
        button.title = '查看对应参考内容'
        button.setAttribute('aria-label', `查看第 ${position + 1} 条参考内容`)
        button.textContent = `[${position + 1}]`
        fragment.appendChild(button)
      }
      last = match.index + match[0].length
    }
    if (last < text.length) fragment.appendChild(document.createTextNode(text.slice(last)))
    node.parentNode?.replaceChild(fragment, node)
  }
}

async function refreshRendered(): Promise<void> {
  await nextTick()
  if (!root.value) return
  // citationMap 后到达（流式结束时）时，用同一份已净化 HTML 重新渲染后再标记。
  if (root.value.innerHTML !== html.value) root.value.innerHTML = html.value
  renderEmbeddedMath()
  enhanceCitationMarkers()
}

function onClick(event: MouseEvent): void {
  const target = (event.target as HTMLElement | null)?.closest<HTMLElement>('.citation-ref')
  if (!target) return
  const position = Number(target.dataset.citePosition)
  if (Number.isInteger(position) && position >= 0) emit('citation-click', position)
}

onMounted(() => void refreshRendered())
watch(
  () => props.content,
  () => void refreshRendered(),
)
watch(
  () => props.citationMap,
  () => void refreshRendered(),
  { deep: true },
)
</script>

<template>
  <div ref="root" class="mm-markdown" :class="{ 'is-compact': compact }" v-html="html" @click="onClick" />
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
  background: var(--mm-surface-subtle);
  color: var(--mm-text);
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
  background: var(--mm-surface-subtle);
  color: var(--mm-danger);
  padding: 1px 5px;
  border-radius: 4px;
}

.mm-markdown :deep(pre) {
  margin: 0.8em 0;
  padding: 12px 14px;
  background: var(--mm-surface-subtle);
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
  background: var(--mm-surface-subtle);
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
  color: var(--mm-text-secondary);
  background: var(--mm-surface-subtle);
  border: 1px dashed var(--mm-control-border);
  border-radius: 5px;
  padding: 1px 8px;
  margin: 2px 0;
}

.mm-markdown :deep(.mm-ext-image::before) {
  content: '🖼';
  font-size: 12px;
}

/* 数学公式：KaTeX 自己的排版；块级公式在气泡里横向滚动，不撑破布局。 */
.mm-markdown :deep(.katex) {
  /* KaTeX 的字形比中文小一号，放大到 1.3em 才和正文视觉等大 */
  font-size: 1.3em;
  line-height: 1.25;
  color: var(--mm-text);
}

.mm-markdown :deep(.katex-display) {
  margin: 0.8em 0;
  padding: 6px 0;
  font-size: 1.08em;
  overflow-x: auto;
  overflow-y: hidden;
}

.mm-markdown :deep(.katex-error) {
  color: var(--mm-danger);
  font-family: 'JetBrains Mono', 'SFMono-Regular', Consolas, monospace;
  font-size: 12.5px;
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

.mm-markdown :deep(.citation-ref) {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  margin: 0 1px;
  padding: 0 3px;
  border: 1px solid var(--mm-selected-border);
  border-radius: 4px;
  background: var(--mm-primary-soft);
  color: var(--mm-primary-active);
  font-size: 11px;
  font-weight: 600;
  line-height: 1.45;
  vertical-align: baseline;
  cursor: pointer;
  font-family: var(--mm-font-mono);
}

.mm-markdown :deep(.citation-ref:hover),
.mm-markdown :deep(.citation-ref:focus-visible) {
  background: var(--mm-primary);
  border-color: var(--mm-primary);
  color: var(--mm-surface);
}
</style>
