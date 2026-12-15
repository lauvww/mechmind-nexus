/** 班级教学工作台接口：学期、行政班、教学班、教学任务、作业批改与班级分析。 */
import { http } from './http'

export interface TeachingTerm {
  id: number
  academic_year: string
  term_name: string
  start_date: string | null
  end_date: string | null
  status: string
  created_at: string
}

export interface Cohort {
  id: number
  name: string
  cohort_code: string
  major: string
  grade: string
  enrollment_year: number | null
  status: string
  created_at: string
  member_count: number
}

export interface CohortMember {
  id: number
  cohort_id: number
  user_id: number
  username?: string
  email?: string
  role?: string
  joined_at: string
  left_at: string | null
  status: string
  cohort_name?: string
  cohort_code?: string
}

export interface TeachingUser {
  id: number
  username: string
  email: string
  role: string
}

export interface OfferingTeacher {
  id: number
  offering_id: number
  teacher_id: number
  username: string
  email: string
  teaching_role: 'lead' | 'instructor' | 'assistant' | string
  assigned_at: string
  ended_at: string | null
  is_active: boolean
}

export interface OfferingCohort {
  id: number
  cohort_id: number
  name: string
  cohort_code: string
  major: string
  grade: string
  status: string
  created_at: string
}

export interface OfferingMember {
  id: number
  offering_id: number
  student_id: number
  username: string
  email: string
  role: string
  avatar?: string
  enrollment_source: 'cohort_sync' | 'invitation' | 'manual' | string
  enrolled_at: string
  withdrawn_at: string | null
  status: string
}

export interface Offering {
  id: number
  course_id: number
  course_uuid: string
  course_name: string
  course_category: string
  term_id: number
  term: TeachingTerm | null
  section_name: string
  name: string
  description: string
  status: string
  start_date: string | null
  end_date: string | null
  created_by: number | null
  created_at: string
  updated_at: string
  member_count: number
  teachers: OfferingTeacher[]
  teacher_names: string[]
  cohorts?: OfferingCohort[]
  teacher_history?: OfferingTeacher[]
  task_count?: number
  enrollment_code?: string
  my_role?: string
  permissions?: { can_manage: boolean; can_teach: boolean; can_grade: boolean }
}

export interface TeachingOverview {
  current_term: TeachingTerm | null
  offering_count: number
  student_count: number
  pending_grading_count: number
  experiment_task_count?: number
  open_task_count: number
  recent_activities: Array<Record<string, any>>
}

export interface RubricItem {
  name: string
  points: number
  description?: string
  key_condition?: string
}

export interface TaskQuestion {
  id?: number
  task_id?: number
  quiz_item_id: number
  points: number
  order_index?: number
  question_type?: string
  stem?: string
  options?: string[]
  difficulty?: string
  kp_id?: number | null
  answer?: string
  explanation?: string
  rubric?: string[]
}

export interface TaskStatsStudent {
  student_id: number
  username: string
  email: string
  participation_status: string
  started_at: string | null
  submitted_at: string | null
  completed_at: string | null
  submission_count: number
  latest_submission_id: number | null
  grading_status: string | null
  final_score: number | null
  total_points: number
  overdue: boolean
}

export interface TaskStats {
  task_id: number
  task_type: string
  status: string
  expected: number
  completed: number
  submitted: number
  not_submitted: number
  in_progress: number
  overdue: number
  graded: number
  pending_grading: number
  completion_rate: number
  submission_rate: number
  avg_score_ratio: number | null
  students: TaskStatsStudent[]
}

export interface TeachingTask {
  id: number
  offering_id: number
  offering_name?: string
  course_uuid?: string
  course_name?: string
  task_type: 'chapter' | 'quiz' | 'assignment' | 'experiment'
  title: string
  description: string
  knowledge_point_id: number | null
  experiment_id?: number | null
  experiment_title?: string
  experiment_type?: string
  knowledge_point_title?: string
  knowledge_point_code?: string
  chapter_no?: number | null
  start_at: string | null
  due_at: string | null
  status: string
  max_attempts: number
  total_points: number
  rubric_json: RubricItem[]
  allow_resubmission: boolean
  created_by?: number | null
  created_at?: string
  updated_at?: string
  published_at?: string | null
  question_count?: number
  questions?: TaskQuestion[]
  stats?: TaskStats
}

