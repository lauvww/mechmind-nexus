<script setup lang="ts">
/**
 * 引用列表组件：展示 citations（来源 id + 摘录 + 协议）。
 *
 * A3 要求"所有生成内容必须带 citations"，因此每个资源卡片与答疑答案
 * 都要渲染这个组件——它同时承担"可追溯"与"合规标注（license）"两个职责。
 */
import type { Citation } from '@/api/types'

defineProps<{
  citations: Citation[]
}>()
</script>

<template>
  <div v-if="citations.length" class="citations">
    <div class="citation-title">
      <el-icon><Link /></el-icon>
      <span>引用来源（{{ citations.length }}）</span>
    </div>
    <div v-for="item in citations" :key="item.chunk_id" class="citation">
      <div class="citation-head">
        <span class="index">[{{ item.index }}]</span>
        <span class="doc">{{ item.title }}</span>
        <el-tag v-if="item.license" size="small" effect="plain" type="info">
          {{ item.license }}
        </el-tag>
        <el-tag v-if="item.kp_title" size="small" effect="plain">{{ item.kp_title }}</el-tag>
        <span v-if="item.score !== undefined" class="mm-muted score">
          匹配度 {{ item.score.toFixed(2) }}
        </span>
      </div>
      <div class="mm-excerpt">{{ item.excerpt }}</div>
      <div class="mm-muted meta mm-mono">
        chunk #{{ item.chunk_id }} · 文档 #{{ item.document_id }}
        <span v-if="item.kp_id"> · 知识点 #{{ item.kp_id }}</span>
      </div>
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
