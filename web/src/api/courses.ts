/** 课程 / 章节 / 知识点 / 内容块接口。 */
import { http } from './http'
import type { Chapter, ContentBlock, Course, CourseDetail, KnowledgePoint } from './types'

export async function listCourses(params?: {
  status?: string
  mine?: boolean
}): Promise<Course[]> {
  const { data } = await http.get<{ courses: Course[] }>('/courses', { params })
  return data.courses
}

export async function createCourse(payload: {
  title: string
  description?: string
  cover?: string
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
  payload: Partial<Pick<Course, 'title' | 'description' | 'cover' | 'status'>>,
): Promise<Course> {
  const { data } = await http.patch<Course>(`/courses/${courseUuid}`, payload)
  return data
}

export async function deleteCourse(courseUuid: string): Promise<void> {
  await http.delete(`/courses/${courseUuid}`)
}

export async function createChapter(
  courseUuid: string,
  payload: { title: string; description?: string; order_index?: number },
): Promise<Chapter> {
  const { data } = await http.post<Chapter>(`/courses/${courseUuid}/chapters`, payload)
  return data
}

export async function updateChapter(
  chapterId: number,
  payload: Partial<Pick<Chapter, 'title' | 'description' | 'order_index'>>,
): Promise<Chapter> {
  const { data } = await http.patch<Chapter>(`/chapters/${chapterId}`, payload)
  return data
}

export async function deleteChapter(chapterId: number): Promise<void> {
  await http.delete(`/chapters/${chapterId}`)
}

export async function createKnowledgePoint(
  courseUuid: string,
  payload: {
    chapter_id?: number | null
    code: string
    parent_code?: string | null
    title: string
    objectives?: string[]
    difficulty?: string
    keywords?: string[]
    content?: string
    order_index?: number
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
  payload: Partial<KnowledgePoint>,
): Promise<KnowledgePoint> {
  const { data } = await http.patch<KnowledgePoint>(`/knowledge-points/${pointId}`, payload)
  return data
}

export async function deleteKnowledgePoint(pointId: number): Promise<void> {
  await http.delete(`/knowledge-points/${pointId}`)
}

export async function listBlocks(courseUuid: string, chapterId?: number): Promise<ContentBlock[]> {
  const { data } = await http.get<{ blocks: ContentBlock[] }>(`/courses/${courseUuid}/blocks`, {
    params: chapterId ? { chapter_id: chapterId } : undefined,
  })
  return data.blocks
}

export async function createBlock(
  courseUuid: string,
  payload: {
    chapter_id?: number | null
    block_type: string
    title?: string
    payload?: Record<string, unknown>
    order_index?: number
  },
): Promise<ContentBlock> {
  const { data } = await http.post<ContentBlock>(`/courses/${courseUuid}/blocks`, payload)
  return data
}

export async function updateBlock(
  blockId: number,
  payload: Partial<Pick<ContentBlock, 'title' | 'payload' | 'order_index' | 'visible'>>,
): Promise<ContentBlock> {
  const { data } = await http.patch<ContentBlock>(`/blocks/${blockId}`, payload)
  return data
}

export async function deleteBlock(blockId: number): Promise<void> {
  await http.delete(`/blocks/${blockId}`)
}
