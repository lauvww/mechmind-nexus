/** 助手文本与引用映射的纯函数：真实引用才产生点击序号，技术错误改成用户可理解提示。 */
import type { Citation } from '@/api/types'

export interface CitationSummary {
  citations: Citation[]
  map: Record<string, number>
}

/** 只接受服务端本次返回的 citations；编号与 evidence_id 都可作为正文标记键。 */
export function summarizeCitations(raw: unknown): CitationSummary {
  const list = Array.isArray(raw) ? raw : []
  const citations: Citation[] = []
  const map: Record<string, number> = {}
  list.forEach((item, position) => {
    if (!item || typeof item !== 'object') return
    const row = item as Partial<Citation>
    const numericIndex = Number(row.index)
    const index = Number.isFinite(numericIndex) && numericIndex > 0 ? numericIndex : position + 1
    const citation: Citation = {
      ...(row as Citation),
      index,
      chunk_id: Number(row.chunk_id ?? 0),
      kp_id: row.kp_id ?? null,
      title: String(row.title ?? ''),
      excerpt: String(row.excerpt ?? ''),
    }
    citations.push(citation)
    map[String(index)] = position
    const evidence = String(row.evidence_id ?? '')
    const digits = evidence.replace(/^[Ee]/, '')
    if (/^\d+$/.test(digits)) map[String(Number(digits))] = position
  })
  return { citations, map }
}

/** 去掉模型偶尔写在正文开头的“以下为通用讲解/资料范围”说明；不改写学科内容或真实引用标记。 */
export function stripMetaNotice(text: string): string {
  const lines = text.replace(/^\uFEFF/, '').split('\n')
  let removed = false
  while (lines.length) {
    const raw = lines[0].trim()
    if (!raw) {
      lines.shift()
      continue
    }
    const plain = raw.replace(/^>\s*/, '').replace(/[*_`]/g, '')
    const isMeta =
      /^(说明|注)[:：]/.test(plain) && /(通用|非本课程|课程资料|引用编号|资料范围|来源)/.test(plain)
    if (!isMeta) break
    lines.shift()
    removed = true
  }
  return removed ? lines.join('\n').replace(/^\s+/, '') : text
}

/** 不把供应商、检索、SSE 等实现细节直接展示给学生。 */
export function readableAssistantError(text: string): string {
  if (/LLM|模型|供应商|检索|索引|超时|timeout|network|fetch|token|evidence|SSE|API Key/i.test(text)) {
    return '服务暂时不可用，请稍后再试。'
  }
  return text
}
