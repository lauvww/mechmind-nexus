<script setup lang="ts">
/**
 * 主布局：左侧导航 + 顶栏 + 内容区。
 * 课程内的导航（学习资源/学习路径/练习测评/课程维护）在课程页里，这里只放全局入口。
 */
import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useAuthStore } from '@/stores/auth'

const auth = useAuthStore()
const route = useRoute()
const router = useRouter()

const activeMenu = computed(() => {
  // 三维模型是全局页（/assets），课程内二级页（knowledge/resources/…）统一高亮「课程」。
  if (route.path === '/assets' || route.path.startsWith('/assets')) return '/assets'
  if (route.path.startsWith('/courses')) return '/courses'
  if (route.path.startsWith('/experiments')) return '/experiments'
  if (route.path.startsWith('/teaching')) return '/teaching'
  if (route.path.startsWith('/cohorts')) return '/cohorts'
  if (route.path.startsWith('/my-tasks')) return '/my-tasks'
  if (route.path.startsWith('/wrong-questions')) return '/wrong-questions'
  if (route.path.startsWith('/assistant')) return '/assistant'
  if (route.path.startsWith('/runs')) return '/runs'
  if (route.path.startsWith('/admin')) return '/admin'
  return route.path
})

function logout(): void {
  auth.logout()
  router.push({ name: 'login' })
}
</script>

<template>
  <el-container class="layout">
    <el-aside width="212px" class="aside">
      <div class="brand">
        <span class="brand-mark">智</span>
        <div>
          <div class="brand-title">机理智枢</div>
          <div class="brand-sub">机械类专业学习平台</div>
        </div>
      </div>

      <el-menu :default-active="activeMenu" router class="menu">
        <el-menu-item index="/courses">
          <el-icon><Collection /></el-icon>
          <span>课程</span>
        </el-menu-item>
        <el-menu-item index="/experiments">
          <el-icon><Cpu /></el-icon>
          <span>虚拟实验中心</span>
        </el-menu-item>
        <el-menu-item v-if="auth.isTeacher" index="/teaching">
          <el-icon><School /></el-icon>
          <span>教学工作台</span>
        </el-menu-item>
        <el-menu-item v-if="!auth.isTeacher" index="/my-tasks">
          <el-icon><Tickets /></el-icon>
          <span>我的任务</span>
        </el-menu-item>
        <el-menu-item v-if="!auth.isTeacher" index="/wrong-questions">
          <el-icon><Notebook /></el-icon>
          <span>错题本</span>
        </el-menu-item>
        <el-menu-item v-if="auth.isAdmin" index="/cohorts">
          <el-icon><OfficeBuilding /></el-icon>
          <span>行政班管理</span>
        </el-menu-item>
        <el-menu-item index="/assets">
          <el-icon><Box /></el-icon>
          <span>三维模型</span>
        </el-menu-item>
        <el-menu-item index="/assistant">
          <el-icon><ChatDotRound /></el-icon>
          <span>学习助手</span>
        </el-menu-item>
        <el-menu-item v-if="auth.isAdmin" index="/runs">
          <el-icon><DataLine /></el-icon>
          <span>运行记录</span>
        </el-menu-item>
        <el-menu-item v-if="auth.isAdmin" index="/admin">
          <el-icon><Setting /></el-icon>
          <span>系统管理</span>
        </el-menu-item>
      </el-menu>
    </el-aside>

    <el-container>
      <el-header class="header">
        <div class="header-left mm-muted">
          面向机械类专业的课程学习与能力训练平台
        </div>
        <div class="header-right">
          <el-tag size="small" :type="auth.isAdmin ? 'danger' : auth.isTeacher ? 'warning' : 'info'">
            {{ auth.isAdmin ? '管理员' : auth.isTeacher ? '教师' : '学生' }}
          </el-tag>
          <span class="username">{{ auth.displayName }}</span>
          <el-button text size="small" @click="logout">退出</el-button>
        </div>
      </el-header>

      <el-main class="main">
        <RouterView />
      </el-main>
    </el-container>
  </el-container>
</template>

<style scoped>
.layout {
  height: 100vh;
}

.aside {
  background: #fff;
  border-right: 1px solid var(--mm-border);
  display: flex;
  flex-direction: column;
}

.brand {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 16px 16px 12px;
}

.brand-mark {
  width: 34px;
  height: 34px;
  border-radius: 9px;
  background: linear-gradient(135deg, #1f6feb, #4f46e5);
  color: #fff;
  font-weight: 700;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 17px;
}

.brand-title {
  font-weight: 600;
  font-size: 15px;
  line-height: 1.2;
}

.brand-sub {
  font-size: 11px;
  color: var(--mm-muted);
}

.menu {
  border-right: none;
}

.header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  background: #fff;
  border-bottom: 1px solid var(--mm-border);
  height: 52px;
}

.header-left {
  font-size: 13px;
}

.header-right {
  display: flex;
  align-items: center;
  gap: 10px;
}

.username {
  font-size: 13px;
}

.main {
  padding: 0;
  overflow-y: auto;
}
</style>
