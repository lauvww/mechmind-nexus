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
  chapter_no: number
  sort_order: number
  status: 'draft' | 'published' | 'archived'
  /** 该知识点关联的知识内容条数（列表接口返回，详情接口可能缺省）。 */
  chunk_count?: number
  /** 教材分组（工程力学合并理力/材力时区分重复章号）。 */
  group_label: string
  created_at?: string | null
  updated_at?: string | null
}

export interface CourseDetail {
  course: Course
  knowledge_points: KnowledgePoint[]
}

/** 章节学习状态：没有进度记录就是 not_started（不落库）。 */
export type ChapterState = 'not_started' | 'in_progress' | 'completed'

export interface ChapterProgress {
  status: 'in_progress' | 'completed'
}

/** 章级知识点在学习中心目录里的形态：只含教学字段，不含编码/chunk 数/数据库 id 堆列。 */
export interface ChapterCard {
  kp_id: number
  title: string
  chapter_no: number
  /** 教材分组（工程力学理力/材力），空字符串表示没有分组。 */
  group_label: string
  status: ChapterState
  mastery: number | null
}

/** 继续学习的来源：续学 / 学习路径 / 薄弱复习 / 第一章 / 全部完成推荐复习。 */
export type ContinueKind = 'resume' | 'path' | 'weak' | 'first' | 'all_done'

export interface ContinueTarget {
  kind: ContinueKind
  kp_id: number
  title: string
  reason: string
}

export interface ReviewSuggestion {
  kp_id: number
  title: string
  chapter_no: number
  mastery: number
  attempts: number
}

export interface PrerequisiteReminder {
  kp_id: number
  course_name: string
  title: string
  status: ChapterState
}

export interface LearningOverview {
  course: Course
  summary: {
    total_chapters: number
    completed: number
    in_progress: number
    not_started: number
    progress_percent: number
    mastered: number
    weak: number
    has_mastery_records: boolean
  }
  chapters: ChapterCard[]
  mastery: MasteryRow[]
  suggestions: {
    continue: ContinueTarget | null
    review: ReviewSuggestion[]
    prerequisites: PrerequisiteReminder[]
  }
}

/** 章节正文的一条知识内容（不含书籍信息、chunk id 堆列）。 */
export interface ChapterSectionItem {
  title: string
  content: string
}

/** 章节正文分区摘要：总数 + 首屏若干条；剩余走分页接口。 */
export interface ChapterSectionSummary {
  total: number
  items: ChapterSectionItem[]
}

export interface ChapterSectionPage {
  section: string
  total: number
  offset: number
  limit: number
  items: Array<ChapterSectionItem & { index: number }>
}

export interface ChapterResourceItem {
  id: number
  title: string
  resource_type: string
  degraded: boolean
  scope: 'course' | 'chapter'
}

export interface ChapterQuizItem {
  id: number
  title: string
  question_count: number
  degraded: boolean
}

export interface ChapterNeighbor {
  id: number
  title: string
}

export interface ChapterDetail {
  course: Course
  chapter: {
    id: number
    title: string
    chapter_no: number
    group_label: string
    status: ChapterState
  }
  progress: ChapterProgress | null
  mastery: MasteryRow | null
  sections: Record<string, ChapterSectionSummary>
  section_labels: Record<string, string>
  section_order: string[]
  resources: ChapterResourceItem[]
  quizzes: ChapterQuizItem[]
  prerequisites: PrerequisiteReminder[]
  neighbors: { previous: ChapterNeighbor | null; next: ChapterNeighbor | null }
}

