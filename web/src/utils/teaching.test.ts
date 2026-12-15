/** 前端工具函数测试（Vitest）：教学展示文案、状态标签、比例与时间转换。 */
import { describe, expect, it } from 'vitest'
import {
  STUDENT_TASK_STATUS_LABELS,
  TASK_TYPE_LABELS,
  fromLocalInput,
  offeringStatusLabel,
  percent,
  statusTagType,
  taskTypeLabel,
  toLocalInput,
} from './teaching'
import { QUESTION_TYPE_LABELS, REVIEW_STATUS_LABELS, reviewStatusTone } from '@/api/wrongQuestions'

describe('teaching utils', () => {
  it('maps task types and offering statuses to Chinese labels', () => {
    expect(TASK_TYPE_LABELS.chapter).toBe('章节学习')
    expect(TASK_TYPE_LABELS.quiz).toBe('练习测评')
    expect(TASK_TYPE_LABELS.assignment).toBe('工程作业')
    expect(taskTypeLabel('quiz')).toBe('练习测评')
    expect(taskTypeLabel('unknown')).toBe('unknown')
    expect(offeringStatusLabel('active')).toBe('进行中')
    expect(STUDENT_TASK_STATUS_LABELS.submitted).toBe('待批改')
  })

  it('assigns status tag tones', () => {
    expect(statusTagType('active')).toBe('success')
    expect(statusTagType('draft')).toBe('info')
    expect(statusTagType('reviewing')).toBe('warning')
    expect(statusTagType('archived')).toBe('danger')
    expect(statusTagType('anything')).toBe('info')
  })

  it('formats percent safely', () => {
    expect(percent(0.6)).toBe('60%')
    expect(percent(0.6667, 1)).toBe('66.7%')
    expect(percent(null)).toBe('—')
    expect(percent(undefined)).toBe('—')
  })

  it('round-trips local datetime input with ISO UTC', () => {
    const local = '2026-09-01T08:30:00'
    const iso = fromLocalInput(local)
    expect(iso).not.toBeNull()
    expect(toLocalInput(iso)).toBe(local)
    expect(fromLocalInput('')).toBeNull()
    expect(toLocalInput(null)).toBe('')
  })
})

describe('wrong question helpers', () => {
  it('maps review statuses and tones', () => {
    expect(REVIEW_STATUS_LABELS.new).toBe('待复习')
    expect(REVIEW_STATUS_LABELS.reviewing).toBe('复习中')
    expect(REVIEW_STATUS_LABELS.mastered).toBe('已掌握')
    expect(reviewStatusTone('new')).toBe('danger')
    expect(reviewStatusTone('reviewing')).toBe('warning')
    expect(reviewStatusTone('mastered')).toBe('success')
    expect(QUESTION_TYPE_LABELS.short_answer).toBe('简答')
  })
})
