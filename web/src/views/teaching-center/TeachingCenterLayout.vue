<script setup lang="ts">
/**
 * 三维教学中心统一外层布局：模型探索 / 虚拟实验 / 我的实验，以及教师管理入口。
 * 实验运行工作区不套用本布局，保持独立三栏工作区。
 */
import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useAuthStore } from '@/stores/auth'

const auth = useAuthStore()
const route = useRoute()
const router = useRouter()

interface CenterTab {
  name: string
  label: string
  admin?: boolean
}

const primaryTabs: CenterTab[] = [
  { name: 'tc-models', label: '模型探索' },
  { name: 'tc-experiments', label: '虚拟实验' },
  { name: 'tc-history', label: '我的实验' },
]
const manageTabs: CenterTab[] = [
  { name: 'tc-manage-models', label: '模型管理', admin: true },
  { name: 'tc-manage-experiments', label: '实验管理', admin: true },
]

const activeTab = computed(() => {
  const path = route.path
  if (path.startsWith('/teaching-center/manage/models')) return 'tc-manage-models'
  if (path.startsWith('/teaching-center/manage/experiments')) return 'tc-manage-experiments'
  if (path.startsWith('/teaching-center/history')) return 'tc-history'
  if (path.startsWith('/teaching-center/experiments')) return 'tc-experiments'
  return 'tc-models'
})

const visibleManageTabs = computed(() => (auth.isTeacher ? manageTabs : []))

function goTab(name: string): void {
  if (route.name === name) return
  void router.push({ name })
}
</script>

<template>
  <div class="tc-shell">
    <header class="tc-header">
      <div class="tc-title">
        <h1>三维教学中心</h1>
        <span class="tc-subtitle">机械结构观察 · 运动演示 · 虚拟实验</span>
      </div>
      <nav class="tc-tabs" aria-label="三维教学中心导航">
        <button
          v-for="tab in primaryTabs"
          :key="tab.name"
          type="button"
          class="tc-tab"
          :class="{ active: activeTab === tab.name }"
          @click="goTab(tab.name)"
        >
          {{ tab.label }}
        </button>
        <span v-if="visibleManageTabs.length" class="tc-divider" aria-hidden="true"></span>
        <span v-if="visibleManageTabs.length" class="tc-manage-label">教师管理</span>
        <button
          v-for="tab in visibleManageTabs"
          :key="tab.name"
          type="button"
          class="tc-tab manage"
          :class="{ active: activeTab === tab.name }"
          @click="goTab(tab.name)"
        >
          {{ tab.label }}
        </button>
      </nav>
    </header>
    <div class="tc-body">
      <RouterView />
    </div>
  </div>
</template>

<style scoped>
.tc-shell {
  display: flex;
  flex-direction: column;
  min-height: calc(100vh - 52px);
  background: #f5f7fb;
}

.tc-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 18px;
  flex-wrap: wrap;
  padding: 12px 22px;
  background: #fff;
  border-bottom: 1px solid var(--mm-border);
}

.tc-title {
  display: flex;
  align-items: baseline;
  gap: 10px;
  flex-wrap: wrap;
}

.tc-title h1 {
  margin: 0;
  font-size: 18px;
  letter-spacing: 0.3px;
}

.tc-subtitle {
  font-size: 12px;
  color: #64748b;
}

.tc-tabs {
  display: flex;
  align-items: center;
  gap: 4px;
  flex-wrap: wrap;
}

.tc-tab {
  border: none;
  background: transparent;
  padding: 7px 14px;
  border-radius: 8px;
  font-size: 13px;
  font-weight: 600;
  color: #475569;
  cursor: pointer;
  transition: background 0.15s, color 0.15s;
}

.tc-tab:hover {
  background: #f1f5f9;
  color: #0f172a;
}

.tc-tab.active {
  background: #eff6ff;
  color: #1d4ed8;
}

.tc-tab.manage {
  font-size: 12.5px;
  font-weight: 500;
}

.tc-divider {
  width: 1px;
  height: 18px;
  background: #e2e8f0;
  margin: 0 6px;
}

.tc-manage-label {
  font-size: 11.5px;
  color: #94a3b8;
  margin-right: 2px;
}

.tc-body {
  flex: 1;
  min-height: 0;
}
</style>
