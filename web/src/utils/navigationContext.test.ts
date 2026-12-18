import { describe, expect, it } from 'vitest'
import {
  catalogQueryFromRoute,
  contextBackRoute,
  contextQuery,
  normalizeCatalogFilter,
  readContext,
  safeRedirect,
} from './navigationContext'

describe('navigationContext', () => {
  it('parses only valid context fields and rejects malformed ids', () => {
    const ctx = readContext({
      from: 'model',
      courseUuid: 'course_abc123',
      kpId: '8',
      assetId: 'bad',
      attemptId: '-1',
      preview: '1',
      q: '齿轮',
      category: '3',
    })
    expect(ctx).toEqual({
      from: 'model',
      courseUuid: 'course_abc123',
      kpId: 8,
      preview: true,
      q: '齿轮',
      category: 3,
    })
    expect(contextQuery(ctx)).toMatchObject({ from: 'model', kpId: '8', preview: '1', category: '3' })
  })

  it('reconstructs model and chapter return routes with context', () => {
    expect(
      contextBackRoute({ from: 'model', assetId: 28, courseUuid: 'course_x', kpId: 8, q: '滑块' }),
    ).toMatchObject({
      name: 'studio-model',
      params: { assetId: '28' },
      query: { courseUuid: 'course_x', kpId: '8', q: '滑块' },
    })
    expect(contextBackRoute({ from: 'chapter', courseUuid: 'course_x', kpId: 8 })).toEqual({
      name: 'learn-chapter',
      params: { courseUuid: 'course_x', kpId: '8' },
    })
    expect(contextBackRoute({ from: 'task' })).toEqual({ name: 'learn-tasks' })
  })

  it('normalizes catalog filters and drops unknown keys', () => {
    const filter = normalizeCatalogFilter('experiment_type=kinematics&knowledge_point_id=8&evil=1')
    expect(filter).toBe('knowledge_point_id=8&experiment_type=kinematics')
    expect(catalogQueryFromRoute({ experiment_type: 'kinematics', difficulty: 'basic' })).toEqual({
      experiment_type: 'kinematics',
      difficulty: 'basic',
    })
    expect(contextBackRoute({ from: 'catalog', filter })).toEqual({
      name: 'studio-experiments',
      query: { knowledge_point_id: '8', experiment_type: 'kinematics' },
    })
  })

  it('only accepts same-site new-route redirects', () => {
    expect(safeRedirect('/learn/courses?x=1')).toBe('/learn/courses?x=1')
    expect(safeRedirect('/teach/classes/1?tab=students')).toBe('/teach/classes/1?tab=students')
    expect(safeRedirect('https://evil.example/learn')).toBeNull()
    expect(safeRedirect('//evil.example/learn')).toBeNull()
    expect(safeRedirect('/courses')).toBeNull()
    expect(safeRedirect('/learn#hash')).toBeNull()
  })
})
