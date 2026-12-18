/** 机理智枢业务接口：知识库、学习助手、资源、路径、测评、3D、运行轨迹。 */
import { http, postSse, type SseEvent } from './http'
import type {
  AgentRun,
  Asset3D,
  Asset3DSummary,
  AssetCategory,
  IndexStatus,
  KnowledgeChunk,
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

/** 删除媒体文件；被资产引用时后端返回 409。 */
export async function deleteMedia(media_uuid: string): Promise<void> {
  await http.delete(`/media/${media_uuid}`)
}

export interface AssetModelUpload {
  glb_path: string
  size: number
}

/**
 * 上传三维模型 GLB 到 assets3d/models（教师/管理员）。
 * 返回相对 assets3d/models 的路径，直接写入 assets.glb_path；不走 /media。
 */
export async function uploadAssetModel(file: File, glbPath?: string): Promise<AssetModelUpload> {
  const data = new FormData()
  if (glbPath && glbPath.trim()) data.append('glb_path', glbPath.trim())
  data.append('file', file)
  const { data: result } = await http.post<AssetModelUpload>('/assets3d/models', data, {
    headers: { 'Content-Type': 'multipart/form-data' },
  })
  return result
}

export async function listAssetModels(): Promise<string[]> {
  const { data } = await http.get<{ models: string[] }>('/assets3d/models')
  return data.models
}

// ---------------------------------------------------------------------------
// 知识库
// ---------------------------------------------------------------------------

export type { IndexStatus, KnowledgeChunk, SearchHit } from './types'

export async function indexStatus(courseUuid: string): Promise<IndexStatus> {
  const { data } = await http.get<IndexStatus>('/knowledge/index/status', {
    params: { course_uuid: courseUuid },
  })
  return data
}

export async function rebuildIndex(courseUuid: string): Promise<Record<string, unknown>> {
  const { data } = await http.post('/knowledge/index', null, {
    params: { course_uuid: courseUuid },
  })
  return data
}

export async function listChunks(
  courseUuid: string,
  kpId?: number,
): Promise<KnowledgeChunk[]> {
  const { data } = await http.get<{ chunks: KnowledgeChunk[] }>(
    '/knowledge/chunks',
    { params: { course_uuid: courseUuid, kp_id: kpId } },
  )
  return data.chunks
}

export async function createChunks(payload: {
  course_uuid: string
  kp_ids: number[]
  title: string
  text: string
  content_type?: string
}): Promise<{ chunks: number; created: number; reused: number; items: KnowledgeChunk[] }> {
  const { data } = await http.post('/knowledge/chunks', payload)
  return data
}

export async function uploadChunks(form: FormData): Promise<{ chunks: number; created: number; reused: number }> {
  const { data } = await http.post('/knowledge/chunks/upload', form, {
    headers: { 'Content-Type': 'multipart/form-data' },
  })
  return data
}

export async function deleteChunk(chunkId: number): Promise<void> {
  await http.delete(`/knowledge/chunks/${chunkId}`)
}

export async function searchKnowledge(
  courseUuid: string,
  query: string,
  kpId?: number | null,
): Promise<{
  has_evidence: boolean
  evidence_status?: string
  usable?: boolean
  evidence_report?: Record<string, unknown>
  candidates: SearchHit[]
  citations: unknown[]
}> {
  const { data } = await http.get('/knowledge/search', {
    params: { course_uuid: courseUuid, q: query, kp_id: kpId ?? undefined },
  })
  return data
}

// ---------------------------------------------------------------------------
// 学习助手：学习情况 + 对话
// ---------------------------------------------------------------------------

export async function getLearningProfile(): Promise<Profile> {
  const { data } = await http.get<Profile>('/assistant/profile')
  return data
}

export async function askAssistantStream(
  question: string,
  onEvent: (event: SseEvent) => void,
  signal?: AbortSignal,
  context?: { course_uuid?: string; kp_id?: number },
): Promise<void> {
  await postSse(
    '/assistant/ask/stream',
    {
      question,
      course_uuid: context?.course_uuid,
      kp_id: context?.kp_id,
    },
    onEvent,
    signal,
  )
}

export async function assistantHistory(
  limit = 30,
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
  const { data } = await http.get('/assistant/history', { params: { limit } })
  return data.runs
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
  const { data } = await http.post('/resources/generate', payload)
  return data
}

export async function generateResourceStream(
  payload: { course_uuid: string; kp_id: number; resource_type: string; profile_hint?: string },
  onEvent: (event: SseEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  await postSse('/resources/generate/stream', payload, onEvent, signal)
}

export async function listResources(params: {
  course_uuid: string
  resource_type?: string
  status?: string
  kp_id?: number
}): Promise<Resource[]> {
  const { data } = await http.get<{ resources: Resource[] }>('/resources', { params })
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
  const { data } = await http.get<{ resources: Resource[]; total: number }>('/resources', { params })
  return { items: data.resources, total: data.total ?? data.resources.length }
}

export async function getResource(resourceId: number): Promise<Resource> {
  const { data } = await http.get<Resource>(`/resources/${resourceId}`)
  return data
}

export async function quizItems(resourceId: number): Promise<QuizItemView[]> {
  const { data } = await http.get<{ items: QuizItemView[] }>(
    `/resources/${resourceId}/quiz-items`,
  )
  return data.items
}

export async function reviewResource(
  resourceId: number,
  decision: 'approve' | 'reject',
  note: string,
): Promise<Resource> {
  const { data } = await http.post<Resource>(`/resources/${resourceId}/review`, {
    decision,
    note,
  })
  return data
}

export async function deleteResource(resourceId: number): Promise<void> {
  await http.delete(`/resources/${resourceId}`)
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
  const { data } = await http.post('/paths/generate', {
    course_uuid: courseUuid,
    goal,
  })
  return data
}

export async function currentPath(courseUuid?: string): Promise<{
  exists: boolean
  path: LearningPath | null
}> {
  const { data } = await http.get('/paths/current', {
    params: courseUuid ? { course_uuid: courseUuid } : undefined,
  })
  return data
}

export async function listPaths(courseUuid?: string): Promise<LearningPath[]> {
  const { data } = await http.get<{ paths: LearningPath[] }>('/paths', {
    params: courseUuid ? { course_uuid: courseUuid } : undefined,
  })
  return data.paths
}

export async function completeStep(stepId: number): Promise<Record<string, unknown>> {
  const { data } = await http.post(`/paths/steps/${stepId}/complete`)
  return data
}

// ---------------------------------------------------------------------------
// 测评
// ---------------------------------------------------------------------------

export async function submitAttempt(payload: {
  course_uuid: string
  resource_id?: number
  task_id?: number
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
  wrong_question_ids?: number[]
  final_score?: number
  submission?: Record<string, unknown>
  task?: Record<string, unknown>
}> {
  const { data } = await http.post('/assess/attempts', payload)
  return data
}

export async function getMastery(courseUuid?: string): Promise<MasteryRow[]> {
  const { data } = await http.get<{ mastery: MasteryRow[] }>('/assess/mastery', {
    params: courseUuid ? { course_uuid: courseUuid } : undefined,
  })
  return data.mastery
}

export async function getAttempt(attemptId: number): Promise<Record<string, any>> {
  const { data } = await http.get(`/assess/attempts/${attemptId}`)
  return data
}

export async function listAttempts(courseUuid?: string): Promise<Array<Record<string, unknown>>> {
  const { data } = await http.get('/assess/attempts', {
    params: courseUuid ? { course_uuid: courseUuid } : undefined,
  })
  return data.attempts
}

// ---------------------------------------------------------------------------
// 3D 资源
// ---------------------------------------------------------------------------

/** 3D 资源目录树（含没有资产的目录）。 */
export async function listAssetCategories(): Promise<AssetCategory[]> {
  const { data } = await http.get<{ categories: AssetCategory[] }>('/assets3d/categories')
  return data.categories
}

export async function listAssetSummaries(includeDrafts = false): Promise<Asset3DSummary[]> {
  const { data } = await http.get<{ assets: Asset3DSummary[] }>('/assets3d', {
    params: {
      ...(includeDrafts ? { include_drafts: true } : {}),
      summary: true,
    },
  })
  return data.assets
}

export async function getAsset(assetId: number): Promise<Asset3D> {
  const { data } = await http.get<Asset3D>(`/assets3d/${assetId}`)
  return data
}

export async function listAssets(courseUuid?: string, includeDrafts = false): Promise<Asset3D[]> {
  const { data } = await http.get<{ assets: Asset3D[] }>('/assets3d', {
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
  const { data } = await http.post<Asset3D>('/assets3d', payload)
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
  const { data } = await http.patch<Asset3D>(`/assets3d/${assetId}`, payload)
  return data
}

export async function deleteAsset(assetId: number): Promise<void> {
  await http.delete(`/assets3d/${assetId}`)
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
  const { data } = await http.get<{ runs: AgentRun[] }>('/runs', { params })
  return data.runs
}

export async function getRun(runId: number): Promise<AgentRun> {
  const { data } = await http.get<AgentRun>(`/runs/${runId}`)
  return data
}
