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
  name: string
  category: string
  description: string
  sort_order: number
  status: 'draft' | 'published' | 'archived'
  owner_id: number | null
  created_at: string | null
  updated_at: string | null
}

/** 章级知识点：课程直接包含它，没有独立的章节层与父子层级。 */
export interface KnowledgePoint {
  id: number
  course_id: number
  code: string
  title: string
  description: string
  chapter_no: number
  sort_order: number
  status: 'draft' | 'published' | 'archived'
  /** 该知识点关联的知识内容条数（列表接口返回，详情接口可能缺省）。 */
  chunk_count?: number
  created_at?: string | null
  updated_at?: string | null
}

export interface ContentBlock {
  id: number
  course_uuid: string
  kp_id: number | null
  block_type: 'markdown'
  title: string
  payload: Record<string, unknown>
  order_index: number
  origin: string
  visible: boolean
}

export interface CourseDetail {
  course: Course
  knowledge_points: KnowledgePoint[]
  content_blocks: ContentBlock[]
}

export interface Citation {
  index: number
  chunk_id: number
  kp_id: number | null
  /** 一段知识内容可关联多个知识点（含跨课程的辅助资料）。 */
  kp_ids?: number[]
  title: string
  excerpt: string
  content_type?: 'text' | 'formula' | 'example' | 'reference'
  course_uuid?: string
  course_title?: string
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

/** 规范知识内容（知识库唯一正文单位；不保存书名/来源/文件名）。 */
export interface KnowledgeChunk {
  id: number
  title: string
  content: string
  content_type: 'text' | 'formula' | 'example' | 'reference'
  quality_status: 'pending' | 'approved' | 'rejected'
  status: 'draft' | 'published' | 'archived'
  token_count: number
  char_count: number
  kp_ids: number[]
  points?: Array<{
    kp_id: number
    code: string
    title: string
    relation_type: 'core' | 'supplementary' | 'reference'
    review_status: string
  }>
  created_at?: string | null
  updated_at?: string | null
}

/** 索引状态（课程维度）。 */
export interface IndexStatus {
  course_uuid: string
  chunk_count: number
  token_estimate: number
  by_type?: Record<string, number>
  points: Array<{
    kp_id: number
    code: string
    title: string
    chapter_no: number
    chunk_count: number
  }>
  bm25_index?: Record<string, unknown> | null
  embedding_index?: Record<string, unknown> | null
}

export interface SearchHit {
  chunk_id: number
  kp_id: number | null
  kp_ids: number[]
  title: string
  text: string
  score: number
  matched_terms: number
  significant_matched: number
  content_type: string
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