export interface StudentTask {
  id: number
  offering_id: number
  course_uuid: string
  course_name: string
  offering_name: string
  teacher_names: string[]
  task_type: 'chapter' | 'quiz' | 'assignment' | 'experiment'
  title: string
  description: string
  experiment_id?: number | null
  experiment_title?: string
  experiment_type?: string
  experiment_attempts?: Array<Record<string, any>>
  experiment?: Record<string, any> | null
  knowledge_point_id: number | null
  knowledge_point_title: string
  chapter_no: number | null
  start_at: string | null
  due_at: string | null
  status: string
  total_points: number
  max_attempts: number
  allow_resubmission: boolean
  question_count: number
  student_status: 'pending' | 'in_progress' | 'submitted' | 'completed' | string
  participation_status: string
  started_at: string | null
  submitted_at: string | null
  completed_at: string | null
  overdue: boolean
  submission_count: number
  latest_submission_id: number | null
  latest_grading_status: string | null
  final_score: number | null
  rubric_json?: RubricItem[]
  questions?: TaskQuestion[]
  submissions?: Submission[]
}

export interface AttachmentView {
  media_uuid: string
  filename: string
  mime?: string
  size?: number
  url: string
}

export interface Submission {
  id: number
  task_id: number
  offering_id: number | null
  student_id: number
  student: { id: number | null; username: string; email: string }
  submission_no: number
  answer_text: string
  attachment_refs: string[]
  attachments: AttachmentView[]
  submitted_at: string
  grading_status: string
  ai_score_ratio: number | null
  ai_feedback: string
  ai_suggestion: Record<string, any> | null
  teacher_score_ratio: number | null
  teacher_feedback: string
  teacher_grade: Record<string, any> | null
  final_score: number | null
  rubric_result_json: Record<string, any>
  graded_by: number | null
  graded_by_name: string
  graded_at: string | null
  quiz_attempt_id: number | null
  created_at: string
  task: {
    id: number | null
    title: string
    task_type: string
    total_points: number
    rubric_json: RubricItem[]
    description: string
    offering_id: number | null
    offering_name: string
    course_uuid: string
    course_name: string
    allow_resubmission: boolean
    max_attempts: number
  }
  attempt?: {
    id: number
    score: number
    total: number
    correct: number
    degraded: boolean
    created_at: string
    details: Array<Record<string, any>>
  }
  experiment_attempt?: Record<string, any>
}

export interface QuizQuestionAnalytics {
  quiz_item_id: number
  order_index: number
  points: number
  stem: string
  question_type: string
  options: string[]
  kp_id: number | null
  answered_count: number
  correct_count: number
  correct_flag_count: number
  correct_rate: number | null
  wrong_option_distribution: Array<{ answer: string; count: number }>
  option_distribution: Array<{ answer: string; count: number }>
  rubric_matched_points: Array<{ point: string; count: number }>
  rubric_missing_points: Array<{ point: string; count: number }>
  has_rubric_feedback: boolean
}

export interface QuizAnalyticsRow {
  task_id: number
  title: string
  status: string
  total_points: number
  attempt_count: number
  expected_count: number
  avg_score_ratio: number | null
  avg_final_score: number | null
  max_score_ratio: number | null
  min_score_ratio: number | null
  score_distribution: Array<{ label: string; count: number }>
  students: Array<Record<string, any>>
  questions: QuizQuestionAnalytics[]
  high_error_questions: QuizQuestionAnalytics[]
}

export interface KnowledgeAnalyticsRow {
  kp_id: number
  kp_code: string
  kp_title: string
  chapter_no: number | null
  course_uuid: string
  chapter_task_count: number
  chapter_expected: number
  chapter_completed: number
  chapter_completion_rate: number | null
  quiz_and_assignment_answered: number
  correct_count: number
  full_correct_count: number
  accuracy: number | null
  avg_score_ratio: number | null
  assignment_count: number
  assignment_avg_ratio: number | null
  weak: boolean
}

