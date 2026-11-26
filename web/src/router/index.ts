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
        path: 'courses/:courseUuid',
        name: 'course-detail',
        component: () => import('@/views/CourseDetailView.vue'),
        meta: { title: '课程详情' },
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
        path: 'courses/:courseUuid/tutor',
        name: 'tutor',
        component: () => import('@/views/TutorView.vue'),
        meta: { title: '智能辅导' },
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
        path: 'profile',
        name: 'profile',
        component: () => import('@/views/ProfileView.vue'),
        meta: { title: '学习情况' },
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
      {
        path: 'profile/me',
        redirect: '/profile',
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
  const auth = useAuthStore()
  if (to.meta.public) {
    return true
  }
  // 同时看 token：computed 不会因 localStorage 变化而重算，
  // 只依赖 auth.isLoggedIn 会让"token 已失效但缓存里还有 user"通过守卫。
  if (!auth.isLoggedIn || !getToken()) {
    return { name: 'login', query: { redirect: to.fullPath } }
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
