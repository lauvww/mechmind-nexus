/** 新路由合同（History 模式）：完整替换旧 hash 路由，不保留旧页面别名或兼容。 */
import { createRouter, createWebHistory, type RouteRecordRaw } from 'vue-router'
import { getToken } from '@/api/http'
import { useAuthStore } from '@/stores/auth'
import { deniedRouteForMeta, homeRouteForRole } from '@/utils/routeAccess'

declare module 'vue-router' {
  interface RouteMeta {
    public?: boolean
    title?: string
    nav?: string
    navGroup?: string
    teacher?: boolean
    admin?: boolean
    collapsedNav?: boolean
    workspace?: boolean
    fullBleed?: boolean
  }
}

const routes: RouteRecordRaw[] = [
  {
    path: '/login',
    name: 'login',
    component: () => import('@/views/LoginView.vue'),
    meta: { public: true, title: '登录' },
  },
  {
    path: '/',
    component: () => import('@/components/AppLayout.vue'),
    children: [
      {
        path: '',
        name: 'root',
        component: () => import('@/views/RootRedirectView.vue'),
        meta: { title: '首页' },
      },

      // ---------------------------- 学习 ----------------------------
      {
        path: 'learn/courses',
        name: 'learn-courses',
        component: () => import('@/views/CoursesView.vue'),
        meta: { title: '课程', nav: 'learn-courses', navGroup: '学习' },
      },
      {
        path: 'learn/courses/:courseUuid',
        name: 'learn-course',
        component: () => import('@/views/CourseDetailView.vue'),
        meta: { title: '课程学习', nav: 'learn-courses', navGroup: '学习' },
      },
      {
        path: 'learn/courses/:courseUuid/chapters/:kpId(\\d+)',
        name: 'learn-chapter',
        component: () => import('@/views/KnowledgePointLearnView.vue'),
        meta: {
          title: '章节阅读',
          nav: 'learn-courses',
          navGroup: '学习',
          collapsedNav: true,
          workspace: true,
          fullBleed: true,
        },
      },
      {
        path: 'learn/courses/:courseUuid/resources',
        name: 'learn-resources',
        component: () => import('@/views/ResourcesView.vue'),
        meta: { title: '学习资源', nav: 'learn-courses', navGroup: '学习' },
      },
      {
        path: 'learn/courses/:courseUuid/path',
        name: 'learn-path',
        component: () => import('@/views/PathsView.vue'),
        meta: { title: '学习路径', nav: 'learn-courses', navGroup: '学习' },
      },
      {
        path: 'learn/courses/:courseUuid/practice',
        name: 'learn-practice',
        component: () => import('@/views/AssessView.vue'),
        meta: { title: '练习测评', nav: 'learn-courses', navGroup: '学习' },
      },
      {
        path: 'learn/tasks',
        name: 'learn-tasks',
        component: () => import('@/views/MyTasksView.vue'),
        meta: { title: '我的任务', nav: 'learn-tasks', navGroup: '学习' },
      },
      {
        path: 'learn/tasks/:taskId(\\d+)',
        name: 'learn-task-detail',
        component: () => import('@/views/MyTasksView.vue'),
        meta: { title: '任务详情', nav: 'learn-tasks', navGroup: '学习' },
      },
      {
        path: 'learn/mistakes',
        name: 'learn-mistakes',
        component: () => import('@/views/WrongQuestionsView.vue'),
        meta: { title: '错题本', nav: 'learn-mistakes', navGroup: '学习' },
      },
      {
        path: 'learn/mistakes/:wrongId(\\d+)',
        name: 'learn-mistake-detail',
        component: () => import('@/views/WrongQuestionDetailView.vue'),
        meta: { title: '错题详情', nav: 'learn-mistakes', navGroup: '学习' },
      },
      {
        path: 'learn/assistant',
        name: 'learn-assistant',
        component: () => import('@/views/AssistantView.vue'),
        meta: { title: '学习助手', nav: 'learn-assistant', navGroup: '学习', workspace: true },
      },

      // ---------------------------- 三维教学 ----------------------------
      {
        path: 'studio/models',
        name: 'studio-models',
        component: () => import('@/views/studio/ModelWorkspaceView.vue'),
        meta: {
          title: '模型探索',
          nav: 'studio-models',
          navGroup: '三维教学',
          collapsedNav: true,
          workspace: true,
          fullBleed: true,
        },
      },
      {
        path: 'studio/models/:assetId(\\d+)',
        name: 'studio-model',
        component: () => import('@/views/studio/ModelWorkspaceView.vue'),
        meta: {
          title: '模型工作区',
          nav: 'studio-models',
          navGroup: '三维教学',
          collapsedNav: true,
          workspace: true,
          fullBleed: true,
        },
      },
      {
        path: 'studio/experiments',
        name: 'studio-experiments',
        component: () => import('@/views/studio/ExperimentCatalogView.vue'),
        meta: { title: '虚拟实验', nav: 'studio-experiments', navGroup: '三维教学' },
      },
      {
        path: 'studio/experiments/:experimentId(\\d+)/run',
        name: 'studio-experiment-run',
        component: () => import('@/views/ExperimentWorkspaceView.vue'),
        meta: {
          title: '虚拟实验工作区',
          nav: 'studio-experiments',
          navGroup: '三维教学',
          collapsedNav: true,
          workspace: true,
          fullBleed: true,
        },
      },
      {
        path: 'studio/history',
        name: 'studio-history',
        component: () => import('@/views/studio/ExperimentHistoryView.vue'),
        meta: { title: '我的实验', nav: 'studio-history', navGroup: '三维教学' },
      },

      // ---------------------------- 教学管理 ----------------------------
      {
        path: 'teach',
        name: 'teach',
        component: () => import('@/views/TeachingDashboardView.vue'),
        meta: { title: '教学工作台', nav: 'teach', navGroup: '教学管理', teacher: true },
      },
      {
        path: 'teach/classes/:offeringId(\\d+)',
        name: 'teach-class',
        component: () => import('@/views/TeachingClassView.vue'),
        meta: { title: '教学班', nav: 'teach', navGroup: '教学管理', teacher: true },
      },
      {
        path: 'teach/classes/:offeringId(\\d+)/tasks/new',
        name: 'teach-task-new',
        component: () => import('@/views/TeachingTaskView.vue'),
        meta: { title: '新建教学任务', nav: 'teach', navGroup: '教学管理', teacher: true },
      },
      {
        path: 'teach/classes/:offeringId(\\d+)/tasks/:taskId(\\d+)',
        name: 'teach-task-edit',
        component: () => import('@/views/TeachingTaskView.vue'),
        meta: { title: '编辑教学任务', nav: 'teach', navGroup: '教学管理', teacher: true },
      },
      {
        path: 'teach/submissions/:submissionId(\\d+)',
        name: 'teach-submission',
        component: () => import('@/views/TeachingSubmissionView.vue'),
        meta: { title: '批改与评分', nav: 'teach', navGroup: '教学管理', teacher: true },
      },
      {
        path: 'teach/courses/:courseUuid',
        name: 'teach-course',
        component: () => import('@/views/CourseManageView.vue'),
        meta: { title: '课程维护', nav: 'teach-courses', navGroup: '教学管理', teacher: true },
      },
      {
        path: 'teach/courses/:courseUuid/materials',
        name: 'teach-course-materials',
        component: () => import('@/views/KnowledgeView.vue'),
        meta: { title: '课程资料维护', nav: 'teach-courses', navGroup: '教学管理', teacher: true },
      },
      {
        path: 'teach/models',
        name: 'teach-models',
        component: () => import('@/views/teach/ModelManageView.vue'),
        meta: { title: '模型管理', nav: 'teach-models', navGroup: '教学管理', teacher: true },
      },
      {
        path: 'teach/models/new',
        name: 'teach-model-new',
        component: () => import('@/views/teach/ModelEditorView.vue'),
        meta: { title: '新增模型', nav: 'teach-models', navGroup: '教学管理', teacher: true },
      },
      {
        path: 'teach/models/:assetId(\\d+)/edit',
        name: 'teach-model-edit',
        component: () => import('@/views/teach/ModelEditorView.vue'),
        meta: { title: '编辑模型', nav: 'teach-models', navGroup: '教学管理', teacher: true },
      },
      {
        path: 'teach/experiments',
        name: 'teach-experiments',
        component: () => import('@/views/teach/ExperimentManageView.vue'),
        meta: { title: '实验管理', nav: 'teach-experiments', navGroup: '教学管理', teacher: true },
      },
      {
        path: 'teach/experiments/new',
        name: 'teach-experiment-new',
        component: () => import('@/views/teach/ExperimentEditorView.vue'),
        meta: { title: '新建实验', nav: 'teach-experiments', navGroup: '教学管理', teacher: true },
      },
      {
        path: 'teach/experiments/:experimentId(\\d+)/edit',
        name: 'teach-experiment-edit',
        component: () => import('@/views/teach/ExperimentEditorView.vue'),
        meta: { title: '编辑实验', nav: 'teach-experiments', navGroup: '教学管理', teacher: true },
      },

      // ---------------------------- 系统管理 ----------------------------
      {
        path: 'system/cohorts',
        name: 'system-cohorts',
        component: () => import('@/views/CohortManagementView.vue'),
        meta: { title: '行政班与学期', nav: 'system-cohorts', navGroup: '系统管理', admin: true },
      },
      {
        path: 'system/settings',
        name: 'system-settings',
        component: () => import('@/views/AdminView.vue'),
        meta: { title: '系统设置', nav: 'system-settings', navGroup: '系统管理', admin: true },
      },
      {
        path: 'system/runs',
        name: 'system-runs',
        component: () => import('@/views/RunsView.vue'),
        meta: { title: '运行记录', nav: 'system-runs', navGroup: '系统管理', admin: true },
      },
    ],
  },
  {
    path: '/:pathMatch(.*)*',
    name: 'not-found',
    component: () => import('@/views/NotFoundView.vue'),
    meta: { public: true, title: '页面不存在' },
  },
]

const router = createRouter({
  history: createWebHistory(),
  routes,
  scrollBehavior(to, from, savedPosition) {
    if (savedPosition) return savedPosition
    if (to.path === from.path) return false
    return { top: 0 }
  },
})

router.beforeEach(async (to) => {
  const auth = useAuthStore()
  if (to.meta.public) return true

  const redirect = to.fullPath && to.fullPath !== '/' ? { redirect: to.fullPath } : undefined
  if (!auth.isLoggedIn || !getToken()) {
    return { name: 'login', query: redirect }
  }
  // 受限页先校正身份，避免缓存角色先把管理内容闪出来。
  await auth.ensureVerified()
  if (!auth.isLoggedIn || !getToken()) {
    return { name: 'login', query: redirect }
  }
  if (to.name === 'root') {
    return { name: homeRouteForRole(auth.user?.role) }
  }
  const denied = deniedRouteForMeta(to.meta, auth.user?.role)
  if (denied) return { name: denied }
  return true
})

router.afterEach((to) => {
  const title = to.meta.title ?? ''
  document.title = title ? `${title} · 机理智枢` : '机理智枢'
})

export default router
