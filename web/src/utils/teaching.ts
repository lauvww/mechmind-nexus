/** 教学工作台通用展示文案与格式化。 */

export const TASK_TYPE_LABELS: Record<string, string> = {
  chapter: '章节学习',
  quiz: '练习测评',
  assignment: '工程作业',
  experiment: '虚拟实验',
}

export const TASK_STATUS_LABELS: Record<string, string> = {
  draft: '草稿',
  published: '已发布',
  closed: '已关闭',
  archived: '已归档',
}

export const OFFERING_STATUS_LABELS: Record<string, string> = {
  draft: '草稿',
  active: '进行中',
  completed: '已完成',
  archived: '已归档',
}

export const TERM_STATUS_LABELS: Record<string, string> = {
  draft: '未开始',
  active: '当前学期',
  completed: '已完成',
  archived: '已归档',
}

export const TEACHING_ROLE_LABELS: Record<string, string> = {
  lead: '主讲',
  instructor: '任课',
  assistant: '助教',
}

export const ENROLLMENT_SOURCE_LABELS: Record<string, string> = {
  cohort_sync: '行政班同步',
  invitation: '邀请码加入',
  manual: '手动添加',
}

export const STUDENT_TASK_STATUS_LABELS: Record<string, string> = {
  pending: '待完成',
  in_progress: '进行中',
  submitted: '待批改',
  completed: '已完成',
}

export const COHORT_STATUS_LABELS: Record<string, string> = {
  active: '有效',
  archived: '已归档',
}

export const COHORT_MEMBER_STATUS_LABELS: Record<string, string> = {
  active: '在班',
  transferred: '已转班',
  removed: '已移除',
  graduated: '已毕业',
}

export const QUESTION_TYPE_LABELS: Record<string, string> = {
  single_choice: '单选',
  multi_choice: '多选',
  true_false: '判断',
  short_answer: '简答',
}

export function taskTypeLabel(value: string): string {
  return TASK_TYPE_LABELS[value] ?? value
}

export function taskStatusLabel(value: string): string {
  return TASK_STATUS_LABELS[value] ?? value
}

export function offeringStatusLabel(value: string): string {
  return OFFERING_STATUS_LABELS[value] ?? value
}

export function statusTagType(status: string): 'success' | 'info' | 'warning' | 'danger' {
  if (['active', 'published', 'completed', 'mastered'].includes(status)) return 'success'
  if (['draft', 'pending', 'new'].includes(status)) return 'info'
  if (['closed', 'reviewing', 'in_progress'].includes(status)) return 'warning'
  if (['archived', 'rejected'].includes(status)) return 'danger'
  return 'info'
}

export function percent(value: number | null | undefined, digits = 0): string {
  if (value === null || value === undefined || Number.isNaN(value)) return '—'
  return `${(value * 100).toFixed(digits)}%`
}

/** ISO 时间转 el-date-picker 的本地无时区字符串（YYYY-MM-DDTHH:mm:ss）。 */
export function toLocalInput(value: string | null | undefined): string {
  if (!value) return ''
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return ''
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`
}

/** 本地时间控件字符串转 ISO（由浏览器按本地时区转 UTC，后端统一存 UTC）。 */
export function fromLocalInput(value: string | null | undefined): string | null {
  if (!value) return null
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return null
  return date.toISOString()
}
