/**
 * 长正文分段：把一段知识内容切成若干"原子块组"，交给 MarkdownView 分块渲染。
 *
 * 为什么需要：章级知识点的正文可能很长，一整块渲染既不好读，也会让首屏
 * 等待一次巨大的 HTML 字符串。分段只为**可读性**，因此：
 *
 * - **绝不截断**：任何内容都会完整出现，不做省略、不加"展开剩余"；
 * - **绝不拆开公式与表格**：``` 围栏代码块、$$...$$ 公式块、连续的表格行
 *   各自作为一个原子块整体迁移，不会被从中间切断；
 * - 标题不会孤零零留在段末：ATX 标题挂到它后面的第一个块上。
 */

/** 每段的目标字数（软上限：单个原子块超长时独占一段，不强行拆开）。 */
const SEGMENT_TARGET_CHARS = 1600

/** 把正文切成原子块（围栏代码 / $$ 公式 / 表格 / 段落，标题挂在下一块上）。 */
function atomicBlocks(text: string): string[] {
  const lines = text.split('\n')
  const blocks: string[] = []
  /** 等待挂到下一个块上的标题行 */
  let pendingHead: string[] = []
  /** 当前段落缓冲 */
  let buf: string[] = []
  let index = 0

  const push = (lines: string[]): void => {
    if (!lines.length) return
    blocks.push([...pendingHead, ...lines].join('\n'))
    pendingHead = []
  }

  const flushParagraph = (): void => {
    push(buf)
    buf = []
  }

  while (index < lines.length) {
    const line = lines[index]
    const trimmed = line.trim()

    if (!trimmed) {
      flushParagraph()
      index += 1
      continue
    }

    // ATX 标题：先收尾当前块，再把标题挂到后面的块上
    if (/^#{1,6}\s/.test(trimmed)) {
      flushParagraph()
      pendingHead.push(line)
      index += 1
      continue
    }

    // 围栏代码块：整体作为一个块
    if (/^(```|~~~)/.test(trimmed)) {
      flushParagraph()
      const fence = trimmed.slice(0, 3)
      const group = [line]
      index += 1
      while (index < lines.length && !lines[index].trim().startsWith(fence)) {
        group.push(lines[index])
        index += 1
      }
      if (index < lines.length) {
        group.push(lines[index])
        index += 1
      }
      blocks.push([...pendingHead, ...group].join('\n'))
      pendingHead = []
      continue
    }

    // $$ 公式块：只有“整行就是 $$”或“整行闭合成 $$...$$”才按公式块处理。
    // 行首 $$ 但行内还有后续文本（如 `$$x$$ 是未知量`）留在普通段落里，
    // 交给 markdown-it + katex 自行处理，避免把后续正文吞进一个公式块。
    if (trimmed === '$$' || /^\$\$.*\$\$$/.test(trimmed)) {
      flushParagraph()
      const group = [line]
      index += 1
      if (trimmed === '$$') {
        while (index < lines.length && lines[index].trim() !== '$$') {
          group.push(lines[index])
          index += 1
        }
        if (index < lines.length) {
          group.push(lines[index])
          index += 1
        }
      }
      blocks.push([...pendingHead, ...group].join('\n'))
      pendingHead = []
      continue
    }

    // 表格：连续的 | 行是一个整体
    if (trimmed.startsWith('|')) {
      flushParagraph()
      const group: string[] = []
      while (index < lines.length && lines[index].trim().startsWith('|')) {
        group.push(lines[index])
        index += 1
      }
      blocks.push([...pendingHead, ...group].join('\n'))
      pendingHead = []
      continue
    }

    buf.push(line)
    index += 1
  }

  flushParagraph()
  push(pendingHead)
  return blocks
}

/**
 * 把正文分段。返回的每一段都是合法 Markdown，按顺序渲染即得到完整原文。
 * 空内容返回空数组（调用方据此显示空态，而不是渲染一个空块）。
 */
export function splitContentSegments(content: string | null | undefined): string[] {
  const text = (content ?? '').replace(/\r\n/g, '\n')
  if (!text.trim()) return []

  const segments: string[] = []
  let current: string[] = []
  let currentLength = 0

  for (const block of atomicBlocks(text)) {
    const cost = block.length + 2
    if (current.length && currentLength + cost > SEGMENT_TARGET_CHARS) {
      segments.push(current.join('\n\n'))
      current = []
      currentLength = 0
    }
    current.push(block)
    currentLength += cost
  }
  if (current.length) segments.push(current.join('\n\n'))
  return segments
}
