/** 机理智枢业务接口：知识库、画像、资源、路径、辅导、测评、3D、运行轨迹。 */
import { http, postSse, type SseEvent } from './http'
import type {
  AgentRun,
  Asset3D,
  AssetCategory,
  IndexStatus,
  KnowledgeDocument,
  SearchHit,
  LearningPath,
  MasteryRow,
  Profile,
  Resource,
  QuizItemView,
  TraceEvent,
} from './types'

// ---------------------------------------------------------------------------
// 媒体（GLB / 图片等）
// ---------------------------------------------------------------------------

export interface MediaUpload {
  id: number
  media_uuid: string
  filename: string
  mime: string
  size: number
  url: string
}

/** 上传任意白名单类型文件，返回媒体记录（含可直接访问的 url）。 */
export async function uploadMedia(file: File): Promise<MediaUpload> {
  const data = new FormData()
  data.append('file', file)
  const { data: result } = await http.post<MediaUpload>('/media', data, {
    headers: { 'Content-Type': 'multipart/form-data' },
  })
  return result
}

// ---------------------------------------------------------------------------
// 知识库
// ---------------------------------------------------------------------------

export type { IndexStatus, SearchHit } from './types'

export async function indexStatus(courseUuid: string): Promise<IndexStatus> {
  const { data } = await http.get<IndexStatus>('/v1/mechmind/knowledge/index/status', {
    params: { course_uuid: courseUuid },
  })
  return data
}

export async function rebuildIndex(courseUuid: string): Promise<Record<string, unknown>> {
  const { data } = await http.post('/v1/mechmind/knowledge/index', null, {
    params: { course_uuid: courseUuid },
  })
  return data
}

export async function listDocuments(courseUuid: string): Promise<KnowledgeDocument[]> {
  const { data } = await http.get<{ documents: KnowledgeDocument[] }>(
    '/v1/mechmind/knowledge/documents',
    { params: { course_uuid: courseUuid } },
  )
  return data.documents
}

export async function createDocument(payload: {
  course_uuid: string
  kp_id?: number | null
  title: string
  license: string
  raw_text: string
  source_type?: string
  filename?: string
  auto_index?: boolean
}): Promise<KnowledgeDocument> {
  const { data } = await http.post<KnowledgeDocument>(
    '/v1/mechmind/knowledge/documents',
    payload,
  )
  return data
}

export async function uploadDocument(form: FormData): Promise<KnowledgeDocument> {
  const { data } = await http.post<KnowledgeDocument>(
    '/v1/mechmind/knowledge/documents/upload',
    form,
    { headers: { 'Content-Type': 'multipart/form-data' } },
  )
  return data
}

export async function listChunks(
  courseUuid: string,
  documentId?: number,
): Promise<Array<{ id: number; document_id: number; kp_id: number | null; chunk_index: number; tokens: number; text: string }>> {
  const { data } = await http.get('/v1/mechmind/knowledge/chunks', {
    params: { course_uuid: courseUuid, document_id: documentId },
  })
  return data.chunks
}

export async function deleteDocument(documentId: number): Promise<void> {
  await http.delete(`/v1/mechmind/knowledge/documents/${documentId}`)
}

export async function searchKnowledge(
  courseUuid: string,
  query: string,
): Promise<{ has_evidence: boolean; candidates: SearchHit[]; citations: unknown[] }> {
  const { data } = await http.get('/v1/mechmind/knowledge/search', {
    params: { course_uuid: courseUuid, q: query },
  })
  return data
}

// ---------------------------------------------------------------------------
// 画像
// ---------------------------------------------------------------------------

export async function chatProfile(message: string): Promise<{
  dimensions: Record<string, string | string[]>
  confidence: Record<string, number>
  reply: string
  degraded: boolean
  run_id: number
  trace: TraceEvent[]
}> {
  const { data } = await http.post('/v1/mechmind/profile/chat', { message })
  return data
}

export async function getProfile(): Promise<Profile> {
  const { data } = await http.get<Profile>('/v1/mechmind/profile')
  return data
}

export async function profileMessages(): Promise<
  Array<{ id: number; role: string; content: string; created_at: string | null }>
