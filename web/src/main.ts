/** 应用入口：主题变量、Element Plus、路由与认证初始化。 */
import { createApp } from 'vue'
import { createPinia } from 'pinia'
import ElementPlus from 'element-plus'
import zhCn from 'element-plus/es/locale/lang/zh-cn'
import 'element-plus/dist/index.css'
import * as ElementPlusIconsVue from '@element-plus/icons-vue'

import App from './App.vue'
import router from './router'
import { useAuthStore } from './stores/auth'
import { safeRedirect } from './utils/navigationContext'
import './styles/tokens.css'
import './styles/element-theme.css'
import './styles/main.css'

const app = createApp(App)

for (const [name, component] of Object.entries(ElementPlusIconsVue)) {
  app.component(name, component)
}

app.use(createPinia())

// 401 统一处理：清 Pinia 与令牌 → 跳登录页，仅携带新路由白名单内的回跳地址。
window.addEventListener('mechmind:unauthorized', () => {
  const auth = useAuthStore()
  auth.logout()
  if (router.currentRoute.value.name !== 'login') {
    const current = router.currentRoute.value.fullPath
    const redirect = safeRedirect(current)
    void router.replace({ name: 'login', query: redirect ? { redirect } : undefined })
  }
})

app.use(router)
app.use(ElementPlus, { locale: zhCn })

const auth = useAuthStore()
if (auth.isLoggedIn) {
  void auth.ensureVerified()
}

app.mount('#app')
