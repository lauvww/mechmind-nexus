<script setup lang="ts">
/** 登录 / 注册页。 */
import { reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { useAuthStore } from '@/stores/auth'

const auth = useAuthStore()
const router = useRouter()
const route = useRoute()

const mode = ref<'login' | 'register'>('login')
const form = reactive({ account: '', password: '', username: '' })

async function submit(): Promise<void> {
  if (!form.account || !form.password) {
    ElMessage.warning(mode.value === 'login' ? '请填写邮箱或用户名与密码' : '请填写邮箱与密码')
    return
  }
  try {
    if (mode.value === 'login') {
      await auth.login(form.account, form.password)
    } else {
      if (!validateRegister()) return
      await auth.register(form.account.trim(), form.password, form.username.trim())
    }
  } catch {
    // 具体原因由 http 拦截器统一提示；不要让失败请求变成未捕获异常。
    return
  }
  ElMessage.success(mode.value === 'login' ? '登录成功' : '注册成功')
  const redirect = (route.query.redirect as string) || '/courses'
  router.push(redirect)
}

function switchMode(): void {
  mode.value = mode.value === 'login' ? 'register' : 'login'
  form.password = ''
  // 登录用户名不是邮箱；切到注册时不能原样当成邮箱提交。
  if (mode.value === 'register' && !form.account.includes('@')) form.account = ''
}

const EMAIL_RE = /^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$/

function validateRegister(): boolean {
  if (!EMAIL_RE.test(form.account.trim())) {
    ElMessage.warning('请输入有效的邮箱地址')
    return false
  }
  if (form.password.length < 8) {
    ElMessage.warning('密码至少 8 位')
    return false
  }
  if (new TextEncoder().encode(form.password).length > 72) {
    ElMessage.warning('密码过长，请控制在 72 个字节以内')
    return false
  }
  if (form.username.trim() && form.username.includes('@')) {
    ElMessage.warning('用户名不能包含 @')
    return false
  }
  return true
}
</script>

<template>
  <div class="login-page">
    <div class="login-card">
      <div class="hero">
        <div class="logo">智</div>
        <h1>机理智枢</h1>
        <p class="mm-muted">
          面向机械类专业的课程学习与能力训练<br />
          课程 · 资源 · 练习 · 答疑
        </p>
        <ul class="features">
          <li>按课程进度组织学习内容</li>
          <li>讲义、导图与练习集中管理</li>
          <li>学习中的问题随时提问</li>
        </ul>
      </div>

      <div class="form">
        <h2>{{ mode === 'login' ? '登录' : '注册' }}</h2>
        <el-form label-position="top" @submit.prevent="submit">
          <el-form-item v-if="mode === 'register'" label="用户名">
            <el-input v-model="form.username" placeholder="用于登录和显示的名称" maxlength="60" />
          </el-form-item>
          <el-form-item :label="mode === 'register' ? '邮箱' : '邮箱或用户名'">
            <el-input
              v-model="form.account"
              :placeholder="mode === 'register' ? 'you@example.edu.cn' : '输入邮箱或用户名'"
              autocomplete="username"
              @keyup.enter="submit"
            />
          </el-form-item>
          <el-form-item label="密码">
            <el-input
              v-model="form.password"
              type="password"
              show-password
              maxlength="128"
              :placeholder="mode === 'register' ? '至少 8 位' : '请输入密码'"
              autocomplete="current-password"
              @keyup.enter="submit"
            />
          </el-form-item>
          <el-button type="primary" class="submit" :loading="auth.loading" @click="submit">
            {{ mode === 'login' ? '登录' : '注册并登录' }}
          </el-button>
        </el-form>
        <div class="switch">
          <el-button text size="small" @click="switchMode">
            {{ mode === 'login' ? '还没有账号？去注册' : '已有账号？去登录' }}
          </el-button>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.login-page {
  min-height: 100vh;
  display: flex;
  align-items: center;
  justify-content: center;
  background: linear-gradient(135deg, #eef4ff 0%, #f7f8fb 55%, #eef7f2 100%);
  padding: 24px;
}

.login-card {
  display: grid;
  grid-template-columns: 1.15fr 1fr;
  width: min(920px, 100%);
  background: #fff;
  border-radius: 16px;
  box-shadow: 0 18px 60px rgba(15, 23, 42, 0.1);
  overflow: hidden;
}

.hero {
  padding: 40px 36px;
  background: linear-gradient(150deg, #1e3a8a, #1f6feb 60%, #0ea5a5);
  color: #fff;
}

.logo {
  width: 44px;
  height: 44px;
  border-radius: 12px;
  background: rgba(255, 255, 255, 0.18);
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 22px;
  font-weight: 700;
  margin-bottom: 18px;
}

.hero h1 {
  margin: 0 0 8px;
  font-size: 28px;
  letter-spacing: 1px;
}

.hero p {
  color: rgba(255, 255, 255, 0.82);
  margin: 0 0 22px;
  font-size: 13px;
}

.features {
  margin: 0;
  padding-left: 18px;
  font-size: 13px;
  color: rgba(255, 255, 255, 0.9);
  line-height: 2;
}

.form {
  padding: 40px 36px;
}

.form h2 {
  margin: 0 0 18px;
  font-size: 20px;
}

.submit {
  width: 100%;
  margin-top: 4px;
}

.switch {
  margin-top: 10px;
  text-align: center;
}

@media (max-width: 760px) {
  .login-card {
    grid-template-columns: 1fr;
  }
  .hero {
    display: none;
  }
}
</style>
