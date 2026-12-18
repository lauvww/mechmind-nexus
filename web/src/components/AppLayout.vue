<script setup lang="ts">
/**
 * 常规应用布局：深色分组导航 + 56px 顶栏 + 内容区。
 * 阅读与工程工作区默认折叠为 64px 图标栏；<1024px 自动收起，<768px 改抽屉。
 */
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import AppNav from '@/components/AppNav.vue'
import { useAuthStore } from '@/stores/auth'
import * as authApi from '@/api/auth'

const auth = useAuthStore()
const route = useRoute()
const router = useRouter()

const COLLAPSE_KEY = 'mm_nav_collapsed'
const collapsed = ref(localStorage.getItem(COLLAPSE_KEY) === '1')
const manualExpand = ref(false)
const mobileOpen = ref(false)
const viewportWidth = ref(typeof window === 'undefined' ? 1440 : window.innerWidth)

const isMobile = computed(() => viewportWidth.value < 768)
const isSmall = computed(() => viewportWidth.value < 1024)
const routeCollapsed = computed(() => Boolean(route.meta.collapsedNav))
const effectiveCollapsed = computed(() => {
  if (isSmall.value) return true
  if (routeCollapsed.value) return !manualExpand.value
  return collapsed.value
})

function updateWidth(): void {
  viewportWidth.value = window.innerWidth
  if (viewportWidth.value >= 768) mobileOpen.value = false
}

onMounted(() => window.addEventListener('resize', updateWidth))
onBeforeUnmount(() => window.removeEventListener('resize', updateWidth))

watch(
  () => route.fullPath,
  () => {
    manualExpand.value = false
    mobileOpen.value = false
  },
)

function toggleCollapse(): void {
  if (routeCollapsed.value) {
    manualExpand.value = !manualExpand.value
    return
  }
  collapsed.value = !collapsed.value
  localStorage.setItem(COLLAPSE_KEY, collapsed.value ? '1' : '0')
}

const roleLabel = computed(() => {
  if (auth.isAdmin) return '管理员'
  if (auth.isTeacher) return '教师'
  return '学生'
})

const initial = computed(() => {
  const name = auth.displayName || '我'
  return name.slice(0, 1).toUpperCase()
})

const currentTitle = computed(() => String(route.meta.title ?? '机理智枢'))
const navGroup = computed(() => String(route.meta.navGroup ?? ''))
const workspaceMode = computed(() => Boolean(route.meta.workspace))
const fullBleed = computed(() => Boolean(route.meta.fullBleed))

// 修改密码
const passwordDialog = ref(false)
const passwordSaving = ref(false)
const passwordForm = reactive({ old: '', next: '', confirm: '' })
const passwordError = ref('')

function openPasswordDialog(): void {
  passwordForm.old = ''
  passwordForm.next = ''
  passwordForm.confirm = ''
  passwordError.value = ''
  passwordDialog.value = true
}

async function submitPassword(): Promise<void> {
  passwordError.value = ''
  if (!passwordForm.old || !passwordForm.next) {
    passwordError.value = '请填写当前密码和新密码。'
    return
  }
  if (passwordForm.next.length < 8) {
    passwordError.value = '新密码至少 8 位。'
    return
  }
  if (passwordForm.next !== passwordForm.confirm) {
    passwordError.value = '两次输入的新密码不一致。'
    return
  }
  passwordSaving.value = true
  try {
    await authApi.changePassword(passwordForm.old, passwordForm.next)
    ElMessage.success('密码已修改')
    passwordDialog.value = false
  } catch (error) {
    passwordError.value = (error as Error).message || '修改失败，请稍后再试。'
  } finally {
    passwordSaving.value = false
  }
}

function handleAccountCommand(command: string): void {
  if (command === 'password') openPasswordDialog()
  if (command === 'logout') {
    auth.logout()
    void router.push({ name: 'login' })
  }
}
</script>

