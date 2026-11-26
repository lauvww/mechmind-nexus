/**
 * 五类资源 content 的类型与归一化。
 *
 * 后端结构由 `server/app/services/validators.py` 定义；前端解析时一律做缺省补全，
 * 避免降级模板 / 历史数据少一个字段就整张卡片白屏。
 */

export type MindmapNodeData = {
  title: string
  note: string
  children: MindmapNodeData[]
}

export type DocContent = {
  title: string
  summary: string
  sections: Array<{ heading: string; body: string }>
}

export type MindmapContent = {
  title: string
  children: MindmapNodeData[]
}

export type QuizQuestionType = 'single_choice' | 'multi_choice' | 'true_false' | 'short_answer'

export type QuizQuestionContent = {
  stem: string
  question_type: QuizQuestionType
  options: string[]
  answer: string
  explanation: string
  difficulty: string
  rubric: string[]
}

export type QuizContent = {
  title: string
  instructions: string
  questions: QuizQuestionContent[]
}

export type ReadingItemData = {
  title: string
  url: string
  why: string
  source: string
}

export type ReadingContent = {
  title: string
  items: ReadingItemData[]
}

export type AnimationSceneData = {
  title: string
  description: string
  duration_seconds: number
  narration: string
}

export type AnimationContent = {
  title: string
  scenes: AnimationSceneData[]
}

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' ? (value as Record<string, unknown>) : {}
}

function asString(value: unknown): string {
  return value === null || value === undefined ? '' : String(value)
}

function asNumber(value: unknown, fallback: number): number {
  const parsed = Number(value)
  return Number.isFinite(parsed) ? parsed : fallback
}

function asArray(value: unknown): unknown[] {
  return Array.isArray(value) ? value : []
}

function asStringArray(value: unknown): string[] {
  return asArray(value)
    .map((item) => asString(item).trim())
    .filter(Boolean)
}

export function normalizeDoc(raw: unknown): DocContent {
  const data = asRecord(raw)
  return {
    title: asString(data.title),
    summary: asString(data.summary),
    sections: asArray(data.sections).map((item) => {
      const section = asRecord(item)
      return { heading: asString(section.heading), body: asString(section.body) }
    }),
  }
}

export function normalizeMindmap(raw: unknown): MindmapContent {
  const data = asRecord(raw)
  const walk = (value: unknown, depth = 0): MindmapNodeData[] => {
    if (depth > 8) return []
    return asArray(value).map((item) => {
      const node = asRecord(item)
      return {
        title: asString(node.title),
        note: asString(node.note),
        children: walk(node.children, depth + 1),
      }
    })
  }
  return { title: asString(data.title), children: walk(data.children) }
}

const QUESTION_TYPES: QuizQuestionType[] = [
  'single_choice',
  'multi_choice',
  'true_false',
  'short_answer',
]

export function normalizeQuiz(raw: unknown): QuizContent {
  const data = asRecord(raw)
  return {
    title: asString(data.title),
    instructions: asString(data.instructions),
    questions: asArray(data.questions).map((item) => {
      const question = asRecord(item)
      const rawType = asString(question.question_type) as QuizQuestionType
      return {
        stem: asString(question.stem),
        question_type: QUESTION_TYPES.includes(rawType) ? rawType : 'single_choice',
        options: asStringArray(question.options),
        answer: asString(question.answer),
        explanation: asString(question.explanation),
        difficulty: asString(question.difficulty) || 'medium',
        rubric: asStringArray(question.rubric),
      }
    }),
  }
}

export function normalizeReading(raw: unknown): ReadingContent {
  const data = asRecord(raw)
  return {
    title: asString(data.title),
    items: asArray(data.items).map((item) => {
      const entry = asRecord(item)
      return {
        title: asString(entry.title),
        url: asString(entry.url),
        why: asString(entry.why),
        source: asString(entry.source),
      }
    }),
  }
}

export function normalizeAnimation(raw: unknown): AnimationContent {
  const data = asRecord(raw)
  return {
    title: asString(data.title),
    scenes: asArray(data.scenes).map((item) => {
      const scene = asRecord(item)
      return {
        title: asString(scene.title),
        description: asString(scene.description),
        duration_seconds: Math.max(1, Math.round(asNumber(scene.duration_seconds, 5))),
        narration: asString(scene.narration),
      }
    }),
  }
}

/** 只允许 http/https 外链，防止 `javascript:` 之类的伪协议。 */
export function safeExternalUrl(value: string): string {
  const url = value.trim()
  return /^https?:\/\//i.test(url) ? url : ''
}

/** content.notice 是降级模板附加的说明，可安全展示。 */
export function contentNotice(raw: unknown): string {
  return asString(asRecord(raw).notice)
}