// ---------------------------------------------------------------------------
// 学期
// ---------------------------------------------------------------------------

export async function listTerms(status?: string): Promise<TeachingTerm[]> {
  const { data } = await http.get<{ terms: TeachingTerm[] }>('/v1/mechmind/teaching/terms', {
    params: status ? { status } : undefined,
  })
  return data.terms
}

export async function createTerm(payload: {
  academic_year: string
  term_name: string
  start_date?: string | null
  end_date?: string | null
  status?: string
}): Promise<TeachingTerm> {
  const { data } = await http.post<TeachingTerm>('/v1/mechmind/teaching/terms', payload)
  return data
}

export async function updateTerm(
  termId: number,
  payload: Partial<Pick<TeachingTerm, 'academic_year' | 'term_name' | 'start_date' | 'end_date' | 'status'>>,
): Promise<TeachingTerm> {
  const { data } = await http.patch<TeachingTerm>(`/v1/mechmind/teaching/terms/${termId}`, payload)
  return data
}

// ---------------------------------------------------------------------------
// 行政班与用户检索
// ---------------------------------------------------------------------------

export async function listCohorts(status?: string): Promise<Cohort[]> {
  const { data } = await http.get<{ cohorts: Cohort[] }>('/v1/mechmind/cohorts', {
    params: status ? { status } : undefined,
  })
  return data.cohorts
}

export async function getCohort(cohortId: number): Promise<Cohort & { members: CohortMember[] }> {
  const { data } = await http.get<Cohort & { members: CohortMember[] }>(
    `/v1/mechmind/cohorts/${cohortId}`,
  )
  return data
}

export async function createCohort(payload: {
  name: string
  cohort_code: string
  major?: string
  grade?: string
  enrollment_year?: number | null
}): Promise<Cohort> {
  const { data } = await http.post<Cohort>('/v1/mechmind/cohorts', payload)
  return data
}

export async function updateCohort(
  cohortId: number,
  payload: Partial<Pick<Cohort, 'name' | 'cohort_code' | 'major' | 'grade' | 'enrollment_year' | 'status'>>,
): Promise<Cohort> {
  const { data } = await http.patch<Cohort>(`/v1/mechmind/cohorts/${cohortId}`, payload)
  return data
}

export async function archiveCohort(cohortId: number): Promise<Cohort> {
  const { data } = await http.post<Cohort>(`/v1/mechmind/cohorts/${cohortId}/archive`)
  return data
}

export async function addCohortMember(cohortId: number, payload: { student_id?: number; email?: string }): Promise<CohortMember> {
  const { data } = await http.post<CohortMember>(`/v1/mechmind/cohorts/${cohortId}/members`, payload)
  return data
}

export async function removeCohortMember(cohortId: number, userId: number): Promise<CohortMember> {
  const { data } = await http.delete<CohortMember>(`/v1/mechmind/cohorts/${cohortId}/members/${userId}`)
  return data
}

export async function transferCohortMember(
  cohortId: number,
  userId: number,
  targetCohortId: number,
): Promise<CohortMember> {
  const { data } = await http.post<CohortMember>(
    `/v1/mechmind/cohorts/${cohortId}/members/${userId}/transfer`,
    { target_cohort_id: targetCohortId },
  )
  return data
}

export async function searchTeachingUsers(params: {
  role?: string
  query?: string
  limit?: number
}): Promise<TeachingUser[]> {
  const { data } = await http.get<{ users: TeachingUser[] }>('/v1/mechmind/teaching/users', { params })
  return data.users
}

// ---------------------------------------------------------------------------
// 教学班
// ---------------------------------------------------------------------------

export async function getTeachingOverview(termId?: number): Promise<TeachingOverview> {
  const { data } = await http.get<TeachingOverview>('/v1/mechmind/teaching/overview', {
    params: termId ? { term_id: termId } : undefined,
  })
  return data
}

