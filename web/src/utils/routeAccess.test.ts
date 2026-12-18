import { describe, expect, it } from 'vitest'
import { deniedRouteForMeta, homeRouteForRole } from './routeAccess'

describe('routeAccess', () => {
  it('lands students on courses and teachers/admins on teaching workbench', () => {
    expect(homeRouteForRole('student')).toBe('learn-courses')
    expect(homeRouteForRole('teacher')).toBe('teach')
    expect(homeRouteForRole('admin')).toBe('teach')
    expect(homeRouteForRole(null)).toBe('learn-courses')
  })

  it('enforces teacher and admin meta before page render, while backend still guards APIs', () => {
    expect(deniedRouteForMeta({ teacher: true }, 'student')).toBe('learn-courses')
    expect(deniedRouteForMeta({ teacher: true }, 'teacher')).toBeNull()
    expect(deniedRouteForMeta({ admin: true }, 'teacher')).toBe('teach')
    expect(deniedRouteForMeta({ admin: true }, 'student')).toBe('learn-courses')
    expect(deniedRouteForMeta({ admin: true }, 'admin')).toBeNull()
    expect(deniedRouteForMeta({}, 'student')).toBeNull()
  })
})
