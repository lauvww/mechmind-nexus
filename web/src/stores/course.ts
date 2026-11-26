/** 课程状态：缓存当前课程详情，避免多个子页面重复请求。 */
import { defineStore } from 'pinia'
import { ref } from 'vue'
import * as api from '@/api/courses'
import type { Course, CourseDetail } from '@/api/types'

export const useCourseStore = defineStore('course', () => {
  const courses = ref<Course[]>([])
  const current = ref<CourseDetail | null>(null)
  const loading = ref(false)

  async function loadCourses(params?: { status?: string; mine?: boolean }): Promise<void> {
    loading.value = true
    try {
      courses.value = await api.listCourses(params)
    } finally {
      loading.value = false
    }
  }

  async function loadCourse(courseUuid: string, force = false): Promise<CourseDetail> {
    if (!force && current.value?.course.course_uuid === courseUuid) {
      return current.value
    }
    // 先清掉上一门课：否则加载新课程期间，旧课程会被当成当前课程渲染，
    // 发布/编辑按钮还可能拿新路由 uuid 配旧状态发请求。
    if (current.value?.course.course_uuid !== courseUuid) {
      current.value = null
    }
    loading.value = true
    try {
      current.value = await api.getCourse(courseUuid)
      return current.value
    } finally {
      loading.value = false
    }
  }

  async function refreshCurrent(): Promise<void> {
    if (current.value) {
      await loadCourse(current.value.course.course_uuid, true)
    }
  }

  function reset(): void {
    current.value = null
    courses.value = []
  }

  return { courses, current, loading, loadCourses, loadCourse, refreshCurrent, reset }
})