> {
  const { data } = await http.get('/v1/mechmind/profile/messages')
  return data.messages
}

// ---------------------------------------------------------------------------
// 资源
// ---------------------------------------------------------------------------

export async function generateResource(payload: {
  course_uuid: string
  kp_id: number
  resource_type: string
  profile_hint?: string
}): Promise<{
  resource?: Resource
  degraded?: boolean
  citations?: unknown[]
  refused?: boolean
  reason?: string
  run_id?: number
  trace?: TraceEvent[]
}> {
  const { data } = await http.post('/v1/mechmind/resources/generate', payload)
  return data
}

export async function generateResourceStream(
  payload: { course_uuid: string; kp_id: number; resource_type: string; profile_hint?: string },
  onEvent: (event: SseEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  await postSse('/v1/mechmind/resources/generate/stream', payload, onEvent, signal)
}

export async function listResources(params: {
  course_uuid: string
  resource_type?: string
  status?: string
  kp_id?: number
}): Promise<Resource[]> {
  const { data } = await http.get<{ resources: Resource[] }>('/v1/mechmind/resources', { params })
  return data.resources
}

/** 与列表同一接口，保留总数；页面用总数提示“共 N 份”，搜索范围仍是当前页。 */
export async function listResourcesWithTotal(params: {
  course_uuid: string
  resource_type?: string
  status?: string
  kp_id?: number
  limit?: number
}): Promise<{ items: Resource[]; total: number }> {
  const { data } = await http.get<{ resources: Resource[]; total: number }>('/v1/mechmind/resources', { params })
  return { items: data.resources, total: data.total ?? data.resources.length }
}

export async function getResource(resourceId: number): Promise<Resource> {
  const { data } = await http.get<Resource>(`/v1/mechmind/resources/${resourceId}`)
  return data
}

export async function quizItems(resourceId: number): Promise<QuizItemView[]> {
  const { data } = await http.get<{ items: QuizItemView[] }>(
    `/v1/mechmind/resources/${resourceId}/quiz-items`,
  )
  return data.items
}

export async function reviewResource(
  resourceId: number,
  decision: 'approve' | 'reject',
  note: string,
): Promise<Resource> {
  const { data } = await http.post<Resource>(`/v1/mechmind/resources/${resourceId}/review`, {
    decision,
    note,
  })
  return data
}

export async function deleteResource(resourceId: number): Promise<void> {
  await http.delete(`/v1/mechmind/resources/${resourceId}`)
}

// ---------------------------------------------------------------------------
// 路径
// ---------------------------------------------------------------------------

export async function generatePath(
  courseUuid: string,
  goal: string,
): Promise<{
  path_id?: number
  goal?: string
  rationale?: string
  degraded?: boolean
  steps?: Array<Record<string, unknown>>
  path?: null
  reason?: string
}> {
  const { data } = await http.post('/v1/mechmind/paths/generate', {
    course_uuid: courseUuid,
    goal,
  })
  return data
}

export async function currentPath(courseUuid?: string): Promise<{
  exists: boolean
  path: LearningPath | null
}> {
  const { data } = await http.get('/v1/mechmind/paths/current', {
    params: courseUuid ? { course_uuid: courseUuid } : undefined,
  })
  return data
}

export async function listPaths(courseUuid?: string): Promise<LearningPath[]> {
  const { data } = await http.get<{ paths: LearningPath[] }>('/v1/mechmind/paths', {
    params: courseUuid ? { course_uuid: courseUuid } : undefined,
  })
  return data.paths
}

export async function completeStep(stepId: number): Promise<Record<string, unknown>> {
  const { data } = await http.post(`/v1/mechmind/paths/steps/${stepId}/complete`)
  return data
}

// ---------------------------------------------------------------------------
// 辅导
// ---------------------------------------------------------------------------

export async function askTutorStream(
  payload: { course_uuid: string; question: string },
  onEvent: (event: SseEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  await postSse('/v1/mechmind/tutor/ask/stream', payload, onEvent, signal)
}

export async function tutorHistory(
  courseUuid?: string,
  limit = 20,
): Promise<
  Array<{
    id: number
    status: string
    question: string
    answer: string
    reasoning?: string
    citations?: unknown
    created_at: string | null
  }>
> {
  const { data } = await http.get('/v1/mechmind/tutor/history', {
    params: { ...(courseUuid ? { course_uuid: courseUuid } : {}), limit },
  })
  return data.runs
}

// ---------------------------------------------------------------------------
// 测评
// ---------------------------------------------------------------------------

export async function submitAttempt(payload: {
  course_uuid: string
  resource_id?: number
  answers: Array<{ quiz_item_id: number; answer: string }>
}): Promise<{
  attempt_id: number
  score: number
  total: number
  correct: number
  details: Array<Record<string, unknown>>
  mastery: Array<{ kp_id: number; before: number; after: number; attempts: number }>
  weak_knowledge_points: Array<{ kp_id: number; title: string }>
  degraded: boolean
}> {
  const { data } = await http.post('/v1/mechmind/assess/attempts', payload)
  return data
}

export async function getMastery(courseUuid?: string): Promise<MasteryRow[]> {
  const { data } = await http.get<{ mastery: MasteryRow[] }>('/v1/mechmind/assess/mastery', {
    params: courseUuid ? { course_uuid: courseUuid } : undefined,
  })
  return data.mastery
}

export async function getAttempt(attemptId: number): Promise<Record<string, any>> {
  const { data } = await http.get(`/v1/mechmind/assess/attempts/${attemptId}`)
  return data
}

export async function listAttempts(courseUuid?: string): Promise<Array<Record<string, unknown>>> {
  const { data } = await http.get('/v1/mechmind/assess/attempts', {
    params: courseUuid ? { course_uuid: courseUuid } : undefined,
  })
  return data.attempts
}

// ---------------------------------------------------------------------------
// 3D 资源
// ---------------------------------------------------------------------------

/** 3D 资源目录树（含没有资产的目录）。 */
export async function listAssetCategories(): Promise<AssetCategory[]> {
  const { data } = await http.get<{ categories: AssetCategory[] }>('/v1/mechmind/assets3d/categories')
  return data.categories
}

export async function listAssets(courseUuid?: string, includeDrafts = false): Promise<Asset3D[]> {
  const { data } = await http.get<{ assets: Asset3D[] }>('/v1/mechmind/assets3d', {
    params: {
      ...(courseUuid ? { course_uuid: courseUuid } : {}),
      ...(includeDrafts ? { include_drafts: true } : {}),
    },
  })
  return data.assets
}

export async function createAsset(payload: {
  course_uuid?: string | null
  category_id?: number | null
  kp_id?: number | null
  name: string
  glb_path?: string
  manifest?: Record<string, unknown>
  hotspots?: Array<Record<string, unknown>>
  status?: string
}): Promise<Asset3D> {
  const { data } = await http.post<Asset3D>('/v1/mechmind/assets3d', payload)
  return data
}

export async function updateAsset(
  assetId: number,
  payload: Partial<{
    category_id: number | null
    name: string
    glb_path: string
    manifest: Record<string, unknown>
    hotspots: Array<Record<string, unknown>>
    status: string
    kp_id: number | null
  }>,
): Promise<Asset3D> {
  const { data } = await http.patch<Asset3D>(`/v1/mechmind/assets3d/${assetId}`, payload)
  return data
}

export async function deleteAsset(assetId: number): Promise<void> {
  await http.delete(`/v1/mechmind/assets3d/${assetId}`)
}

// ---------------------------------------------------------------------------
// 运行轨迹
// ---------------------------------------------------------------------------

export async function listRuns(params?: {
  agent_type?: string
  status?: string
  course_uuid?: string
  scope?: 'self' | 'all'
  limit?: number
  offset?: number
}): Promise<AgentRun[]> {
  const { data } = await http.get<{ runs: AgentRun[] }>('/v1/mechmind/runs', { params })
  return data.runs
}

export async function getRun(runId: number): Promise<AgentRun> {
  const { data } = await http.get<AgentRun>(`/v1/mechmind/runs/${runId}`)
  return data
}
