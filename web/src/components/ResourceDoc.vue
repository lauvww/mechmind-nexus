<script setup lang="ts">
/**
 * 讲义资源卡片：标题 + 摘要 + 分节折叠面板（每节正文走 MarkdownView）。
 */
import { computed, ref, watch } from 'vue'
import MarkdownView from '@/components/MarkdownView.vue'
import { normalizeDoc } from '@/utils/resourceContent'

const props = defineProps<{ content: Record<string, unknown> }>()

/**
 * 分块正文本身以 Markdown 一级标题开头（`# 讲义名 · 第N章 …`），与卡片自己的
 * 小节标题重复；直接渲染会出现「标题下面又一个大标题」。这里把正文开头的
 * 一级标题行剥掉，同时把正文内的标题整体降两级，避免与小节标题抢层级。
 */
function withoutDuplicateHeading(body: string, heading: string): string {
  const lines = body.replace(/\r\n/g, '\n').split('\n')
  let start = 0
  while (start < lines.length && !lines[start].trim()) start += 1
  if (start < lines.length && /^#\s+/.test(lines[start].trim())) {
    const title = lines[start].trim().replace(/^#+\s*/, '').trim()
    const norm = (text: string) => text.replace(/\s+/g, '')
    if (!heading || norm(title).startsWith(norm(heading).slice(0, 12)) || norm(heading).includes(norm(title).slice(0, 12))) {
      start += 1
    }
  }
  const rest = lines.slice(start)
  // 正文里的 `##` 及更深标题统一降到 `####` 以下，只作为正文内的小标题
  const demoted = rest.map((line) => {
    const m = /^(#{2,6})\s+/.exec(line)
    if (!m) return line
    return `#${'#'.repeat(Math.min(6, m[1].length + 2))} ${line.slice(m[1].length).trim()}`
  })
  return demoted.join('\n').trim()
}

const doc = computed(() => normalizeDoc(props.content))
const sections = computed(() =>
  doc.value.sections
    .filter((section) => section.heading || section.body)
    .map((section, index) => ({ ...section, index, body: withoutDuplicateHeading(section.body, section.heading) })),
)
/** 默认展开第一节（短讲义全展开），用户可自行折叠。 */
const openPanels = ref<string[]>(['0'])

watch(
  sections,
  (rows) => {
    openPanels.value = rows.length <= 2 ? rows.map((_, index) => String(index)) : ['0']
  },
  { immediate: true },
)
</script>

<template>
  <div class="doc-resource">
    <div v-if="doc.summary" class="summary">
      <div class="summary-label">内容摘要</div>
      <div class="summary-text">{{ doc.summary }}</div>
    </div>

    <el-collapse v-if="sections.length" :model-value="openPanels" class="sections">
      <el-collapse-item
        v-for="(section, index) in sections"
        :key="index"
        :name="String(index)"
      >
        <template #title>
          <span class="section-index">{{ String(index + 1).padStart(2, '0') }}</span>
          <span class="section-heading">{{ section.heading || `第 ${index + 1} 节` }}</span>
        </template>
        <MarkdownView :content="section.body" />
      </el-collapse-item>
    </el-collapse>
    <el-empty v-else description="讲义没有分节内容" :image-size="60" />
  </div>
</template>

<style scoped>
.summary {
  border-left: 4px solid var(--mm-primary);
  background: linear-gradient(90deg, #f0f6ff 0%, #fafcff 100%);
  border-radius: 0 8px 8px 0;
  padding: 12px 14px;
  margin-bottom: 14px;
}

.summary-label {
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.08em;
  color: var(--mm-primary);
  margin-bottom: 4px;
}

.summary-text {
  font-size: 14px;
  line-height: 1.7;
}

.sections {
  border-top: none;
}

.section-index {
  font-family: 'JetBrains Mono', monospace;
  font-size: 11px;
  color: #fff;
  background: var(--mm-primary);
  border-radius: 4px;
  padding: 1px 6px;
  margin-right: 8px;
}

.section-heading {
  font-weight: 600;
  font-size: 14px;
}
</style>
