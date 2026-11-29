/**
 * Markdown 渲染器（共享单例）。
 *
 * 知识库正文来自离线转换的 Markdown / 纯文本，可能带 MinerU 抽出的 `<table>`
 * 等结构标签。渲染分两步，既不丢表格，也不把用户文本当可信 HTML 执行：
 *
 * 1. Markdown 打开 `html: true`，让这些结构标签进入渲染结果；
 * 2. 输出再过一遍 DOMPurify 白名单/黑名单，剥掉 script / iframe / img 等危险
 *    或会外联的节点。外链仍统一 `target="_blank" rel="noopener noreferrer"`。
 *
 * 数学公式走标准 `@mdit/plugin-katex`：`$...$` 行内、`$$...$$` 块级，
 * 解析与渲染完全交给插件和 KaTeX，不再维护自定义的美元符扫描器。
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
import { katex } from '@mdit/plugin-katex'
import 'katex/dist/katex.min.css'
import DOMPurify from 'dompurify'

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

/**
 * DOMPurify 配置：目标是「保留知识库里的表格与排版，禁掉一切会执行或外联的节点」。
 *
 * - `ADD_TAGS/ATTR`：显式放行 MinerU 常输出的表格结构与 colspan 等属性；
 * - `FORBID_TAGS`：禁掉 script / iframe / form / img 等。img 一并禁掉是为了延续
 *   「远程图片不自动加载」的既有策略（下方 image 规则已把远程图渲染成链接）。
 */
const SANITIZE_CONFIG = {
  ADD_TAGS: ['table', 'thead', 'tbody', 'tfoot', 'tr', 'td', 'th', 'caption', 'col', 'colgroup'],
  ADD_ATTR: ['colspan', 'rowspan', 'align', 'valign', 'width', 'height'],
  FORBID_TAGS: [
    'style',
    'script',
    'iframe',
    'object',
    'embed',
    'form',
    'input',
    'button',
    'select',
    'textarea',
    'option',
    'link',
    'meta',
    'base',
    'img',
    'image',
    'audio',
    'video',
    'source',
    'track',
  ],
  FORBID_ATTR: ['srcdoc', 'formaction', 'xlink:href'],
}

function escapeHtml(text: string): string {
  return text.replace(/[&<>"]/g, (ch) => {
    const map: Record<string, string> = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }
    return map[ch]
  })
}

export const markdown: MarkdownItInstance = new MarkdownIt({
  html: true,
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

markdown.use(katex, {
  delimiters: 'dollars',
  throwOnError: false,
  strict: false,
  trust: false,
  output: 'html',
})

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
  return DOMPurify.sanitize(markdown.render(content ?? ''), SANITIZE_CONFIG)
}
