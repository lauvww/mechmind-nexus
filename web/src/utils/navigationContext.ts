/** 统一前端上下文：课程、章节、模型、实验、任务之间的来源与返回目标。 */
import type { LocationQuery, LocationQueryRaw, RouteLocationRaw } from 'vue-router'

export type ContextSource =
  | 'chapter'
  | 'model'
  | 'catalog'
  | 'history'
  | 'task'
  | 'manage'
  | 'course'

export interface NavigationContext {
  from?: ContextSource
  courseUuid?: string
  kpId?: number
  assetId?: number
  experimentId?: number
  taskId?: number
  attemptId?: number
  preview?: boolean
  /** 模型探索的搜索词与分类 */
  q?: string
  category?: number
  /** 实验目录筛选（已编码的 query 字符串，仅允许固定字段） */
  filter?: string
}

const SOURCES: ContextSource[] = [
  'chapter',
  'model',
  'catalog',
  'history',
  'task',
  'manage',
  'course',
]
const COURSE_RE = /^[A-Za-z0-9_-]{1,80}$/
const CATALOG_FILTER_KEYS = [
  'course_uuid',
  'knowledge_point_id',
  'experiment_type',
  'difficulty',
  'keyword',
] as const
const REDIRECT_PREFIXES = ['/learn', '/studio', '/teach', '/system']

function rawString(value: unknown): string | undefined {
  if (Array.isArray(value)) return rawString(value[0])
  if (typeof value === 'string') return value
  if (typeof value === 'number') return String(value)
  return undefined
}

function positiveInt(value: unknown): number | undefined {
  const text = rawString(value)
  if (!text || !/^\d{1,12}$/.test(text)) return undefined
  const parsed = Number(text)
  return Number.isSafeInteger(parsed) && parsed > 0 ? parsed : undefined
}

export function readContext(query: LocationQuery | Record<string, unknown>): NavigationContext {
  const ctx: NavigationContext = {}
  const from = rawString(query.from) as ContextSource | undefined
  if (from && SOURCES.includes(from)) ctx.from = from
  const courseUuid = rawString(query.courseUuid)
  if (courseUuid && COURSE_RE.test(courseUuid)) ctx.courseUuid = courseUuid
  const kpId = positiveInt(query.kpId)
  if (kpId) ctx.kpId = kpId
  const assetId = positiveInt(query.assetId)
  if (assetId) ctx.assetId = assetId
  const experimentId = positiveInt(query.experimentId)
  if (experimentId) ctx.experimentId = experimentId
  const taskId = positiveInt(query.taskId)
  if (taskId) ctx.taskId = taskId
  const attemptId = positiveInt(query.attemptId)
  if (attemptId) ctx.attemptId = attemptId
  if (rawString(query.preview) === '1') ctx.preview = true
  const q = rawString(query.q)
  if (q) ctx.q = q.slice(0, 120)
  const category = positiveInt(query.category)
  if (category) ctx.category = category
  const filter = rawString(query.filter)
  if (filter) ctx.filter = normalizeCatalogFilter(filter)
  return ctx
}

/** 只保留实验目录允许的筛选字段，并重新编码，避免把任意 URL 透传进返回链接。 */
export function normalizeCatalogFilter(raw: string | Record<string, unknown> | undefined): string | undefined {
  if (!raw) return undefined
  const params = new URLSearchParams(typeof raw === 'string' ? raw.replace(/^\?/, '') : '')
  const out = new URLSearchParams()
  for (const key of CATALOG_FILTER_KEYS) {
    const value = params.get(key)?.trim()
    if (!value) continue
    if (key === 'knowledge_point_id') {
      const n = Number(value)
      if (!Number.isSafeInteger(n) || n <= 0) continue
    }
    if (value.length > 120) continue
    out.set(key, value)
  }
  const text = out.toString()
  return text || undefined
}

export function catalogQueryFromRoute(query: LocationQuery | Record<string, unknown>): Record<string, string> {
  const out: Record<string, string> = {}
  for (const key of CATALOG_FILTER_KEYS) {
    const value = rawString(query[key])?.trim()
    if (value) out[key] = value
  }
  return out
}