export async function createOffering(payload: {
  course_uuid: string
  term_id: number
  section_name: string
  name?: string
  description?: string
  status?: string
  start_date?: string | null
  end_date?: string | null
}): Promise<Offering> {
  const { data } = await http.post<Offering>('/v1/mechmind/offerings', payload)
  return data
}

export async function listOfferings(params?: {
  term_id?: number
  status?: string
  course_uuid?: string
}): Promise<Offering[]> {
  const { data } = await http.get<{ offerings: Offering[] }>('/v1/mechmind/offerings', { params })
  return data.offerings
}

export async function getOffering(offeringId: number): Promise<Offering> {
  const { data } = await http.get<Offering>(`/v1/mechmind/offerings/${offeringId}`)
  return data
}

export async function updateOffering(
  offeringId: number,
  payload: Partial<{
    section_name: string
    name: string
    description: string
    enrollment_code: string
    status: string
    start_date: string | null
    end_date: string | null
  }>,
): Promise<Offering> {
  const { data } = await http.patch<Offering>(`/v1/mechmind/offerings/${offeringId}`, payload)
  return data
}

export async function archiveOffering(offeringId: number): Promise<Offering> {
  const { data } = await http.post<Offering>(`/v1/mechmind/offerings/${offeringId}/archive`)
  return data
}

export async function listOfferingCohorts(offeringId: number): Promise<OfferingCohort[]> {
  const { data } = await http.get<{ cohorts: OfferingCohort[] }>(
    `/v1/mechmind/offerings/${offeringId}/cohorts`,
  )
  return data.cohorts
}

export async function linkOfferingCohort(
  offeringId: number,
  cohortId: number,
): Promise<{ link: OfferingCohort; added_count: number; offering: Offering }> {
  const { data } = await http.post<{ link: OfferingCohort; added_count: number; offering: Offering }>(
    `/v1/mechmind/offerings/${offeringId}/cohorts`,
    { cohort_id: cohortId },
  )
  return data
}

export async function syncOfferingCohort(
  offeringId: number,
  cohortId: number,
): Promise<{ added_count: number; offering: Offering }> {
  const { data } = await http.post<{ added_count: number; offering: Offering }>(
    `/v1/mechmind/offerings/${offeringId}/cohorts/${cohortId}/sync`,
  )
  return data
}

export async function unlinkOfferingCohort(offeringId: number, cohortId: number): Promise<Offering> {
  const { data } = await http.delete<{ offering: Offering }>(
    `/v1/mechmind/offerings/${offeringId}/cohorts/${cohortId}`,
  )
  return data.offering
}

export async function listOfferingTeachers(offeringId: number): Promise<{
  teachers: OfferingTeacher[]
  active_count: number
}> {
  const { data } = await http.get<{ teachers: OfferingTeacher[]; active_count: number }>(
    `/v1/mechmind/offerings/${offeringId}/teachers`,
  )
  return data
}

export async function assignOfferingTeacher(
  offeringId: number,
  payload: { teacher_id?: number; email?: string; teaching_role: string },
): Promise<OfferingTeacher> {
  const { data } = await http.post<OfferingTeacher>(
    `/v1/mechmind/offerings/${offeringId}/teachers`,
    payload,
  )
  return data
}

export async function updateOfferingTeacher(
  offeringId: number,
  teacherId: number,
  teaching_role: string,
): Promise<OfferingTeacher> {
  const { data } = await http.patch<OfferingTeacher>(
    `/v1/mechmind/offerings/${offeringId}/teachers/${teacherId}`,
    { teaching_role },
  )
  return data
}

export async function removeOfferingTeacher(
  offeringId: number,
  teacherId: number,
): Promise<OfferingTeacher> {
  const { data } = await http.delete<OfferingTeacher>(
    `/v1/mechmind/offerings/${offeringId}/teachers/${teacherId}`,
  )
  return data
}

