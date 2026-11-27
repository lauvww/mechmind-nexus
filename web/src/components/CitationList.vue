<script setup lang="ts">
/**
 * 引用列表组件：展示 citations（内容标题 + 摘录 + 所属课程/知识点/类型）。
 *
 * A3 要求"所有生成内容必须带 citations"，因此每个资源卡片与答疑答案
 * 都要渲染这个组件。知识库只存纯净知识内容，来源登记在语料台账，
 * 界面不再展示书名/授权标签。
 */
import type { Citation } from '@/api/types'

defineProps<{ citations: Citation[] }>()

const CONTENT_TYPE: Record<string, string> = {
  formula: '公式',
  example: '例题',
  reference: '参考',
}
</script>

<template>
  <div v-if="citations.length" class="citations">
    <div class="citation-title">
      <el-icon><Link /></el-icon>
      <span>参考内容（{{ citations.length }}）</span>
    </div>
    <div v-for="item in citations" :key="item.chunk_id" class="citation">
      <div class="citation-head">
        <span class="index">[{{ item.index }}]</span>
        <span class="doc">{{ item.title }}</span>
        <el-tag v-if="item.course_title" size="small" effect="plain" type="info">
          {{ item.course_title }}
        </el-tag>
        <el-tag v-if="item.kp_title" size="small" effect="plain">{{ item.kp_title }}</el-tag>
        <el-tag v-if="item.content_type && item.content_type !== 'text'" size="small" effect="plain">
          {{ CONTENT_TYPE[item.content_type] ?? item.content_type }}
        </el-tag>
      </div>
      <div class="mm-excerpt">{{ item.excerpt }}</div>
    </div>
  </div>
</template>

<style scoped>
.citations {
  margin-top: 10px;
}

.citation-title {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  font-weight: 600;
  margin-bottom: 6px;
}

.citation {
  border: 1px solid var(--mm-border);
  border-radius: 8px;
  padding: 8px 10px;
  margin-bottom: 8px;
  background: #fcfcfd;
}

.citation-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  font-size: 13px;
}

.index {
  font-family: 'JetBrains Mono', monospace;
  color: var(--mm-primary);
  font-weight: 600;
}

.doc {
  font-weight: 500;
}

.score {
  font-size: 11px;
}

.meta {
  font-size: 11px;
  margin-top: 4px;
}
</style>
