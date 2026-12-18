/** 路由：守卫 + 角色控制。 */
import { createRouter, createWebHashHistory, type RouteRecordRaw } from 'vue-router'
import { getToken } from '@/api/http'
import { useAuthStore } from '@/stores/auth'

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
      { path: '', redirect: '/courses' },
      {
        path: 'courses',
        name: 'courses',
        component: () => import('@/views/CoursesView.vue'),
        meta: { title: '课程' },
      },
      {
        // 课程学习首页：学生视角的学习中心。维护能力在 /manage，两个入口分开。
        path: 'courses/:courseUuid',
        name: 'course-detail',
        component: () => import('@/views/CourseDetailView.vue'),
        meta: { title: '课程学习' },
      },
      {
        // 课程维护：仅课程负责人/管理员（守卫 + 后端 ensure_can_edit 双重校验）。
        path: 'courses/:courseUuid/manage',
        name: 'course-manage',
        component: () => import('@/views/CourseManageView.vue'),
        meta: { title: '课程维护', teacher: true },
      },
      {
        // 章节学习工作区：课程下的章级知识点学习页。
        path: 'courses/:courseUuid/chapters/:knowledgePointId',
        name: 'chapter-learn',
        component: () => import('@/views/KnowledgePointLearnView.vue'),
        meta: { title: '章节学习' },
      },
      {
        path: 'courses/:courseUuid/knowledge',
        name: 'knowledge',
        component: () => import('@/views/KnowledgeView.vue'),
        meta: { title: '课程资料', teacher: true },
      },
      {
        path: 'courses/:courseUuid/resources',
        name: 'resources',
        component: () => import('@/views/ResourcesView.vue'),
        meta: { title: '学习资源' },
      },
      {
        path: 'courses/:courseUuid/paths',
        name: 'paths',
        component: () => import('@/views/PathsView.vue'),
        meta: { title: '学习路径' },
      },
      {
        path: 'courses/:courseUuid/assess',
        name: 'assess',
        component: () => import('@/views/AssessView.vue'),
        meta: { title: '练习测评' },
      },
      {
        // 三维教学中心：模型探索、虚拟实验、我的实验与教师管理统一入口。
        path: 'teaching-center',
        component: () => import('@/views/teaching-center/TeachingCenterLayout.vue'),
        children: [
          { path: '', redirect: '/teaching-center/models' },
          {
            path: 'models',
            name: 'tc-models',
            component: () => import('@/views/teaching-center/ModelExploreView.vue'),
            meta: { title: '模型探索' },
          },
          {
            path: 'models/:assetId(\\d+)',
            name: 'tc-model-detail',
            component: () => import('@/views/teaching-center/ModelExploreView.vue'),
            meta: { title: '模型探索' },
          },
          {
            path: 'experiments',
            name: 'tc-experiments',
            component: () => import('@/views/teaching-center/ExperimentCatalogView.vue'),
            meta: { title: '虚拟实验' },
          },
          {
            path: 'history',
            name: 'tc-history',
            component: () => import('@/views/teaching-center/ExperimentHistoryView.vue'),
            meta: { title: '我的实验' },
          },
          {
            path: 'manage/models',
            name: 'tc-manage-models',
            component: () => import('@/views/teaching-center/management/ModelManageView.vue'),
            meta: { title: '模型资源管理', teacher: true },
          },
          {
            path: 'manage/experiments',
            name: 'tc-manage-experiments',
            component: () => import('@/views/teaching-center/management/ExperimentManageView.vue'),
            meta: { title: '实验配置管理', teacher: true },
          },
        ],
      },
      {
        // 实验运行工作区保持独立布局，URL 仍归属三维教学中心。
        path: 'teaching-center/experiments/:experimentId(\\d+)/run',
        name: 'tc-experiment-run',
        component: () => import('@/views/ExperimentWorkspaceView.vue'),
        meta: { title: '虚拟实验工作区' },
      },
      {
        // 教师教学工作台：默认当前学期教学班，管理教学任务、批改与学习分析。
        path: 'teaching',
        name: 'teaching',
        component: () => import('@/views/TeachingDashboardView.vue'),
        meta: { title: '教学工作台', teacher: true },
      },
      {
        path: 'teaching/classes/:offeringId',
        name: 'teaching-class',
        component: () => import('@/views/TeachingClassView.vue'),
        meta: { title: '教学班', teacher: true },
      },
      {
        path: 'teaching/classes/:offeringId/tasks/new',
        name: 'teaching-task-new',
        component: () => import('@/views/TeachingTaskView.vue'),
        meta: { title: '新建教学任务', teacher: true },
      },
      {
        path: 'teaching/classes/:offeringId/tasks/:taskId',
        name: 'teaching-task-edit',
        component: () => import('@/views/TeachingTaskView.vue'),
        meta: { title: '编辑教学任务', teacher: true },
      },
      {
        path: 'teaching/submissions/:submissionId',
        name: 'teaching-submission',
        component: () => import('@/views/TeachingSubmissionView.vue'),
        meta: { title: '作业批改', teacher: true },
      },
      {
        path: 'cohorts',
        name: 'cohorts',
        component: () => import('@/views/CohortManagementView.vue'),
        meta: { title: '行政班管理', admin: true },
      },
      {
        path: 'my-tasks',
        name: 'my-tasks',
        component: () => import('@/views/MyTasksView.vue'),
        meta: { title: '我的任务' },
      },
      {
        path: 'wrong-questions',
        name: 'wrong-questions',
        component: () => import('@/views/WrongQuestionsView.vue'),
        meta: { title: '错题本' },
      },
      {
        path: 'wrong-questions/:wrongId',
        name: 'wrong-question-detail',
        component: () => import('@/views/WrongQuestionDetailView.vue'),
        meta: { title: '错题详情' },
      },
      {
        // 学习助手是全局页：检索整个语料库，不绑定课程。
        path: 'assistant',
        name: 'assistant',
        component: () => import('@/views/AssistantView.vue'),
        meta: { title: '学习助手' },
      },
      {
        path: 'runs',
        name: 'runs',
        component: () => import('@/views/RunsView.vue'),
        meta: { title: '运行记录', admin: true },
      },
      {
        path: 'admin',
        name: 'admin',
        component: () => import('@/views/AdminView.vue'),
        meta: { title: '系统管理', admin: true },
      },
    ],
  },
  {
    path: '/:pathMatch(.*)*',
    name: 'not-found',
    component: () => import('@/views/NotFoundView.vue'),
    meta: { title: '页面不存在' },
  },
]

const router = createRouter({
  history: createWebHashHistory(),
  routes,
  scrollBehavior(to, from, savedPosition) {
    if (savedPosition) return savedPosition
    if (to.path === from.path) return false
    return { top: 0 }
  },
})

router.beforeEach((to) => {
  const auth = useAuthStore()
  if (to.meta.public) {
    return true
  }
  // 同时看 token：computed 不会因 localStorage 变化而重算，
  // 只依赖 auth.isLoggedIn 会让"token 已失效但缓存里还有 user"通过守卫。
  if (!auth.isLoggedIn || !getToken()) {
    return { name: 'login' }
  }
  if (to.meta.admin && !auth.isAdmin) {
    return { name: 'courses' }
  }
  if (to.meta.teacher && !auth.isTeacher) {
    return { name: 'courses' }
  }
  return true
})

router.afterEach((to) => {
  const title = (to.meta.title as string | undefined) ?? ''
  document.title = title ? `${title} · 机理智枢` : '机理智枢'
})

export default router
