/** 虚拟实验中心接口与配置类型。 */
import { http } from './http'

export type ExperimentType = 'kinematics' | 'transmission' | 'assembly' | 'engineering_parameter'

export interface ExperimentParameterConfig {
  key: string
  label: string
  unit: string
  type: 'number'
  min: number
  max: number
  step: number
  default: number
  binding: string
}

export interface ExperimentOutputConfig {
  key: string
  label: string
  unit: string
  source: string
  body?: string
  point?: string
  node?: string
}

export interface ExperimentQuestion {
  key: string
  prompt: string
  type: 'number' | 'choice' | 'text'
  options?: string[]
  expected?: number | string
  tolerance?: number
  unit?: string
  points?: number
}

export interface ExperimentConfig {
  version: number
  experiment_type: ExperimentType
  asset_id?: number
  difficulty?: 'basic' | 'intermediate' | 'advanced'
  model_binding: {
    motion_system: 'kinematics' | 'motions' | 'none'
    driver_node?: string | null
    output_nodes?: string[]
    geometry_adapter?: 'crank_slider' | null
  }
  parameters: ExperimentParameterConfig[]
  outputs: ExperimentOutputConfig[]
  sampling?: { angle_step: number; full_cycle: boolean }
  guide: { goal: string; principle?: string; steps?: string[]; instructions?: string[] }
  questions: { prediction?: ExperimentQuestion[]; analysis?: ExperimentQuestion[] }
  evaluation?: {
    criteria: Array<{ key: string; label: string; weight: number; description?: string }>
  }
}

export interface ExperimentKnowledgePoint {
  id: number
  title: string
  code: string
  chapter_no: number
  course_id: number
  course_uuid: string
  course_name: string
  is_primary: boolean
}

export interface ExperimentAsset {
  id: number | null
  name: string
  glb_path: string
  manifest: Record<string, any>
  dimensions_mm?: number[] | null
  status: string
}

export interface ExperimentAttemptBrief {
  id: number
  experiment_id?: number
  experiment_title?: string
  experiment_version: number
  teaching_task_id: number | null
  status: 'in_progress' | 'submitted'
  score: number | null
  teacher_score: number | null
  teacher_feedback?: string
  started_at?: string | null
  submitted_at?: string | null
  updated_at?: string
}

export interface ExperimentPayload {
  id: number
  asset_id: number
  asset_name: string
  asset_glb_path: string
  asset_status: string
  title: string
  description: string
  experiment_type: ExperimentType
  difficulty: string
  difficulty_label: string
  config_version: number
  status: 'draft' | 'published' | 'offline'
  created_by: number | null
  creator_name: string
  can_edit: boolean
  knowledge_points: ExperimentKnowledgePoint[]
  created_at: string | null
  updated_at: string | null
  published_at: string | null
  goal: string
  motion_system: string
  parameter_count: number
  output_count: number
  attempt_count?: number
  submitted_count?: number
  my_latest_attempt?: ExperimentAttemptBrief | null
  config_json?: ExperimentConfig
  config?: ExperimentConfig
  guide?: ExperimentConfig['guide']
  questions?: ExperimentConfig['questions']
  evaluation?: ExperimentConfig['evaluation']
  sampling?: ExperimentConfig['sampling']
  asset?: ExperimentAsset
  validation?: ValidationReport
}

export interface ValidationReport {
  valid: boolean
  errors: string[]
  warnings: string[]
  stats: Record<string, any>
}

export interface ExperimentAttempt {
  id: number
  experiment_id: number
  experiment_title: string
  experiment_type: string
  experiment_version: number
  user_id: number
  username: string
  teaching_task_id: number | null
  teaching_task_title: string
  status: 'in_progress' | 'submitted'
  score: number | null
  teacher_score: number | null
  teacher_feedback: string
  started_at: string | null
  submitted_at: string | null
  created_at: string | null
  updated_at: string | null
  parameter_values: Record<string, number>
  prediction_answers: Record<string, any>
  observation_data: { entries?: Array<Record<string, any>> }
  analysis_answers: Record<string, any>
  result_json: Record<string, any>
  score_detail: Record<string, any> | null
  config_snapshot?: ExperimentConfig
  experiment_config?: ExperimentConfig
  knowledge_points?: ExperimentKnowledgePoint[]
  result_summary?: Record<string, any>
}

const BASE = '/v1/mechmind/experiments'

export async function listCatalog(params?: Record<string, any>): Promise<{ count: number; experiments: ExperimentPayload[] }> {
  const res = await http.get(`${BASE}/catalog`, { params })
  return res.data
}

export async function listManage(params?: Record<string, any>): Promise<{ count: number; experiments: ExperimentPayload[] }> {
  const res = await http.get(`${BASE}/manage`, { params })
  return res.data
}

export async function getExperiment(id: number): Promise<ExperimentPayload> {
  const res = await http.get(`${BASE}/${id}`)
  return res.data
}

export async function createExperiment(payload: Record<string, any>): Promise<ExperimentPayload> {
  const res = await http.post(BASE, payload)
  return res.data
}

export async function updateExperiment(id: number, payload: Record<string, any>): Promise<ExperimentPayload> {
  const res = await http.patch(`${BASE}/${id}`, payload)
  return res.data
}

export async function validateConfig(payload: Record<string, any>): Promise<ValidationReport> {
  const res = await http.post(`${BASE}/validate-config`, payload)
  return res.data
}

export async function previewExperiment(id: number): Promise<{ experiment: ExperimentPayload; validation: ValidationReport; asset_manifest: Record<string, any> }> {
  const res = await http.get(`${BASE}/${id}/preview`)
  return res.data
}

export async function publishExperiment(id: number): Promise<ExperimentPayload> {
  const res = await http.post(`${BASE}/${id}/publish`)
  return res.data
}

export async function offlineExperiment(id: number): Promise<ExperimentPayload> {
  const res = await http.post(`${BASE}/${id}/offline`)
  return res.data
}

export async function listExperimentAttempts(id: number): Promise<{ count: number; attempts: ExperimentAttempt[] }> {
  const res = await http.get(`${BASE}/${id}/attempts`)
  return res.data
}

export async function createAttempt(experimentId: number, teachingTaskId?: number | null): Promise<ExperimentAttempt> {
  const res = await http.post(`${BASE}/${experimentId}/attempts`, {
    teaching_task_id: teachingTaskId ?? null,
  })
  return res.data
}

export async function getAttempt(id: number): Promise<ExperimentAttempt> {
  const res = await http.get(`${BASE}/attempts/${id}`)
  return res.data
}

export async function getAttemptResult(id: number): Promise<Record<string, any>> {
  const res = await http.get(`${BASE}/attempts/${id}/result`)
  return res.data
}

export async function saveAttempt(id: number, payload: Record<string, any>): Promise<ExperimentAttempt> {
  const res = await http.patch(`${BASE}/attempts/${id}`, payload)
  return res.data
}

export async function addObservation(id: number, payload: Record<string, any>): Promise<ExperimentAttempt> {
  const res = await http.post(`${BASE}/attempts/${id}/observations`, payload)
  return res.data
}

export async function submitAttempt(id: number, payload: Record<string, any>): Promise<ExperimentAttempt> {
  const res = await http.post(`${BASE}/attempts/${id}/submit`, payload)
  return res.data
}

export async function listMyAttempts(params?: Record<string, any>): Promise<{ count: number; attempts: ExperimentAttempt[] }> {
  const res = await http.get(`${BASE}/my/attempts`, { params })
  return res.data
}
