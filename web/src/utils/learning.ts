/**
 * 学习中心共享口径：章节状态、掌握度百分比、薄弱/掌握良好阈值。
 *
 * 阈值与后端 `server/app/api/learning.py` 的 `WEAK_MASTERY / STRONG_MASTERY`
 * 保持一致；前端不再各写一套 0.6 / 0.8。
 */
import type { ChapterState } from '@/api/types'

export const WEAK_MASTERY = 0.6
export const STRONG_MASTERY = 0.8

export const CHAPTER_STATE_LABEL: Record<ChapterState, string> = {
  not_started: '待学习',
  in_progress: '学习中',
  completed: '已完成',
}

export const CHAPTER_STATE_TONE: Record<ChapterState, string> = {
  not_started: 'info',
  in_progress: 'warning',
  completed: 'success',
}

export function chapterStateLabel(state: ChapterState): string {
  return CHAPTER_STATE_LABEL[state] ?? state
}

export function chapterStateTone(state: ChapterState): string {
  return CHAPTER_STATE_TONE[state] ?? 'info'
}

export function masteryPercent(value: number | null): number | null {
  return value === null ? null : Math.round(value * 100)
}

export function masteryTone(value: number): string {
  return value >= WEAK_MASTERY ? 'success' : 'warning'
}
