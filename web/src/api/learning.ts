/** 课程学习中心接口：学习概览 / 章节学习 / 章节进度。 */
import { http } from './http'
import type {
  ChapterDetail,
  ChapterProgress,
  ChapterSectionPage,
  LearningOverview,
} from './types'

/** 课程学习首页：章节状态、课程进度、掌握度、学习路径与学习建议。 */
export async function getLearningOverview(courseUuid: string): Promise<LearningOverview> {
  const { data } = await http.get<LearningOverview>(`/v1/mechmind/courses/${courseUuid}/learning`)
  return data
}

/** 章节学习工作区：正文分区、学习资源、三维演示、章节练习与上下章。 */
export async function getChapterDetail(
  courseUuid: string,
  knowledgePointId: number,
): Promise<ChapterDetail> {
  const { data } = await http.get<ChapterDetail>(
    `/v1/mechmind/courses/${courseUuid}/chapters/${knowledgePointId}`,
  )
  return data
}

/** 章节正文分页：首屏之外按 offset 继续加载，不截断正文。 */
export async function getChapterSection(
  courseUuid: string,
  knowledgePointId: number,
  section: string,
  offset = 0,
  limit = 30,
): Promise<ChapterSectionPage> {
  const { data } = await http.get<ChapterSectionPage>(
    `/v1/mechmind/courses/${courseUuid}/chapters/${knowledgePointId}/sections/${section}`,
    { params: { offset, limit } },
  )
  return data
}

/**
 * 进入章节：首次建立 in_progress，重复进入只更新 last_accessed_at。
 * 已完成的状态不会被打回进行中。
 */
export async function touchChapter(
  courseUuid: string,
  knowledgePointId: number,
): Promise<ChapterProgress> {
  const { data } = await http.post<{ progress: ChapterProgress }>(
    `/v1/mechmind/courses/${courseUuid}/chapters/${knowledgePointId}/progress`,
  )
  return data.progress
}

/** 明确完成本章（幂等）。 */
export async function completeChapter(
  courseUuid: string,
  knowledgePointId: number,
): Promise<ChapterProgress> {
  const { data } = await http.post<{ progress: ChapterProgress }>(
    `/v1/mechmind/courses/${courseUuid}/chapters/${knowledgePointId}/complete`,
  )
  return data.progress
}
