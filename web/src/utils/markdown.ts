/**
 * Markdown 渲染器（共享单例）。
 *
 * 安全红线：`html: false` —— LLM / OCR 文本里的一切标签都按纯文本转义，
 * 绝不当 HTML 执行。外链统一 `target="_blank" rel="noopener noreferrer"`。
 *
 * 数学文本 `$$...$$`：**行内与块级两种形式都用 KaTeX 真实渲染**。语料里
 * `$$` 绝大多数是行内（「载荷 $$F_n$$ ，应修正」），只处理块级会漏掉大半。
 * 单个 `$...$` 保持原文等宽——语料里的单 `$` 大量是美元金额（`$300`）和
 * OCR 残片（`$S-$`），渲染成公式会得出错误结果。
 * 自定义规则同时承担「不让 `_`、`\`、`*` 被 Markdown 语法吃掉」的职责。
 *
 * 单独抽成 `.ts` 是为了能在 Node 里直接跑安全回归测试（见报告）。
 */
import MarkdownIt, {
  type MarkdownIt as MarkdownItInstance,
  type RendererRule,
  type Token,
} from 'markdown-it'
import hljs from 'highlight.js/lib/core'
import javascript from 'highlight.js/lib/languages/javascript'
import typescript from 'highlight.js/lib/languages/typescript'
import python from 'highlight.js/lib/languages/python'
import bash from 'highlight.js/lib/languages/bash'
import json from 'highlight.js/lib/languages/json'
import xml from 'highlight.js/lib/languages/xml'
import css from 'highlight.js/lib/languages/css'
import sql from 'highlight.js/lib/languages/sql'
import cpp from 'highlight.js/lib/languages/cpp'
import java from 'highlight.js/lib/languages/java'
import 'highlight.js/styles/github.css'
import katex from 'katex'
import 'katex/dist/katex.min.css'

hljs.registerLanguage('javascript', javascript)
hljs.registerLanguage('js', javascript)
hljs.registerLanguage('typescript', typescript)
hljs.registerLanguage('ts', typescript)
hljs.registerLanguage('python', python)
hljs.registerLanguage('py', python)
hljs.registerLanguage('bash', bash)
hljs.registerLanguage('sh', bash)
hljs.registerLanguage('shell', bash)
hljs.registerLanguage('json', json)
hljs.registerLanguage('xml', xml)
hljs.registerLanguage('html', xml)
hljs.registerLanguage('css', css)
hljs.registerLanguage('sql', sql)
hljs.registerLanguage('cpp', cpp)
hljs.registerLanguage('c', cpp)
hljs.registerLanguage('java', java)

function escapeHtml(text: string): string {
  return text.replace(/[&<>"]/g, (ch) => {
    const map: Record<string, string> = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }
    return map[ch]
  })
}

/** 数学文本规则：只包裹、不解析，内容全部 HTML 转义。 */
function mathPlugin(md: MarkdownItInstance): void {
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const inline = (state: any, silent: boolean): boolean => {
    const start: number = state.pos
    if (state.src.charCodeAt(start) !== 0x24 /* $ */) return false
    const double = state.src.charCodeAt(start + 1) === 0x24
    const open = double ? 2 : 1
    if (!double && /\s/.test(state.src[start + 1] ?? '')) return false
    let pos = start + open
    let end = -1
    while (pos < state.posMax) {
      const ch = state.src[pos]
      if (ch === '\\') {
        pos += 2
        continue
      }
      if (ch === '$') {
        if (double && state.src[pos + 1] !== '$') {
          pos += 1
          continue
        }
        end = pos
        break
      }
      pos += 1
    }
    if (end < 0) return false
    const content = state.src.slice(start + open, end)
    if (!content.trim()) return false
    if (silent) return true
    const token = state.push('mm_math', 'span', 0)
    token.content = content
    token.markup = double ? '$$' : '$'
    state.pos = end + open
    return true
  }

  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const block = (state: any, startLine: number, endLine: number, silent: boolean): boolean => {
    const start: number = state.bMarks[startLine] + state.tShift[startLine]
    const max: number = state.eMarks[startLine]
    const first = state.src.slice(start, max).trim()
    if (!first.startsWith('$$')) return false

    let body = ''
    let nextLine = startLine + 1
    if (first.length > 2 && first.endsWith('$$')) {
      body = first.slice(2, -2)
    } else {
      const parts: string[] = []
      const rest = first.slice(2)
      if (rest.trim()) parts.push(rest)
      let line = startLine + 1
      let closed = false
      while (line < endLine) {
        const lineStart: number = state.bMarks[line] + state.tShift[line]
        const lineEnd: number = state.eMarks[line]
        const text: string = state.src.slice(lineStart, lineEnd)
        if (text.trim().endsWith('$$')) {
          const before = text.slice(0, text.lastIndexOf('$$'))
          if (before.trim()) parts.push(before)
          closed = true
          line += 1
          break
        }
        parts.push(text)
        line += 1
      }
      if (!closed) return false
      body = parts.join('\n')
      nextLine = line
    }
    if (!body.trim()) return false
    if (silent) return true
    const token = state.push('mm_math_block', 'div', 0)
    token.block = true
    token.content = body
    state.line = nextLine
    return true
  }

  md.inline.ruler.before('escape', 'mm_math_inline', inline)
  md.block.ruler.before('fence', 'mm_math_block', block)

  /**
   * 行内数学文本。
   *
   * `$$...$$`（行内形式，如「载荷 $$F_n$$ ，应修正」）用 KaTeX 渲染；
   * 单个 `$...$` 保持原文等宽——语料里的单 `$` 大量是美元金额（`$300`）
   * 和 OCR 残片（`$S-$`），渲染成公式会得出错误结果。
   *
   * `displayMode: false`：行内公式跟随文字基线，不独占一行。
   */
  md.renderer.rules.mm_math = (tokens, idx): string => {
    const token = tokens[idx]
    if (token.markup === '$$') {
      try {
        const rendered = katex.renderToString(token.content, {
          displayMode: false,
          throwOnError: false,
          strict: false,
          output: 'html',
          trust: false,
        })
        return `<span class="mm-math mm-math-inline">${rendered}</span>`
      } catch {
        /* 解析失败退回原文 */
      }
    }
    const cls = token.markup === '$$' ? 'mm-math mm-math-inline-block' : 'mm-math'
    return `<span class="${cls}">${escapeHtml(token.content)}</span>`
  }

  /**
   * 块级 `$$...$$` 用 KaTeX 渲染。
   *
   * `throwOnError: false` + `output: 'html'`：语料里有 OCR 认错的公式
   * （`\\begin{cases}` 里的 `\\` 断行、认错的希腊字母），KaTeX 解析失败时
   * 不抛异常，而是把原文按纯文本退回——宁可显示原文，不要让整页渲染崩掉。
   */
  md.renderer.rules.mm_math_block = (tokens, idx): string => {
    const source = tokens[idx].content
    try {
      const rendered = katex.renderToString(source, {
        displayMode: true,
        throwOnError: false,
        strict: false,
        output: 'html',
        trust: false,
      })
      return `<div class="mm-math mm-math-block">${rendered}</div>\n`
    } catch {
      return `<div class="mm-math mm-math-block">${escapeHtml(source)}</div>\n`
    }
  }
}