export async function listOfferingMembers(
  offeringId: number,
  params?: { query?: string; status?: string },
): Promise<OfferingMember[]> {
  const { data } = await http.get<{ members: OfferingMember[] }>(
    `/v1/mechmind/offerings/${offeringId}/members`,
    { params },
  )
  return data.members
}

export async function addOfferingMember(
  offeringId: number,
  payload: { student_id?: number; email?: string },
): Promise<OfferingMember> {
  const { data } = await http.post<OfferingMember>(
    `/v1/mechmind/offerings/${offeringId}/members`,
    payload,
  )
  return data
}

export async function removeOfferingMember(offeringId: number, studentId: number): Promise<OfferingMember> {
  const { data } = await http.delete<OfferingMember>(
    `/v1/mechmind/offerings/${offeringId}/members/${studentId}`,
  )
  return data
}

export async function joinOffering(enrollmentCode: string): Promise<Offering> {
  const { data } = await http.post<Offering>('/v1/mechmind/offerings/join', {
    enrollment_code: enrollmentCode,
  })
  return data
}

// ---------------------------------------------------------------------------
// 教学任务（教师）
// ---------------------------------------------------------------------------

export interface TaskCreatePayload {
  task_type: 'chapter' | 'quiz' | 'assignment' | 'experiment'
  title: string
  description?: string
  knowledge_point_id?: number | null
  experiment_id?: number | null
  start_at?: string | null
  due_at?: string | null
  max_attempts?: number
  total_points?: number
  rubric_json?: RubricItem[]
  allow_resubmission?: boolean
  questions?: Array<{ quiz_item_id: number; points: number; order_index?: number }>
}

export async function listOfferingTasks(
  offeringId: number,
  params?: { task_type?: string; status?: string },
): Promise<TeachingTask[]> {
  const { data } = await http.get<{ tasks: TeachingTask[] }>(
    `/v1/mechmind/offerings/${offeringId}/tasks`,
    { params },
  )
  return data.tasks
}

export async function createTask(offeringId: number, payload: TaskCreatePayload): Promise<TeachingTask> {
  const { data } = await http.post<TeachingTask>(`/v1/mechmind/offerings/${offeringId}/tasks`, payload)
  return data
}

export async function getTask(taskId: number): Promise<TeachingTask> {
  const { data } = await http.get<TeachingTask>(`/v1/mechmind/teaching/tasks/${taskId}`)
  return data
}

export async function updateTask(taskId: number, payload: Record<string, any>): Promise<TeachingTask> {
  const { data } = await http.patch<TeachingTask>(`/v1/mechmind/teaching/tasks/${taskId}`, payload)
  return data
}

export async function publishTask(taskId: number): Promise<TeachingTask> {
  const { data } = await http.post<TeachingTask>(`/v1/mechmind/teaching/tasks/${taskId}/publish`)
  return data
}

export async function closeTask(taskId: number): Promise<TeachingTask> {
  const { data } = await http.post<TeachingTask>(`/v1/mechmind/teaching/tasks/${taskId}/close`)
  return data
}

export async function archiveTask(taskId: number): Promise<TeachingTask> {
  const { data } = await http.post<TeachingTask>(`/v1/mechmind/teaching/tasks/${taskId}/archive`)
  return data
}

export async function getTaskStats(taskId: number): Promise<TaskStats & { title: string; total_points: number; due_at: string | null }> {
  const { data } = await http.get(`/v1/mechmind/teaching/tasks/${taskId}/stats`)
  return data
}

export async function listOfferingSubmissions(
  offeringId: number,
  params?: { task_id?: number; student_id?: number; grading_status?: string; task_type?: string },
): Promise<Submission[]> {
  const { data } = await http.get<{ submissions: Submission[] }>(
    `/v1/mechmind/offerings/${offeringId}/submissions`,
    { params },
  )
  return data.submissions
}

export async function listTaskSubmissions(
  taskId: number,
  params?: { student_id?: number; grading_status?: string },
): Promise<Submission[]> {
  const { data } = await http.get<{ submissions: Submission[] }>(
    `/v1/mechmind/teaching/tasks/${taskId}/submissions`,
    { params },
  )
  return data.submissions
}

