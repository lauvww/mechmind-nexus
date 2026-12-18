<script setup lang="ts">
/**
 * 思维导图渲染：嵌套树 → markmap SVG。
 *
 * 方案选择（实测数据见报告）：
 * - ECharts `tree`（TreeChart + SVGRenderer + Tooltip）：gzip ≈ 161KB；
 * - `markmap-lib` + `markmap-view`：gzip ≈ 254KB（markmap-lib 默认带 katex/prism/hljs
 *   插件，且内部用 `markdown-it({html:true})`，节点内容最终走 `.html()` 插入 DOM）；
 * - **`markmap-view` 单独使用 + 自建树**：gzip ≈ 39KB，且节点文本全部经过 `escapeHtml`
 *   后作为 `content` 传入，不存在「LLM 文本被当 HTML 执行」的路径。
 *
 * 因此这里选 markmap-view + 自建 IPureNode 树：体积极小、交互（缩放/拖拽/折叠）完整、
 * 且守住 `html:false` 的安全红线。markmap-lib 已从依赖中移除。
 */
import { nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { Markmap } from 'markmap-view'
import type { IPureNode } from 'markmap-common'
import type { MindmapNodeData } from '@/utils/resourceContent'

const props = defineProps<{
  title: string
  children: MindmapNodeData[]
  /** 容器高度（px），默认 420。 */
  height?: number
}>()

const svgRef = ref<SVGSVGElement | null>(null)
const wrapRef = ref<HTMLDivElement | null>(null)
const renderError = ref('')
/** 全屏状态：原生 Fullscreen API，Esc 退出，不需要额外关闭按钮 */
const isFullscreen = ref(false)
let markmap: Markmap | null = null

function escapeHtml(text: string): string {
  return text.replace(/[&<>"']/g, (ch) => {
    const map: Record<string, string> = {
      '&': '&amp;',
      '<': '&lt;',
      '>': '&gt;',
      '"': '&quot;',
      "'": '&#39;',
    }
    return map[ch]
  })
}

/** 单行摘要：把 note 压成一行，避免节点被撑成大段文字。 */
function oneLine(text: string, limit: number): string {
  const flat = text.replace(/\s+/g, ' ').trim()
  return flat.length > limit ? `${flat.slice(0, limit)}…` : flat
}

/** 节点备注去掉 Markdown 记号（`###`、`**`、`$$`、链接语法），只保留可读文字。 */
function plainNote(text: string): string {
  return text
    .replace(/!?\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/\$\$/g, '')
    .replace(/\$/g, '')
    .replace(/[#>*_`~|]/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
}

/**
 * 嵌套树 → markmap 的 `IPureNode`。
 *
 * `content` 是要插入 foreignObject 的 HTML：这里只拼我们自己生成的
 * `<span>` / `<div>`，所有来自数据的文本都先转义。
 */
function toPureNode(node: MindmapNodeData): IPureNode {
  const titleText = plainNote(node.title)
  const title = escapeHtml(oneLine(titleText, 46)) || '（无标题）'
  let rawNote = plainNote(node.note)
  // 兼容旧数据里 note 以同样标题开头的情况，去掉重复前缀再截断。
  if (titleText && rawNote.startsWith(titleText)) {
    rawNote = rawNote.slice(titleText.length).trim()
  }
  const note = rawNote ? oneLine(rawNote, 36) : ''
  const content = note
    ? `<div class="mm-map-title">${title}</div><div class="mm-map-note">${escapeHtml(note)}</div>`
    : `<div class="mm-map-title">${title}</div>`
  return {
    content,
    children: node.children.map(toPureNode),
  }
}

function buildTree(): IPureNode {
  return {
    content: `<div class="mm-map-root">${escapeHtml(oneLine(props.title, 60) || '思维导图')}</div>`,
    children: props.children.map(toPureNode),
  }
}

/**
 * 等布局完成后再 fit。
 *
 * markmap 的 `state.rect` 在 `requestAnimationFrame` 回调里才更新；在此前调用
 * `fit()` 会得到 `translate(NaN,NaN)`（浏览器控制台报 transform 非法）。
 * 这里逐帧重试，直到可视区域有效为止。
 */
function fitWhenReady(attempt = 0): void {
  if (!markmap || !svgRef.value) return
  const { x1, y1, x2, y2 } = markmap.state.rect
  const box = svgRef.value.getBoundingClientRect()
  const rectReady = x2 > x1 && y2 > y1
  const boxReady = box.width > 0 && box.height > 0
  if (rectReady && boxReady) {
    void markmap.fit()
    return
  }
  if (attempt < 40) {
    requestAnimationFrame(() => fitWhenReady(attempt + 1))
  }
}

async function render(): Promise<void> {
  renderError.value = ''
  await nextTick()
  if (!svgRef.value) return
  try {
    const root = buildTree()
    if (!markmap) {
      markmap = Markmap.create(
        svgRef.value,
        {
          // 关闭内置 autoFit：它在容器尚未布局时调用 fit()，会向 DOM 写入
          // `translate(NaN,NaN)`（控制台报 transform 非法）。改由 fitWhenReady 控制。
          autoFit: false,
          duration: 200,
          initialExpandLevel: 3,
          spacingHorizontal: 80,
          spacingVertical: 8,
          paddingX: 10,
          maxWidth: 300,
          nodeMinHeight: 24,
        },
        root,
      )
    } else {
      await markmap.setData(root)
    }
    fitWhenReady()
  } catch (error) {
    renderError.value = error instanceof Error ? error.message : String(error)
  }
}

onMounted(render)

watch(
  () => [props.title, props.children],
  () => {
    void render()
  },
  { deep: true },
)

/**
 * 全屏切换。
 *
 * 全屏后容器尺寸变了，必须重新 fit，否则导图仍停在旧的缩放比例上、只占左上角
 * 一小块。``fullscreenchange`` 在尺寸生效之后触发，比手动 setTimeout 可靠。
 */
async function toggleFullscreen(): Promise<void> {
  const target = wrapRef.value
  if (!target) return
  try {
    if (document.fullscreenElement) {
      await document.exitFullscreen()
    } else {
      await target.requestFullscreen()
    }
  } catch (error) {
    renderError.value = error instanceof Error ? error.message : String(error)
  }
}

function onFullscreenChange(): void {
  isFullscreen.value = document.fullscreenElement === wrapRef.value
  // 尺寸变化要等一帧才算完，此时 fit 才能读到新 rect
  requestAnimationFrame(() => fitWhenReady())
}

onMounted(() => document.addEventListener('fullscreenchange', onFullscreenChange))

onBeforeUnmount(() => {
  document.removeEventListener('fullscreenchange', onFullscreenChange)
  if (document.fullscreenElement === wrapRef.value) {
    void document.exitFullscreen().catch(() => undefined)
  }
  markmap?.destroy()
  markmap = null
})
</script>

<template>
  <div
    ref="wrapRef"
    class="mindmap"
    :class="{ 'is-fullscreen': isFullscreen }"
    :style="isFullscreen ? undefined : { height: `${height ?? 420}px` }"
  >
    <button
      type="button"
      class="fullscreen-btn"
      :title="isFullscreen ? '退出全屏（Esc）' : '全屏查看'"
      :aria-label="isFullscreen ? '退出全屏' : '全屏查看'"
      @click.stop="toggleFullscreen"
    >
      <el-icon v-if="isFullscreen"><Close /></el-icon>
      <el-icon v-else><FullScreen /></el-icon>
    </button>
    <svg ref="svgRef" class="mindmap-svg" />
    <el-alert
      v-if="renderError"
      type="error"
      :closable="false"
      show-icon
      title="思维导图渲染失败"
      :description="renderError"
    />
    <div v-if="!children.length && !renderError" class="mm-muted empty">导图为空</div>
  </div>
</template>

<style scoped>
.mindmap {
  position: relative;
  width: 100%;
  border: 1px solid var(--mm-border);
  border-radius: 8px;
  background: var(--mm-surface);
  overflow: hidden;
}

/* 全屏时撑满屏幕：高度由 :fullscreen 提供，内联 height 会被这里覆盖 */
.mindmap.is-fullscreen {
  height: 100vh;
  border: none;
  border-radius: 0;
  background: var(--mm-surface);
}

.mindmap.is-fullscreen .fullscreen-btn {
  top: 16px;
  right: 16px;
}

.fullscreen-btn {
  position: absolute;
  top: 8px;
  right: 8px;
  z-index: 2;
  width: 26px;
  height: 26px;
  padding: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  border: 1px solid var(--mm-border);
  border-radius: 6px;
  background: rgba(255, 255, 255, 0.9);
  color: var(--mm-muted);
  cursor: pointer;
  transition: 0.15s;
}

.fullscreen-btn:hover {
  color: var(--mm-primary);
  border-color: var(--mm-primary);
}

.mindmap-svg {
  width: 100%;
  height: 100%;
  display: block;
  cursor: grab;
}

.empty {
  position: absolute;
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 13px;
}

/* markmap 的节点内容在 foreignObject 里，scoped 样式用 :deep 穿透。 */
.mindmap :deep(.mm-map-root) {
  font-weight: 600;
  font-size: 14px;
  color: var(--mm-text);
  padding: 2px 4px;
}

.mindmap :deep(.mm-map-title) {
  font-size: 13px;
  line-height: 1.45;
  color: var(--mm-text);
}

.mindmap :deep(.mm-map-note) {
  font-size: 11px;
  line-height: 1.4;
  color: var(--mm-muted);
  margin-top: 2px;
}
</style>
