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
        // 三维模型只有这一个入口（侧边栏），不依赖课程上下文，列表取全库已发布资产。
        path: 'assets',
        name: 'assets3d-all',
        component: () => import('@/views/Assets3DView.vue'),
        meta: { title: '三维模型' },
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
  { path: '/:pathMatch(.*)*', redirect: '/courses' },
]

const router = createRouter({
  history: createWebHashHistory(),
  routes,
})

router.beforeEach((to) => {
  // 整页加载没有来源页时，入口固定课程页；应用内从侧边栏进入三维模型
  // 时 history.state.back 已有来源，不受影响。
  if (to.name === 'assets3d-all' && !window.history.state?.back) {
    return { name: 'courses' }
  }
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
