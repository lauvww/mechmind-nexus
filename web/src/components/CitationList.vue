<script setup lang="ts">
/**
 * 引用列表组件：展示 citations（内容标题 + 摘录 + 所属课程/知识点/类型）。
 *
 * 生成内容必须带 citations，因此每个资源卡片与答疑答案
 * 都要渲染这个组件。知识库只存纯净知识内容，来源登记在语料台账，
 * 界面不再展示书名/授权标签。
 *
 * **默认折叠**：一份资源常有 6 条引用、每条摘录 400 字，展开后比正文还长，
 * 会把真正要看的正文（图文讲义、思维导图）挤到屏幕外。用原生
 * ``<details>`` 而不是自建开关：键盘可操作、读屏可朗读，也不需要维护
 * 展开状态。折叠状态由浏览器保留，切换资源/重新生成时不会被强制收起。
 */
import type { Citation } from '@/api/types'

withDefaults(
  defineProps<{
    citations: Citation[]
    /** 由对话传入的稳定锚点前缀（不含编号）。 */
    idPrefix?: string
    activeIndex?: number | null
  }>(),
  { idPrefix: undefined, activeIndex: null },
)

const CONTENT_TYPE: Record<string, string> = {
  formula: '公式',
  example: '例题',
  reference: '参考',
}
</script>

<template>
  <details v-if="citations.length" class="citations">
    <summary class="citation-title">
      <el-icon class="title-icon"><Link /></el-icon>
      <span class="title-text">参考内容（{{ citations.length }}）</span>
      <span class="mm-muted title-hint">点击展开</span>
    </summary>
    <div class="citation-body">
      <div
        v-for="item in citations"
        :id="idPrefix ? `${idPrefix}-${item.index}` : undefined"
        :key="`${item.chunk_id}-${item.index}`"
        class="citation"
        :class="{ 'is-active': activeIndex === item.index }"
      >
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
  </details>
</template>

<style scoped>
.citations {
  margin-top: 10px;
  border: 1px solid var(--mm-border);
  border-radius: 8px;
  background: var(--mm-surface);
}

.citation-title {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 7px 10px;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  user-select: none;
  /* 去掉浏览器默认三角，用自绘箭头保持与站内其他折叠块一致 */
  list-style: none;
}

/* Safari 仍会渲染默认 marker，单独关掉 */
.citation-title::-webkit-details-marker {
  display: none;
}

.citation-title::after {
  content: '';
  margin-left: auto;
  width: 6px;
  height: 6px;
  border-right: 1.5px solid var(--mm-muted);
  border-bottom: 1.5px solid var(--mm-muted);
  transform: rotate(-45deg);
  transition: transform 0.15s ease;
}

details[open] .citation-title::after {
  transform: rotate(45deg);
}

.title-icon {
  color: var(--mm-muted);
}

.title-text {
  color: var(--mm-text);
}

.title-hint {
  font-weight: 400;
}

details[open] .title-hint {
  display: none;
}

/* 展开后也限高：引用全文可能上千字，不能让它把页面推到几屏之外 */
.citation-body {
  max-height: 340px;
  overflow-y: auto;
  padding: 0 10px 10px;
  border-top: 1px dashed var(--mm-border);
}

.citation {
  border: 1px solid var(--mm-border);
  border-radius: 8px;
  padding: 8px 10px;
  margin-top: 8px;
  background: var(--mm-fill-color-lighter);
}

.citation-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  font-size: 13px;
}

.index {
  font-family: var(--mm-font-mono);
  color: var(--mm-primary);
  font-weight: 600;
}

.doc {
  font-weight: 500;
}

.citation.is-active {
  border-color: var(--mm-primary);
  background: var(--mm-primary-soft);
}
</style>
