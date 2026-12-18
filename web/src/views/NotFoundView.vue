<script setup lang="ts">
/** 新系统 404：不保留旧路径别名或 hash 转换，也不泄露受限内容。 */
import { useRouter } from 'vue-router'

const router = useRouter()
</script>

<template>
  <div class="not-found">
    <div class="not-found-card">
      <div class="code mm-mono" aria-hidden="true">404</div>
      <h1>页面不存在</h1>
      <p>该地址可能已变更或输入有误。请从下方返回可用的学习入口。</p>
      <div class="actions">
        <el-button type="primary" @click="router.push({ name: 'learn-courses' })">前往课程目录</el-button>
        <el-button @click="router.push({ name: 'login' })">前往登录</el-button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.not-found {
  min-height: 100dvh;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  background: var(--mm-bg);
}

.not-found-card {
  width: min(440px, 100%);
  padding: 32px;
  background: var(--mm-surface);
  border: 1px solid var(--mm-border);
  border-radius: var(--mm-radius-panel);
  text-align: center;
}

.code {
  font-size: 44px;
  font-weight: 700;
  color: var(--mm-border);
  letter-spacing: 0.08em;
  line-height: 1;
  margin-bottom: 14px;
}

.not-found-card h1 {
  margin: 0 0 8px;
  font-size: 22px;
  font-weight: 600;
}

.not-found-card p {
  margin: 0 0 20px;
  color: var(--mm-text-secondary);
  font-size: 13.5px;
  line-height: 1.7;
}

.actions {
  display: flex;
  justify-content: center;
  gap: 8px;
  flex-wrap: wrap;
}
</style>
