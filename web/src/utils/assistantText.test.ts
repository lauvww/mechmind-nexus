import { describe, expect, it } from 'vitest'
import { readableAssistantError, stripMetaNotice, summarizeCitations } from './assistantText'

describe('assistantText', () => {
  it('strips only leading meta notices and keeps real citation markers and body', () => {
    const raw = '说明：以下为通用专业知识讲解，非本课程资料，不输出引用编号。\n\n### 齿轮失效\n轮齿折断与齿面点蚀 [E1]。'
    const cleaned = stripMetaNotice(raw)
    expect(cleaned).not.toContain('通用专业知识讲解')
    expect(cleaned).toContain('轮齿折断与齿面点蚀 [E1]。')
    const normal = '说明：这是实验步骤。\n正文'
    expect(stripMetaNotice(normal)).toBe(normal)
  })

  it('builds citation map only from this turn citations and ignores unknown ids', () => {
    const raw = [
      { index: 1, evidence_id: 'E1', chunk_id: 11, title: '标题一', excerpt: '摘录一' },
      { index: 3, chunk_id: 12, title: '标题二', excerpt: '摘录二' },
      null,
      'bad',
    ]
    const summary = summarizeCitations(raw)
    expect(summary.citations.map((row) => row.index)).toEqual([1, 3])
    expect(summary.map['1']).toBe(0)
    expect(summary.map['3']).toBe(1)
    expect(summary.map['2']).toBeUndefined()
  })

  it('maps provider/SSE error details to user-facing message', () => {
    expect(readableAssistantError('LLM 供应商超时 MECHMIND_LLM_KEY_SIVAN')).toBe('服务暂时不可用，请稍后再试。')
    expect(readableAssistantError('登录状态已失效')).toBe('登录状态已失效')
  })
})