export async function getSubmission(submissionId: number): Promise<Submission> {
  const { data } = await http.get<Submission>(`/v1/mechmind/teaching/submissions/${submissionId}`)
  return data
}

export async function aiSuggestSubmission(submissionId: number): Promise<Submission> {
  const { data } = await http.post<Submission>(
    `/v1/mechmind/teaching/submissions/${submissionId}/ai-suggest`,
  )
  return data
}

export async function gradeSubmission(
  submissionId: number,
  payload: {
    teacher_score_ratio: number
    teacher_feedback?: string
    rubric_results?: Array<{ name: string; score_ratio: number; comment?: string }>
  },
): Promise<Submission> {
  const { data } = await http.post<Submission>(
    `/v1/mechmind/teaching/submissions/${submissionId}/grade`,
    payload,
  )
  return data
}

// ---------------------------------------------------------------------------
// 学生任务中心
// ---------------------------------------------------------------------------

export async function listMyTasks(params?: {
  status?: string
  task_type?: string
  offering_id?: number
}): Promise<StudentTask[]> {
  const { data } = await http.get<{ tasks: StudentTask[] }>('/v1/mechmind/my/tasks', { params })
  return data.tasks
}

export async function getMyTask(taskId: number): Promise<StudentTask> {
  const { data } = await http.get<StudentTask>(`/v1/mechmind/my/tasks/${taskId}`)
  return data
}

export async function startMyTask(taskId: number): Promise<StudentTask> {
  const { data } = await http.post<StudentTask>(`/v1/mechmind/my/tasks/${taskId}/start`)
  return data
}

export async function completeMyTask(taskId: number): Promise<StudentTask> {
  const { data } = await http.post<StudentTask>(`/v1/mechmind/my/tasks/${taskId}/complete`)
  return data
}

export async function listMyTaskSubmissions(taskId: number): Promise<Submission[]> {
  const { data } = await http.get<{ submissions: Submission[] }>(
    `/v1/mechmind/my/tasks/${taskId}/submissions`,
  )
  return data.submissions
}

export async function submitAssignmentTask(
  taskId: number,
  payload: { answer_text: string; attachment_refs: string[] },
): Promise<Submission> {
  const { data } = await http.post<Submission>(
    `/v1/mechmind/my/tasks/${taskId}/submissions`,
    payload,
  )
  return data
}

// ---------------------------------------------------------------------------
// 班级学习分析
// ---------------------------------------------------------------------------

export async function getAnalyticsOverview(offeringId: number): Promise<Record<string, any>> {
  const { data } = await http.get(`/v1/mechmind/offerings/${offeringId}/analytics/overview`)
  return data
}

export async function getTaskAnalytics(offeringId: number): Promise<{
  tasks: Array<TeachingTask & { task_id: number; stats: TaskStats }>
  summary: Record<string, number>
}> {
  const { data } = await http.get(`/v1/mechmind/offerings/${offeringId}/analytics/tasks`)
  return data
}

export async function getQuizAnalytics(offeringId: number): Promise<{
  quizzes: QuizAnalyticsRow[]
  high_error_questions: Array<QuizQuestionAnalytics & { task_id: number; task_title: string }>
  has_data?: boolean
}> {
  const { data } = await http.get(`/v1/mechmind/offerings/${offeringId}/analytics/quizzes`)
  return data
}

export async function getKnowledgeAnalytics(offeringId: number): Promise<{
  knowledge_points: KnowledgeAnalyticsRow[]
  weak_points: KnowledgeAnalyticsRow[]
  focus_chapters: Array<Record<string, any>>
  student_differences: Array<Record<string, any>>
  has_data: boolean
}> {
  const { data } = await http.get(`/v1/mechmind/offerings/${offeringId}/analytics/knowledge`)
  return data
}

export async function getStudentPerformance(
  offeringId: number,
  studentId: number,
): Promise<Record<string, any>> {
  const { data } = await http.get(
    `/v1/mechmind/offerings/${offeringId}/analytics/students/${studentId}`,
  )
  return data
}
