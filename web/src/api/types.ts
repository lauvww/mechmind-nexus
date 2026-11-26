/** 与后端 schema 对应的 TypeScript 类型定义（只保留前端用到的字段）。 */

export type Role = 'student' | 'teacher' | 'admin'

export interface User {
  id: number
  email: string
  username: string
  role: Role
  is_active: boolean
  avatar: string
  bio: string
  created_at: string | null
}

export interface Course {
  course_uuid: string
  title: string
  description: string
  cover: string
  status: 'draft' | 'published' | 'archived'
  owner_id: number | null
  created_at: string | null
  updated_at: string | null
}

export interface Chapter {
  id: number
  chapter_uuid: string
  title: string
  description: string
  order_index: number
  created_at: string | null
}

export interface KnowledgePoint {
  id: number
  course_uuid: string
  chapter_id: number | null
  chapter: string
  code: string
  parent_code: string | null
  title: string
  objectives: string[]
  difficulty: 'easy' | 'medium' | 'hard'
  keywords: string[]
  content: string
  order_index: number
  children?: KnowledgePoint[]
}

export interface ContentBlock {
  id: number
  course_uuid: string
  chapter_id: number | null
  block_type: 'markdown' | 'image' | 'asset3d' | 'quiz_ref'
  title: string
  payload: Record<string, unknown>
  order_index: number
  origin: string
  visible: boolean
}

export interface CourseDetail {
  course: Course
  chapters: Chapter[]
  knowledge_points: KnowledgePoint[]
  content_blocks: ContentBlock[]
}

export interface Citation {
  index: number
  chunk_id: number
  document_id: number
  kp_id: number | null
  title: string
  excerpt: string
  source_type?: string
  license?: string
  score?: number
  kp_title?: string
}

export interface TraceEvent {
  type: string
  agent_type?: string
  summary: string
  elapsed_ms: number
  at?: string
  data?: Record<string, unknown>
}

export interface Resource {
  id: number
  course_uuid: string
  kp_id: number | null
  owner_user_id: number
  resource_type: 'doc' | 'mindmap' | 'quiz' | 'reading' | 'animation'
  title: string
  content: Record<string, any>
  citations: Citation[]
  status: 'draft' | 'approved' | 'rejected'
  degraded: boolean
  validation_error: string | null
  reviewed_by: number | null
  review_note: string | null
  reviewed_at: string | null
  agent_run_id: number | null
  created_at: string | null
}

export interface QuizItemView {
  id: number
  kp_id: number | null
  question_type: 'single_choice' | 'multi_choice' | 'true_false' | 'short_answer'
  stem: string
  options: string[]
  difficulty: string
  answer: string | null
  explanation: string | null
}

export interface LearningPathStep {
  id: number
  order_index: number
  kp_id: number
  kp_code: string
  kp_title: string
  action: 'learn' | 'practice' | 'review' | 'assess'
  est_minutes: number
  resource_id: number | null
  status: 'pending' | 'completed'
  completed_at: string | null
  reason?: string
}

export interface LearningPath {
  id: number
  user_id: number
  course_uuid: string
  goal: string
  rationale: string
  status: 'active' | 'completed' | 'archived'
  degraded: boolean
  steps: LearningPathStep[]
  completed_steps: number
  total_steps: number
}

export interface Profile {
  exists: boolean
  dimensions: Record<string, string | string[]>
  confidence: Record<string, number>
  updated_by_agent?: string
  updated_at?: string | null
}

export interface MasteryRow {
  kp_id: number
  kp_code: string
  kp_title: string
  mastery: number
  attempts: number
  last_score: number
  updated_at: string | null
  weak: boolean
}

export interface AssetCategory {
  id: number
  parent_id: number | null
  name: string
  sort: number
  count: number
}

/** 3D 模型热点：绑定节点、展示文案与可选标注坐标。 */
export interface Hotspot {
  node?: string
  label?: string
  position?: number[]
}

export interface Asset3D {
  id: number
  course_uuid: string | null
  kp_id: number | null
  category_id: number | null
  /** 上传者；历史数据为 null */
  owner_id: number | null
  /** 服务端算好的权限：当前用户能否改/删这个模型 */
  can_edit: boolean
  name: string
  glb_path: string
  manifest: Record<string, unknown>
  hotspots: Hotspot[]
  status: 'draft' | 'published' | 'archived'
  created_at: string | null
  updated_at: string | null
}

export interface KnowledgeDocument {
  id: number
  course_uuid: string
  kp_id: number | null
  /** 所属知识点编码，如 "10-2"；未绑定时为空串 */
  kp_code?: string
  /** 所属知识点标题；未绑定时为空串 */
  kp_title?: string
  title: string
  source_type: string
  license: string
  filename: string
  chunk_count: number
  indexed_at: string | null
  char_count: number
}

/** 索引状态里每份资料只回摘要字段，不是完整 KnowledgeDocument。 */
export interface IndexedDocumentSummary {
  id: number
  title: string
  source_type: string
  license: string
  chunk_count: number
  indexed_at: string | null
}

export interface IndexStatus {
  course_uuid: string
  document_count: number
  chunk_count: number
  token_estimate: number
  documents: IndexedDocumentSummary[]
}

export interface SearchHit {
  chunk_id: number
  document_id: number
  kp_id: number | null
  title: string
  text: string
  score: number
  matched_terms: number
  significant_matched: number
}

export interface AgentRun {
  id: number
  user_id: number
  agent_type: string
  course_uuid: string | null
  status: string
  prompt_tokens: number
  completion_tokens: number
  cost_usd: number
  error: string | null
  started_at: string | null
  finished_at: string | null
  citation_count?: number
  trace_steps?: number
  input?: Record<string, unknown>
  output?: Record<string, unknown>
  citations?: Citation[]
  trace?: TraceEvent[]
}

export interface LLMProvider {
  id: number
  name: string
  base_url: string
  api_key_set: boolean
  api_key_masked: string
  model_fast: string
  model_standard: string
  model_pro: string
  embedding_model: string
  input_price_per_mtok: number
  output_price_per_mtok: number
  is_enabled: boolean
  is_default: boolean
  last_check_at: string | null
  last_check_ok: boolean | null
  last_check_error: string | null
  created_at: string | null
}