<template>
  <div class="app-shell" :class="{ 'is-mobile': isMobile }">
    <aside v-if="!isMobile" class="app-aside" :class="{ collapsed: effectiveCollapsed }">
      <div class="brand">
        <span class="brand-mark" aria-hidden="true">智</span>
        <div v-if="!effectiveCollapsed" class="brand-text">
          <div class="brand-title">机理智枢</div>
          <div class="brand-sub">机械专业教学平台</div>
        </div>
      </div>
      <AppNav :collapsed="effectiveCollapsed" />
      <button
        type="button"
        class="collapse-btn"
        :aria-label="effectiveCollapsed ? '展开导航' : '收起导航'"
        :title="effectiveCollapsed ? '展开导航' : '收起导航'"
        @click="toggleCollapse"
      >
        <el-icon :size="18"><Expand v-if="effectiveCollapsed" /><Fold v-else /></el-icon>
        <span v-if="!effectiveCollapsed">收起导航</span>
      </button>
    </aside>

    <el-drawer
      v-model="mobileOpen"
      direction="ltr"
      size="264px"
      :with-header="false"
      class="mobile-nav-drawer"
    >
      <div class="mobile-nav-head">
        <span class="brand-mark" aria-hidden="true">智</span>
        <span class="brand-title">机理智枢</span>
      </div>
      <AppNav @navigate="mobileOpen = false" />
    </el-drawer>

    <div class="app-column">
      <header class="app-topbar">
        <div class="topbar-left">
          <el-button
            v-if="isMobile"
            text
            class="icon-btn"
            aria-label="打开导航"
            @click="mobileOpen = true"
          >
            <el-icon :size="20"><Menu /></el-icon>
          </el-button>
          <div class="topbar-location">
            <span v-if="navGroup && !isMobile" class="topbar-group">{{ navGroup }}</span>
            <span v-if="workspaceMode || fullBleed || isMobile" class="topbar-title">{{ currentTitle }}</span>
          </div>
        </div>
        <div class="topbar-right">
          <el-dropdown trigger="click" @command="handleAccountCommand">
            <button type="button" class="account-trigger" aria-label="账户菜单">
              <span class="account-avatar" aria-hidden="true">{{ initial }}</span>
              <span class="account-meta">
                <span class="account-name">{{ auth.displayName }}</span>
                <span class="account-role">{{ roleLabel }}</span>
              </span>
              <el-icon :size="14"><ArrowDown /></el-icon>
            </button>
            <template #dropdown>
              <el-dropdown-menu>
                <el-dropdown-item command="password">
                  <el-icon><Lock /></el-icon> 修改密码
                </el-dropdown-item>
                <el-dropdown-item divided command="logout">
                  <el-icon><SwitchButton /></el-icon> 退出登录
                </el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
        </div>
      </header>

      <main class="app-main" :class="{ 'is-workspace': workspaceMode, 'is-fullbleed': fullBleed }">
        <RouterView />
      </main>
    </div>

    <el-dialog v-model="passwordDialog" title="修改密码" width="420px">
      <el-form label-position="top" @submit.prevent="submitPassword">
        <el-form-item label="当前密码">
          <el-input v-model="passwordForm.old" type="password" show-password autocomplete="current-password" />
        </el-form-item>
        <el-form-item label="新密码">
          <el-input v-model="passwordForm.next" type="password" show-password autocomplete="new-password" placeholder="至少 8 位" />
        </el-form-item>
        <el-form-item label="确认新密码">
          <el-input v-model="passwordForm.confirm" type="password" show-password autocomplete="new-password" />
        </el-form-item>
        <div v-if="passwordError" class="form-error" role="alert">{{ passwordError }}</div>
      </el-form>
      <template #footer>
        <el-button @click="passwordDialog = false">取消</el-button>
        <el-button type="primary" :loading="passwordSaving" @click="submitPassword">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.app-shell {
  display: flex;
  height: 100dvh;
  overflow: hidden;
  background: var(--mm-bg);
}

