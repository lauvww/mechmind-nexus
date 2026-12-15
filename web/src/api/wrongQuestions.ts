/** 学生错题本与复习中心接口。 */
import { http } from './http'

export interface WrongQuestionStats {
  total: number
  new: number
  reviewing: number
  mastered: number
  knowledge_point_count: number
}

export interface WrongQuestionItem {
  id: number
  quiz_item_id: number
  stem: string
  question_type: string
  options: string[]
  course_uuid: string
  course_name: string
  kp_id: number | null
  kp_title: string
  kp_code: string
  chapter_no: number | null
  wrong_count: number
  consecutive_correct_count: number
  review_status: 'new' | 'reviewing' | 'mastered' | string
  first_wrong_at: string
  last_wrong_at: string
  last_reviewed_at: string | null
  mastered_at: string | null
  latest_attempt_id: number | null
  latest_answer: string
  latest_score: number | null
  latest_correct: boolean
  latest_feedback: string
  latest_matched_points: string[]
  latest_missing_points: string[]
}

export interface WrongQuestionFilters {
  courses: Array<{ course_uuid: string; course_name: string }>
  knowledge_points: Array<{ kp_id: number; title: string; code: string }>
  question_types: string[]
}

export interface WrongQuestionList {
  count: number
  stats: WrongQuestionStats
  filters: WrongQuestionFilters
  items: WrongQuestionItem[]
}

export interface WrongHistoryItem {
  attempt_id: number
  created_at: string
  answer: string
  score: number
  correct: boolean
  fully_correct: boolean
  matched_points: string[]
  missing_points: string[]
  feedback: string
  explanation: string
  degraded: boolean
  attempt_score: number
  attempt_total: number
}

export interface WrongQuestionDetail {
  id: number
  quiz_item_id: number
  wrong_count: number
  consecutive_correct_count: number
  review_status: string
  first_wrong_at: string
  last_wrong_at: string
  last_reviewed_at: string | null
  mastered_at: string | null
  updated_at: string
  question: {
    quiz_item_id: number
    stem: string
    question_type: string
    options: string[]
    difficulty: string
    correct_answer: string
    reference_answer: string
    explanation: string
    rubric: string[]
    resource_id: number | null
  }
  course: { course_uuid: string; course_name: string }
  knowledge_point: {
    kp_id: number | null
    kp_code: string
    kp_title: string
    chapter_no: number | null
  }
  latest_wrong_attempt_id: number | null
  latest_wrong: {
    answer: string
    score: number
    correct: boolean
    feedback: string
    matched_points: string[]
    missing_points: string[]
    degraded: boolean
  }
  history: WrongHistoryItem[]
  knowledge_excerpts: Array<{ title: string; excerpt: string }>
}

export interface WrongPracticeResult {
  attempt_id: number
  score: number
  total: number
  correct: number
  details: Array<Record<string, any>>
  degraded: boolean
  wrong_question: {
    id: number
    quiz_item_id: number
    wrong_count: number
    consecutive_correct_count: number
    review_status: string
    first_wrong_at: string
    last_wrong_at: string
    last_reviewed_at: string | null
    mastered_at: string | null
    updated_at: string
  }
}

export async function listWrongQuestions(params?: {
  course_uuid?: string
  kp_id?: number
  question_type?: string
  review_status?: string
  wrong_since?: string
  wrong_until?: string
  sort?: string
}): Promise<WrongQuestionList> {
  const { data } = await http.get<WrongQuestionList>('/v1/mechmind/wrong-questions', { params })
  return data
}

export async function getWrongQuestionDetail(wrongId: number): Promise<WrongQuestionDetail> {
  const { data } = await http.get<WrongQuestionDetail>(`/v1/mechmind/wrong-questions/${wrongId}`)
  return data
}

export async function getWrongQuestionAttempts(wrongId: number): Promise<{
  wrong_question_id: number
  quiz_item_id: number
  history: WrongHistoryItem[]
}> {
  const { data } = await http.get(`/v1/mechmind/wrong-questions/${wrongId}/attempts`)
  return data
}

export async function practiceWrongQuestion(
  wrongId: number,
  answer: string,
): Promise<WrongPracticeResult> {
  const { data } = await http.post<WrongPracticeResult>(
    `/v1/mechmind/wrong-questions/${wrongId}/practice`,
    { answer },
  )
  return data
}

export const QUESTION_TYPE_LABELS: Record<string, string> = {
  single_choice: '单选',
  multi_choice: '多选',
  true_false: '判断',
  short_answer: '简答',
}

export const REVIEW_STATUS_LABELS: Record<string, string> = {
  new: '待复习',
  reviewing: '复习中',
  mastered: '已掌握',
}

export function reviewStatusTone(status: string): 'danger' | 'warning' | 'success' | 'info' {
  if (status === 'new') return 'danger'
  if (status === 'reviewing') return 'warning'
  if (status === 'mastered') return 'success'
  return 'info'
}
