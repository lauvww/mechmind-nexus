/** 应用入口。 */
import { createApp } from 'vue'
import { createPinia } from 'pinia'
import ElementPlus from 'element-plus'
import zhCn from 'element-plus/es/locale/lang/zh-cn'
import 'element-plus/dist/index.css'
import * as ElementPlusIconsVue from '@element-plus/icons-vue'

import App from './App.vue'
import router from './router'
import { useAuthStore } from './stores/auth'
import './styles/main.css'

const app = createApp(App)

// 全局注册 Element Plus 图标（模板里直接写 <el-icon><Plus /></el-icon>）
for (const [name, component] of Object.entries(ElementPlusIconsVue)) {
  app.component(name, component)
}

app.use(createPinia())

// 401 统一处理：清 Pinia → 跳登录页（带 redirect，登录后回到原页）
window.addEventListener('mechmind:unauthorized', () => {
  const auth = useAuthStore()
  auth.logout()
  const current = router.currentRoute.value
  if (current.name !== 'login') {
    router.replace({ name: 'login', query: { redirect: current.fullPath } })
  }
})

app.use(router)
app.use(ElementPlus, { locale: zhCn })

// 启动时用 /auth/me 校正缓存角色：localStorage 里的 role 可以被随意改写，
// 而管理员可能已经改过这个账号的角色。
const auth = useAuthStore()
if (auth.isLoggedIn) {
  void auth.refresh()
}

app.mount('#app')