.app-aside {
  width: var(--mm-nav-width);
  flex: none;
  display: flex;
  flex-direction: column;
  background: var(--mm-nav-bg);
  color: var(--mm-nav-text);
  transition: width var(--mm-duration-base) var(--mm-ease-standard);
  z-index: var(--mm-z-nav);
}

.app-aside.collapsed {
  width: var(--mm-nav-collapsed-width);
}

.brand {
  display: flex;
  align-items: center;
  gap: 10px;
  height: var(--mm-topbar-height);
  padding: 0 14px;
  flex: none;
  border-bottom: 1px solid rgba(255, 255, 255, 0.08);
}

.collapsed .brand {
  justify-content: center;
  padding: 0;
}

.brand-mark {
  width: 32px;
  height: 32px;
  border-radius: 7px;
  background: var(--mm-primary);
  color: var(--mm-surface);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-weight: 700;
  font-size: 16px;
  flex: none;
}

.brand-title {
  font-size: 15px;
  font-weight: 600;
  color: var(--mm-surface);
  line-height: 1.2;
}

.brand-sub {
  font-size: 11px;
  color: var(--mm-nav-text);
  margin-top: 2px;
}

.collapse-btn {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  height: 42px;
  margin: 0 10px 10px;
  border: none;
  border-radius: 6px;
  background: transparent;
  color: var(--mm-nav-text);
  font-size: 13px;
  cursor: pointer;
  flex: none;
}

.collapsed .collapse-btn {
  margin: 0 8px 10px;
}

.collapse-btn:hover {
  background: var(--mm-nav-hover);
  color: var(--mm-surface);
}

.app-column {
  flex: 1;
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
}

.app-topbar {
  height: var(--mm-topbar-height);
  flex: none;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 0 20px;
  background: var(--mm-surface);
  border-bottom: 1px solid var(--mm-border);
  z-index: var(--mm-z-topbar);
}

.topbar-left {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.topbar-location {
  display: flex;
  align-items: baseline;
  gap: 8px;
  min-width: 0;
}

.topbar-group {
  font-size: 12px;
  color: var(--mm-text-muted);
}

.topbar-title {
  font-size: 15px;
  font-weight: 600;
  color: var(--mm-text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.topbar-right {
  display: flex;
  align-items: center;
  gap: 8px;
  flex: none;
}

.account-trigger {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  border: none;
  background: transparent;
  padding: 4px 6px;
  border-radius: 6px;
  cursor: pointer;
  color: var(--mm-text);
}

.account-trigger:hover {
  background: var(--mm-hover-bg);
}

.account-avatar {
  width: 30px;
  height: 30px;
  border-radius: 50%;
  background: var(--mm-primary-soft);
  color: var(--mm-primary-active);
  font-size: 13px;
  font-weight: 700;
  display: inline-flex;
  align-items: center;
  justify-content: center;
}

.account-meta {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  line-height: 1.25;
}

.account-name {
  font-size: 13px;
  font-weight: 600;
  color: var(--mm-text);
  max-width: 120px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.account-role {
  font-size: 11px;
  color: var(--mm-text-muted);
}

.app-main {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  background: var(--mm-bg);
}

.app-main.is-workspace {
  overflow: hidden;
}

.mobile-nav-head {
  display: flex;
  align-items: center;
  gap: 10px;
  height: var(--mm-topbar-height);
  padding: 0 14px;
  border-bottom: 1px solid var(--mm-border);
}

.mobile-nav-head .brand-title {
  color: var(--mm-text);
}

:global(.mobile-nav-drawer .el-drawer__body) {
  padding: 0;
  background: var(--mm-nav-bg);
  display: flex;
  flex-direction: column;
}

:global(.mobile-nav-drawer .app-nav) {
  flex: 1;
  min-height: 0;
}

.form-error {
  padding: 8px 10px;
  border-radius: 6px;
  background: var(--mm-danger-bg);
  border: 1px solid var(--mm-danger-border);
  color: var(--mm-danger);
  font-size: 12.5px;
}

@media (max-width: 768px) {
  .app-topbar {
    padding: 0 10px;
  }
  .account-meta {
    display: none;
  }
}
</style>
