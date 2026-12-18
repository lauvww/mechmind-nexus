<script setup lang="ts">
/** 登录 / 注册：左侧机械线稿，右侧克制表单；支持同站新路由白名单回跳。 */
import { computed, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import { safeRedirect } from '@/utils/navigationContext'

const auth = useAuthStore()
const route = useRoute()
const router = useRouter()

const mode = ref<'login' | 'register'>('login')
const form = reactive({ account: '', password: '', username: '' })
const fieldError = ref('')
const formError = ref('')
const accepted = ref(false)

const EMAIL_RE = /^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$/

const title = computed(() => (mode.value === 'login' ? '登录机理智枢' : '注册学习账号'))

function readableAuthError(error: unknown): string {
  const candidate = error as { response?: { status?: number; data?: { message?: string } }; message?: string }
  const status = candidate?.response?.status
  if (status === 401) return '账号或密码不正确，请检查后重试。'
  if (status === 409) return '该邮箱已被注册，请直接登录。'
  if (status === 422) return candidate.response?.data?.message || '请检查填写的信息。'
  if (status === 429) return '尝试次数过多，请稍后再试。'
  return candidate?.response?.data?.message || '暂时无法完成，请稍后再试。'
}

function switchMode(): void {
  mode.value = mode.value === 'login' ? 'register' : 'login'
  form.password = ''
  formError.value = ''
  fieldError.value = ''
  accepted.value = false
  if (mode.value === 'register' && !form.account.includes('@')) form.account = ''
}

function validate(): boolean {
  fieldError.value = ''
  if (!form.account.trim() || !form.password) {
    fieldError.value = mode.value === 'login' ? '请填写账号和密码。' : '请填写邮箱和密码。'
    return false
  }
  if (mode.value === 'register') {
    if (!EMAIL_RE.test(form.account.trim())) {
      fieldError.value = '请输入有效的邮箱地址。'
      return false
    }
    if (form.password.length < 8) {
      fieldError.value = '密码至少 8 位。'
      return false
    }
    if (new TextEncoder().encode(form.password).length > 72) {
      fieldError.value = '密码过长，请控制在 72 个字节以内。'
      return false
    }
    if (form.username.trim() && form.username.includes('@')) {
      fieldError.value = '用户名不能包含 @。'
      return false
    }
    if (!accepted.value) {
      fieldError.value = '请确认已了解账号用于本平台学习记录。'
      return false
    }
  }
  return true
}

async function submit(): Promise<void> {
  formError.value = ''
  if (!validate()) return
  try {
    if (mode.value === 'login') {
      await auth.login(form.account.trim(), form.password)
    } else {
      await auth.register(form.account.trim(), form.password, form.username.trim())
    }
  } catch (error) {
    formError.value = readableAuthError(error)
    return
  }
  const redirect = safeRedirect(route.query.redirect)
  if (redirect) {
    await router.push(redirect)
    return
  }
  await router.push({ name: auth.isTeacher ? 'teach' : 'learn-courses' })
}
</script>

<template>
  <div class="login-page">
    <section class="login-art" aria-hidden="true">
      <div class="art-brand">
        <span class="brand-mark">智</span>
        <span>机理智枢 · MechMind Nexus</span>
      </div>
      <svg class="art-svg" viewBox="0 0 520 360" fill="none" stroke="currentColor" stroke-width="1.4">
        <defs>
          <pattern id="fine-grid" width="24" height="24" patternUnits="userSpaceOnUse">
            <path d="M24 0H0V24" stroke="currentColor" stroke-opacity="0.14" stroke-width="0.6" />
          </pattern>
        </defs>
        <rect x="0" y="0" width="520" height="360" fill="url(#fine-grid)" />
        <circle cx="170" cy="182" r="118" stroke-opacity="0.35" />
        <circle cx="170" cy="182" r="86" stroke-opacity="0.7" />
        <circle cx="170" cy="182" r="46" />
        <circle cx="170" cy="182" r="14" />
        <g stroke-opacity="0.8">
          <path d="M170 64v30M170 270v30M52 182h30M258 182h30" />
          <path d="M170 112l-8 10h16l-8-10Z" />
          <path d="M170 252l-8-10h16l-8 10Z" />
          <path d="M162 182l10-8v16l-10-8Z" />
        </g>
        <path d="M258 122h132a28 28 0 0 1 28 28v84a28 28 0 0 1-28 28H258" stroke-opacity="0.55" />
        <path d="M286 146h94M286 176h112M286 206h84M286 236h100" stroke-opacity="0.45" />
        <circle cx="313" cy="146" r="4" />
        <circle cx="371" cy="176" r="4" />
        <circle cx="342" cy="206" r="4" />
        <circle cx="389" cy="236" r="4" />
        <path d="M304 182h46v52h-46z" stroke-opacity="0.5" />
        <path d="M304 182l14-12h18l14 12" stroke-opacity="0.5" />
        <path d="M327 234v26" stroke-opacity="0.5" />
      </svg>
      <div class="art-caption">
        <h1>面向机械专业的学习与实验平台</h1>
        <p>课程资料、知识检索、三维观察与虚拟实验在同一入口中衔接。</p>
      </div>
    </section>

    <main class="login-form-wrap">
      <div class="form-card">
        <div class="mobile-brand">
          <span class="brand-mark">智</span>
          <span>机理智枢</span>
        </div>
        <h2>{{ title }}</h2>
        <p class="form-sub">{{ mode === 'login' ? '使用邮箱或用户名登录。' : '使用邮箱注册，创建后自动登录。' }}</p>

        <form class="login-form" novalidate @submit.prevent="submit">
          <label v-if="mode === 'register'" class="field">
            <span class="field-label">用户名</span>
            <el-input
              v-model="form.username"
              size="large"
              autocomplete="nickname"
              maxlength="60"
              placeholder="用于显示"
            />
          </label>
          <label class="field">
            <span class="field-label">{{ mode === 'register' ? '邮箱' : '邮箱或用户名' }}</span>
            <el-input
              v-model="form.account"
              size="large"
              :autocomplete="mode === 'login' ? 'username' : 'email'"
              :placeholder="mode === 'register' ? 'name@example.edu.cn' : '输入邮箱或用户名'"
            />
          </label>
          <label class="field">
            <span class="field-label">密码</span>
            <el-input
              v-model="form.password"
              size="large"
              type="password"
              show-password
              maxlength="128"
              :autocomplete="mode === 'login' ? 'current-password' : 'new-password'"
              :placeholder="mode === 'register' ? '至少 8 位' : '请输入密码'"
            />
          </label>
          <label v-if="mode === 'register'" class="agree">
            <el-checkbox v-model="accepted">我已了解账号用于保存学习与提交记录</el-checkbox>
          </label>

          <div v-if="fieldError || formError" class="form-error" role="alert">
            {{ formError || fieldError }}
          </div>

          <el-button
            type="primary"
            native-type="submit"
            class="submit-btn"
            :loading="auth.loading"
          >
            {{ mode === 'login' ? '登录' : '注册并登录' }}
          </el-button>
        </form>

        <div class="switch-row">
          <span class="mm-muted">{{ mode === 'login' ? '还没有账号？' : '已有账号？' }}</span>
          <el-button link type="primary" @click="switchMode">
            {{ mode === 'login' ? '去注册' : '去登录' }}
          </el-button>
        </div>
      </div>
    </main>
  </div>
</template>

<style scoped>
.login-page {
  min-height: 100dvh;
  display: grid;
  grid-template-columns: minmax(380px, 1.08fr) minmax(380px, 0.92fr);
  background: var(--mm-bg);
}

.login-art {
  position: relative;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  padding: 40px 48px;
  background: var(--mm-surface);
  border-right: 1px solid var(--mm-border);
  color: var(--mm-text-secondary);
  overflow: hidden;
}

.art-brand {
  display: inline-flex;
  align-items: center;
  gap: 10px;
  font-size: 13px;
  font-weight: 600;
  color: var(--mm-text-secondary);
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

.art-svg {
  width: 100%;
  max-width: 560px;
  align-self: center;
  color: var(--mm-text-muted);
  margin: 12px 0;
}

.art-caption h1 {
  margin: 0 0 8px;
  font-size: clamp(22px, 2.2vw, 30px);
  font-weight: 600;
  color: var(--mm-text);
}

.art-caption p {
  margin: 0;
  max-width: 420px;
  color: var(--mm-text-secondary);
  font-size: 13.5px;
  line-height: 1.7;
}

.login-form-wrap {
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 32px 24px;
}

.form-card {
  width: min(400px, 100%);
  background: var(--mm-surface);
  border: 1px solid var(--mm-border);
  border-radius: var(--mm-radius-panel);
  padding: 32px;
}

.mobile-brand {
  display: none;
  align-items: center;
  gap: 10px;
  font-weight: 600;
  margin-bottom: 24px;
}

.form-card h2 {
  margin: 0 0 6px;
  font-size: 22px;
  font-weight: 600;
}

.form-sub {
  margin: 0 0 24px;
  color: var(--mm-text-secondary);
  font-size: 13px;
}

.login-form {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.field {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.field-label {
  font-size: 13px;
  font-weight: 500;
  color: var(--mm-text-secondary);
}

.field :deep(.el-input__wrapper) {
  min-height: 44px;
  padding: 0 12px;
}

.field :deep(.el-input__inner) {
  font-size: 14px;
}

.agree {
  margin-top: -4px;
}

.form-error {
  padding: 9px 12px;
  border-radius: 6px;
  border: 1px solid var(--mm-danger-border);
  background: var(--mm-danger-bg);
  color: var(--mm-danger);
  font-size: 12.5px;
  line-height: 1.5;
}

.submit-btn {
  height: 44px;
  width: 100%;
  font-size: 14px;
  margin-top: 2px;
}

.switch-row {
  margin-top: 16px;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
  font-size: 13px;
}

@media (max-width: 860px) {
  .login-page {
    grid-template-columns: 1fr;
  }
  .login-art {
    display: none;
  }
  .login-form-wrap {
    align-items: flex-start;
    padding: 48px 16px;
  }
  .mobile-brand {
    display: flex;
  }
  .form-card {
    padding: 24px 20px;
    border: none;
    background: transparent;
  }
}
</style>
