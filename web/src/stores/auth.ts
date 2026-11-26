/**
 * 认证状态（Pinia）。
 *
 * 角色守卫需要"当前用户角色"，因此这里同时持久化 user 到 localStorage，
 * 刷新页面时先用缓存渲染再用 /auth/me 校正，避免白屏闪烁。
 */
import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import * as authApi from '@/api/auth'
import { clearToken, getToken, setToken, USER_KEY } from '@/api/http'
import type { Course, Role, User } from '@/api/types'
import { useCourseStore } from '@/stores/course'

export const useAuthStore = defineStore('auth', () => {
  const user = ref<User | null>(readCachedUser())
  const loading = ref(false)

  // 必须同时有 token 和 user：只有缓存的 user（token 已过期被清）时，
  // 界面会显示"已登录"，但所有请求都 401。
  const isLoggedIn = computed(() => Boolean(user.value) && Boolean(getToken()))
  const role = computed<Role>(() => user.value?.role ?? 'student')
  const isTeacher = computed(() => role.value === 'teacher' || role.value === 'admin')
  const isAdmin = computed(() => role.value === 'admin')
  const displayName = computed(() => user.value?.username || user.value?.email || '未登录')

  /** 与后端 ensure_can_edit 对齐：管理员，或课程负责人。 */
  function canEditCourse(course: Course | null | undefined): boolean {
    return isAdmin.value || Boolean(course?.owner_id && course.owner_id === user.value?.id)
  }

  function readCachedUser(): User | null {
    try {
      const raw = localStorage.getItem(USER_KEY)
      return raw ? (JSON.parse(raw) as User) : null
    } catch {
      return null
    }
  }

  function persist(next: User | null): void {
    user.value = next
    if (next) {
      localStorage.setItem(USER_KEY, JSON.stringify(next))
    } else {
      localStorage.removeItem(USER_KEY)
    }
  }

  async function login(identifier: string, password: string): Promise<void> {
    loading.value = true
    try {
      const result = await authApi.login(identifier, password)
      setToken(result.access_token)
      persist(result.user)
      useCourseStore().reset()
    } finally {
      loading.value = false
    }
  }

  async function register(email: string, password: string, username: string): Promise<void> {
    loading.value = true
    try {
      const result = await authApi.register(email, password, username)
      setToken(result.access_token)
      persist(result.user)
      useCourseStore().reset()
    } finally {
      loading.value = false
    }
  }

  /** 用后端数据校正本地缓存（角色可能被管理员改过）。 */
  async function refresh(): Promise<void> {
    try {
      const me = await authApi.fetchMe()
      persist(me)
    } catch {
      // 令牌失效时 axios 拦截器已处理跳转
    }
  }

  function logout(): void {
    clearToken()
    persist(null)
    useCourseStore().reset()
  }

  return {
    user,
    loading,
    isLoggedIn,
    role,
    isTeacher,
    isAdmin,
    displayName,
    canEditCourse,
    login,
    register,
    refresh,
    logout,
  }
})