export const markdown: MarkdownItInstance = new MarkdownIt({
  html: false,
  linkify: true,
  breaks: true,
  typographer: false,
  highlight(code: string, lang: string): string {
    const language = lang && hljs.getLanguage(lang) ? lang : ''
    if (language) {
      try {
        const result = hljs.highlight(code, { language, ignoreIllegals: true })
        return `<pre class="hljs"><code class="language-${escapeHtml(language)}">${result.value}</code></pre>`
      } catch {
        /* 高亮失败时退回纯文本 */
      }
    }
    return `<pre class="hljs"><code>${escapeHtml(code)}</code></pre>`
  },
})

markdown.use(mathPlugin)

/** 外链统一新窗口打开；站内相对链接保持当前窗口。 */
const defaultLinkOpen: RendererRule =
  markdown.renderer.rules.link_open ??
  ((tokens: Token[], idx: number, options, _env, self) => self.renderToken(tokens, idx, options))
markdown.renderer.rules.link_open = (tokens, idx, options, env, self) => {
  const token = tokens[idx]
  const href = String(token.attrGet('href') ?? '')
  if (/^https?:\/\//i.test(href)) {
    token.attrSet('target', '_blank')
    token.attrSet('rel', 'noopener noreferrer')
  }
  return defaultLinkOpen(tokens, idx, options, env, self)
}

/**
 * 远程图片不自动加载。
 *
 * 知识库里的 OCR Markdown 常带第三方图床链接（如 `oss.muzing.top`）：演示机
 * 离线时会挂一片破图、并在控制台刷 `ERR_NAME_NOT_RESOLVED`。这里把它渲染成
 * 明确标注的外链入口，由用户决定是否打开，同时避免向第三方泄露演示环境 IP。
 */
markdown.renderer.rules.image = (tokens, idx): string => {
  const token = tokens[idx]
  const src = String(token.attrGet('src') ?? '')
  const alt = token.content || '图片'
  const title = token.attrGet('title')
  const label = `图片：${alt}${title ? `（${String(title)}）` : ''}`
  if (/^https?:\/\//i.test(src)) {
    return `<a class="mm-ext-image" href="${escapeHtml(src)}" target="_blank" rel="noopener noreferrer">${escapeHtml(label)}</a>`
  }
  return `<span class="mm-ext-image">${escapeHtml(label)}</span>`
}

/** 表格外层包一层横向滚动容器，避免宽表撑破气泡。 */
const defaultTableOpen: RendererRule =
  markdown.renderer.rules.table_open ??
  ((tokens: Token[], idx: number, options, _env, self) => self.renderToken(tokens, idx, options))
markdown.renderer.rules.table_open = (tokens, idx, options, env, self) =>
  `<div class="mm-table-wrap">${defaultTableOpen(tokens, idx, options, env, self)}`
const defaultTableClose: RendererRule =
  markdown.renderer.rules.table_close ??
  ((tokens: Token[], idx: number, options, _env, self) => self.renderToken(tokens, idx, options))
markdown.renderer.rules.table_close = (tokens, idx, options, env, self) =>
  `${defaultTableClose(tokens, idx, options, env, self)}</div>`

export function renderMarkdown(content: string | null | undefined): string {
  return markdown.render(content ?? '')
}