export interface Citation {
  index: number
  /** 服务端证据编号（如 E1）；用于把正文引用标记映射到真实引用。 */
  evidence_id?: string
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

/** 模型列表摘要（不包含完整 manifest 与 hotspots，详情接口按需加载）。 */
export type Asset3DSummary = Omit<Asset3D, 'manifest' | 'hotspots' | 'teaching_warnings'> & {
  manifest?: Record<string, unknown>
  hotspots?: Hotspot[]
}

export interface Asset3D {
  id: number
  course_uuid: string | null
  category_id: number | null
  /** 上传者；历史数据为 null */
  owner_id: number | null
  /** 服务端算好的权限：当前用户能否改/删这个模型 */
  can_edit: boolean
  name: string
  description?: string
  glb_path: string
  manifest: Record<string, unknown>
  hotspots: Hotspot[]
  status: 'draft' | 'published' | 'archived'
  /** 仅更新 Manifest 清理失效教学节点引用时返回的提示 */
  teaching_warnings?: Array<{
    link_id: number
    knowledge_point_id: number
    removed_focus_nodes: string[]
    removed_node_notes: string[]
  }>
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
  knowledge_point_index?: Record<string, unknown> | null
  knowledge_unit_index?: Record<string, unknown> | null
  semantic_segment_index?: Record<string, unknown> | null
  knowledge_engine?: Record<string, unknown> | null
}

export interface SearchHit {
  chunk_id: number
  kp_id: number | null
  kp_ids: number[]
  title: string
  text: string
  score: number
  fused_score?: number
  rerank_score?: number | null
  segment_id?: number | null
  segment_text?: string
  sources?: string[]
  channel_scores?: Record<string, number>
  channel_ranks?: Record<string, number>
  content_type: string
  course_uuid?: string
}

export interface AgentRun {
  id: number
  user_id: number
  user_name?: string
  user_email?: string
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
  key_env: string
  api_key_set: boolean
  api_key_masked: string
  model_standard: string
  model_pro: string
  priority: number
  input_price_per_mtok: number
  output_price_per_mtok: number
  is_enabled: boolean
  is_default: boolean
  created_at: string | null
}


// ---------------------------------------------------------------------------
// 知识点 ↔ 三维教学资源（多对多）
// ---------------------------------------------------------------------------

export type TeachingDisplayRole = 'primary' | 'supplementary' | 'reference'

export interface TeachingCapabilities {
  structure: boolean
  explode: boolean
  assembly: boolean
  motion: boolean
}

export interface TeachingResourceAsset {
  id: number
  name: string
  glb_path: string
  manifest: Record<string, unknown>
  hotspots: Hotspot[]
  status: 'draft' | 'published' | 'archived' | string
  category_id: number | null
  owner_id: number | null
  course_uuid: string | null
  can_edit: boolean
  updated_at: string | null
}

/** 查看器教学观察模式配置（由关联表映射，不写回 Manifest）。 */
export interface TeachingViewConfig {
  focusNodes?: string[]
  nodeNotes?: Record<string, string>
  learningNote?: string
  defaultView?: 'front' | 'side' | 'top' | 'iso' | null
}

/** 知识点关联的三维教学资源（教学配置在关联上，不改模型 Manifest）。 */
export interface TeachingResourceItem {
  id: number
  knowledge_point_id: number
  asset_id: number
  display_role: TeachingDisplayRole
  display_order: number
  focus_nodes: string[]
  node_notes: Record<string, string>
  learning_note: string
  created_by: number | null
  created_at: string | null
  updated_at: string | null
  asset: TeachingResourceAsset
  capabilities: TeachingCapabilities
  node_labels: Record<string, string>
  invalid_focus_nodes?: string[]
}

/** 知识点关联的虚拟实验（复用实验模块多对多关系）。 */
export interface TeachingExperimentItem {
  id: number
  experiment_id?: number
  name: string
  title?: string
  description?: string
  experiment_type?: string
  difficulty?: string
  goal?: string
  asset_id?: number
  asset_name?: string
  asset_status?: string
  learning_note?: string
  display_order?: number
  is_primary?: boolean
  status?: string
  published_at?: string | null
  [key: string]: unknown
}

export interface TeachingResourcesResponse {
  knowledge_point_id: number
  count: number
  can_manage: boolean
  resources: TeachingResourceItem[]
  experiments: TeachingExperimentItem[]
}

export interface AssetTeachingLink {
  id: number
  course_uuid: string
  course_name: string
  knowledge_point_id: number
  knowledge_point_title: string
  knowledge_point_code: string
  chapter_no: number
  display_role: TeachingDisplayRole
  display_order: number
  learning_note: string
  focus_nodes: string[]
  node_notes?: Record<string, string>
  can_manage: boolean
}

export interface AssetTeachingLinksResponse {
  asset_id: number
  asset_name: string
  count: number
  course_count: number
  knowledge_point_count: number
  role_counts: Record<string, number>
  links: AssetTeachingLink[]
}
