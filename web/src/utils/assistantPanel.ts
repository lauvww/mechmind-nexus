import { ref } from 'vue'

/**
 * 章节学习页右侧 AI 助教面板的开合状态。
 *
 * 放在模块作用域而不是组件内：路由切换章节时 App.vue 用 `:key="$route.fullPath"`
 * 强制重建页面组件，组件内状态会丢——学生一边看知识点一边问，换一章面板就没了。
 */
export const assistantPanelOpen = ref(false)
