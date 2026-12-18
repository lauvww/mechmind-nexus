<script setup lang="ts">
/** 全局分组导航：学习 / 三维教学 / 教学管理 / 系统管理。 */
import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useAuthStore } from '@/stores/auth'

const props = defineProps<{ collapsed?: boolean }>()
const emit = defineEmits<{ (e: 'navigate'): void }>()

const auth = useAuthStore()
const route = useRoute()
const router = useRouter()

interface NavItem {
  label: string
  name: string
  path: string
  icon: string
}

interface NavGroup {
  label: string
  items: NavItem[]
}

const groups = computed<NavGroup[]>(() => {
  const list: NavGroup[] = [
    {
      label: '学习',
      items: [
        { label: '课程', name: 'learn-courses', path: '/learn/courses', icon: 'Collection' },
        ...(!auth.isTeacher
          ? [
              { label: '我的任务', name: 'learn-tasks', path: '/learn/tasks', icon: 'Tickets' },
              { label: '错题本', name: 'learn-mistakes', path: '/learn/mistakes', icon: 'Notebook' },
            ]
          : []),
        { label: '学习助手', name: 'learn-assistant', path: '/learn/assistant', icon: 'ChatDotRound' },
      ],
    },
    {
      label: '三维教学',
      items: [
        { label: '模型探索', name: 'studio-models', path: '/studio/models', icon: 'Box' },
        { label: '虚拟实验', name: 'studio-experiments', path: '/studio/experiments', icon: 'Cpu' },
        { label: '我的实验', name: 'studio-history', path: '/studio/history', icon: 'Timer' },
      ],
    },
  ]
  if (auth.isTeacher) {
    list.push({
      label: '教学管理',
      items: [
        { label: '教学工作台', name: 'teach', path: '/teach', icon: 'School' },
        { label: '模型管理', name: 'teach-models', path: '/teach/models', icon: 'SetUp' },
        { label: '实验管理', name: 'teach-experiments', path: '/teach/experiments', icon: 'Operation' },
      ],
    })
  }
  if (auth.isAdmin) {
    list.push({
      label: '系统管理',
      items: [
        { label: '行政班与学期', name: 'system-cohorts', path: '/system/cohorts', icon: 'OfficeBuilding' },
        { label: '系统设置', name: 'system-settings', path: '/system/settings', icon: 'Setting' },
        { label: '运行记录', name: 'system-runs', path: '/system/runs', icon: 'DataLine' },
      ],
    })
  }
  return list
})

const activeNav = computed(() => String(route.meta.nav ?? ''))

function isActive(item: NavItem): boolean {
  if (activeNav.value) return activeNav.value === item.name
  return route.path === item.path || route.path.startsWith(`${item.path}/`)
}

function go(item: NavItem): void {
  if (route.name !== item.name) void router.push({ name: item.name })
  emit('navigate')
}
</script>

<template>
  <nav class="app-nav" :class="{ collapsed }" aria-label="主导航">
    <div v-for="group in groups" :key="group.label" class="nav-group">
      <div v-if="!collapsed" class="nav-group-label">{{ group.label }}</div>
      <div v-else class="nav-group-rule" aria-hidden="true"></div>
      <el-tooltip
        v-for="item in group.items"
        :key="item.name"
        :content="item.label"
        placement="right"
        :disabled="!collapsed"
        :show-after="300"
      >
        <button
          type="button"
          class="nav-item"
          :class="{ active: isActive(item) }"
          :aria-current="isActive(item) ? 'page' : undefined"
          :aria-label="item.label"
          @click="go(item)"
        >
          <el-icon :size="20" class="nav-icon"><component :is="item.icon" /></el-icon>
          <span v-if="!collapsed" class="nav-label">{{ item.label }}</span>
        </button>
      </el-tooltip>
    </div>
  </nav>
</template>

<style scoped>
.app-nav {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 8px 10px 16px;
  overflow-y: auto;
  flex: 1;
  min-height: 0;
}

.app-nav.collapsed {
  padding: 8px 8px 16px;
  align-items: stretch;
}

.nav-group {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.nav-group-label {
  padding: 4px 10px 4px;
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.08em;
  color: var(--mm-nav-text);
  text-transform: uppercase;
}

.nav-group-rule {
  height: 1px;
  background: var(--mm-nav-hover);
  margin: 4px 8px 6px;
}

.nav-item {
  position: relative;
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  height: 40px;
  padding: 0 10px;
  border: none;
  border-radius: 6px;
  background: transparent;
  color: var(--mm-nav-text);
  font-size: 14px;
  font-weight: 500;
  text-align: left;
  cursor: pointer;
  transition:
    background-color var(--mm-duration-fast) var(--mm-ease-standard),
    color var(--mm-duration-fast) var(--mm-ease-standard);
}

.collapsed .nav-item {
  justify-content: center;
  padding: 0;
}

.nav-item:hover {
  background: var(--mm-nav-hover);
  color: var(--mm-nav-text-active);
}

.nav-item.active {
  background: var(--mm-nav-hover);
  color: var(--mm-nav-text-active);
  font-weight: 600;
}

.nav-item.active::before {
  content: '';
  position: absolute;
  left: 0;
  top: 9px;
  bottom: 9px;
  width: 3px;
  border-radius: 0 3px 3px 0;
  background: var(--mm-accent-on-dark);
}

.collapsed .nav-item.active::before {
  left: -4px;
}

.nav-icon {
  flex: none;
}

.nav-label {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
</style>
