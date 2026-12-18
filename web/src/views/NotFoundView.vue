<script setup lang="ts">
import { useRouter } from 'vue-router'

const router = useRouter()
</script>

<template>
  <div class="not-found">
    <el-result icon="warning" title="404" sub-title="页面不存在或已移除">
      <template #extra>
        <el-button type="primary" @click="router.push({ name: 'courses' })">返回课程</el-button>
      </template>
    </el-result>
  </div>
</template>

<style scoped>
.not-found {
  padding: 60px 20px;
}
</style>
