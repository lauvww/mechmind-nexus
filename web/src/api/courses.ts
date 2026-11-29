/** 课程 / 章级知识点接口。 */
import { http } from './http'
import type { Course, CourseDetail, KnowledgePoint } from './types'

export async function listCourses(params?: {
  status?: string
  category?: string
  mine?: boolean
}): Promise<Course[]> {
  const { data } = await http.get<{ courses: Course[] }>('/courses', { params })
  return data.courses
}

export async function createCourse(payload: {
  name: string
  category?: string
  description?: string
  sort_order?: number
  status?: string
}): Promise<Course> {
  const { data } = await http.post<Course>('/courses', payload)
  return data
}

export async function getCourse(courseUuid: string): Promise<CourseDetail> {
  const { data } = await http.get<CourseDetail>(`/courses/${courseUuid}`)
  return data
}

export async function updateCourse(
  courseUuid: string,
  payload: Partial<Pick<Course, 'name' | 'category' | 'description' | 'sort_order' | 'status'>>,
): Promise<Course> {
  const { data } = await http.patch<Course>(`/courses/${courseUuid}`, payload)
  return data
}

export async function deleteCourse(courseUuid: string): Promise<void> {
  await http.delete(`/courses/${courseUuid}`)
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
    `/courses/${courseUuid}/knowledge-points`,
    payload,
  )
  return data
}

export async function updateKnowledgePoint(
  pointId: number,
  payload: Partial<Pick<KnowledgePoint, 'code' | 'title' | 'description' | 'chapter_no' | 'sort_order' | 'status'>>,
): Promise<KnowledgePoint> {
  const { data } = await http.patch<KnowledgePoint>(`/knowledge-points/${pointId}`, payload)
  return data
}

export async function deleteKnowledgePoint(pointId: number): Promise<void> {
  await http.delete(`/knowledge-points/${pointId}`)
}
