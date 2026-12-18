/** 路由身份策略（纯函数）：默认入口与受限路由重定向，前端只做展示保护，权限仍以后端为准。 */
export type AppRole = 'student' | 'teacher' | 'admin' | string | null | undefined

export type HomeRouteName = 'teach' | 'learn-courses'

export interface RouteAccessMeta {
  teacher?: boolean
  admin?: boolean
}

export function isTeacherRole(role: AppRole): boolean {
  return role === 'teacher' || role === 'admin'
}

export function homeRouteForRole(role: AppRole): HomeRouteName {
  return isTeacherRole(role) ? 'teach' : 'learn-courses'
}

/** 返回应重定向到的路由名；有权访问返回 null。 */
export function deniedRouteForMeta(meta: RouteAccessMeta, role: AppRole): HomeRouteName | null {
  if (meta.admin && role !== 'admin') return isTeacherRole(role) ? 'teach' : 'learn-courses'
  if (meta.teacher && !isTeacherRole(role)) return 'learn-courses'
  return null
}
