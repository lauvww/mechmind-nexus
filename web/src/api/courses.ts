/** 课程 / 章级知识点接口。 */
import { http } from './http'
import type { Course, CourseDetail, KnowledgePoint } from './types'

export async function listCourses(params?: {
  status?: string
  category?: string
  mine?: boolean
}): Promise<Course[]> {
  const { data } = await http.get<{ courses: Course[] }>('/v1/mechmind/courses', { params })
  return data.courses
}

export async function createCourse(payload: {
  name: string
  category?: string
  description?: string
  sort_order?: number
  status?: string
}): Promise<Course> {
  const { data } = await http.post<Course>('/v1/mechmind/courses', payload)
  return data
}

export async function getCourse(courseUuid: string): Promise<CourseDetail> {
  const { data } = await http.get<CourseDetail>(`/v1/mechmind/courses/${courseUuid}`)
  return data
}

export async function updateCourse(
  courseUuid: string,
  payload: Partial<Pick<Course, 'name' | 'category' | 'description' | 'sort_order' | 'status'>>,
): Promise<Course> {
  const { data } = await http.patch<Course>(`/v1/mechmind/courses/${courseUuid}`, payload)
  return data
}

export async function deleteCourse(courseUuid: string): Promise<void> {
  await http.delete(`/v1/mechmind/courses/${courseUuid}`)
}

/** 管理员转移课程负责人（P1-7）。 */
export async function transferCourseOwner(
  courseUuid: string,
  ownerId: number,
): Promise<Course> {
  const { data } = await http.patch<Course>(`/v1/mechmind/courses/${courseUuid}/owner`, {
    owner_id: ownerId,
  })
  return data
}

export async function createKnowledgePoint(
  courseUuid: string,
  payload: {
    code: string
    title: string
    description?: string
    chapter_no?: number
    sort_order?: number
    status?: string
  },
): Promise<KnowledgePoint> {
  const { data } = await http.post<KnowledgePoint>(
    `/v1/mechmind/courses/${courseUuid}/knowledge-points`,
    payload,
  )
  return data
}

export async function updateKnowledgePoint(
  pointId: number,
  payload: Partial<Pick<KnowledgePoint, 'code' | 'title' | 'description' | 'chapter_no' | 'sort_order' | 'status'>>,
): Promise<KnowledgePoint> {
  const { data } = await http.patch<KnowledgePoint>(`/v1/mechmind/knowledge-points/${pointId}`, payload)
  return data
}

export async function deleteKnowledgePoint(pointId: number): Promise<void> {
  await http.delete(`/v1/mechmind/knowledge-points/${pointId}`)
}