export function contextQuery(ctx: NavigationContext): Record<string, string> {
  const query: Record<string, string> = {}
  if (ctx.from && SOURCES.includes(ctx.from)) query.from = ctx.from
  if (ctx.courseUuid && COURSE_RE.test(ctx.courseUuid)) query.courseUuid = ctx.courseUuid
  if (ctx.kpId && ctx.kpId > 0) query.kpId = String(ctx.kpId)
  if (ctx.assetId && ctx.assetId > 0) query.assetId = String(ctx.assetId)
  if (ctx.experimentId && ctx.experimentId > 0) query.experimentId = String(ctx.experimentId)
  if (ctx.taskId && ctx.taskId > 0) query.taskId = String(ctx.taskId)
  if (ctx.attemptId && ctx.attemptId > 0) query.attemptId = String(ctx.attemptId)
  if (ctx.preview) query.preview = '1'
  if (ctx.q?.trim()) query.q = ctx.q.trim().slice(0, 120)
  if (ctx.category && ctx.category > 0) query.category = String(ctx.category)
  const filter = normalizeCatalogFilter(ctx.filter)
  if (filter) query.filter = filter
  return query
}

/** 合并上下文到已有 query（后者优先），用于 router.push/replace。 */
export function mergeContextQuery(
  base: Record<string, unknown> | LocationQueryRaw | undefined,
  ctx: NavigationContext,
): Record<string, string> {
  const out: Record<string, string> = {}
  for (const [key, value] of Object.entries(base ?? {})) {
    const text = rawString(value)
    if (text != null) out[key] = text
  }
  return { ...out, ...contextQuery(ctx) }
}

export function contextBackLabel(ctx: NavigationContext): string {
  switch (ctx.from) {
    case 'model':
      return '返回模型'
    case 'chapter':
      return '返回章节'
    case 'task':
      return '返回我的任务'
    case 'history':
      return '返回我的实验'
    case 'manage':
      return '返回实验管理'
    case 'catalog':
      return '返回实验目录'
    case 'course':
      return '返回课程'
    default:
      return '返回实验目录'
  }
}

/** 由上下文得到经过校验的返回路由；无合法上下文时回到所属模块入口。 */
export function contextBackRoute(ctx: NavigationContext, fallback?: RouteLocationRaw): RouteLocationRaw {
  if (ctx.from === 'model' && ctx.assetId) {
    return {
      name: 'studio-model',
      params: { assetId: String(ctx.assetId) },
      query: contextQuery({
        courseUuid: ctx.courseUuid,
        kpId: ctx.kpId,
        q: ctx.q,
        category: ctx.category,
      }),
    }
  }
  if (ctx.from === 'chapter' && ctx.courseUuid && ctx.kpId) {
    return {
      name: 'learn-chapter',
      params: { courseUuid: ctx.courseUuid, kpId: String(ctx.kpId) },
    }
  }
  if (ctx.from === 'task') return { name: 'learn-tasks' }
  if (ctx.from === 'history') return { name: 'studio-history' }
  if (ctx.from === 'manage') return { name: 'teach-experiments' }
  if (ctx.from === 'catalog') {
    const params = new URLSearchParams(ctx.filter ?? '')
    const query: Record<string, string> = {}
    for (const key of CATALOG_FILTER_KEYS) {
      const value = params.get(key)
      if (value) query[key] = value
    }
    return { name: 'studio-experiments', query }
  }
  if (ctx.from === 'course' && ctx.courseUuid) {
    return { name: 'learn-course', params: { courseUuid: ctx.courseUuid } }
  }
  return fallback ?? { name: 'studio-experiments' }
}

/** 登录回跳只接受同站新路由白名单。 */
export function safeRedirect(raw: unknown): string | null {
  const text = rawString(raw)
  if (!text || !text.startsWith('/') || text.startsWith('//') || text.includes('\\')) return null
  if (text.includes('#')) return null
  let url: URL
  try {
    url = new URL(text, 'https://mechmind.local')
  } catch {
    return null
  }
  if (url.origin !== 'https://mechmind.local') return null
  if (!REDIRECT_PREFIXES.some((prefix) => url.pathname === prefix || url.pathname.startsWith(`${prefix}/`))) {
    return null
  }
  return `${url.pathname}${url.search}`
}
