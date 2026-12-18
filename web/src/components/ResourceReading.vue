<script setup lang="ts">
/**
 * 拓展阅读卡片：每条展示标题 / 推荐理由 / 来源，有合法外链时给"打开原文"按钮。
 */
import { computed } from 'vue'
import { normalizeReading, safeExternalUrl } from '@/utils/resourceContent'

const props = defineProps<{ content: Record<string, unknown> }>()

const reading = computed(() => normalizeReading(props.content))
const items = computed(() => reading.value.items)
const linkedCount = computed(() => items.value.filter((item) => safeExternalUrl(item.url)).length)
</script>

<template>
  <div class="reading-resource">
    <div class="reading-head">
      <span class="reading-title">推荐阅读</span>
      <span class="mm-muted">共 {{ items.length }} 条 · {{ linkedCount }} 条有原文链接</span>
    </div>

    <div class="reading-grid">
      <div v-for="(item, index) in items" :key="index" class="reading-card">
        <div class="card-top">
          <span class="reading-index">{{ String(index + 1).padStart(2, '0') }}</span>
          <span class="item-title">{{ item.title || '未命名材料' }}</span>
        </div>

        <div v-if="item.why" class="why">{{ item.why }}</div>

        <div class="card-foot">
          <div class="source">
            <el-icon><Reading /></el-icon>
            <span>{{ item.source || '来源未标注' }}</span>
          </div>
          <el-button
            v-if="safeExternalUrl(item.url)"
            size="small"
            type="primary"
            plain
            tag="a"
            :href="safeExternalUrl(item.url)"
            target="_blank"
            rel="noopener noreferrer"
          >
            打开原文
            <el-icon class="link-icon"><TopRight /></el-icon>
          </el-button>
          <span v-else class="mm-muted no-link">仅库内资料，无外链</span>
        </div>
      </div>
    </div>

    <el-empty v-if="!items.length" description="没有阅读条目" :image-size="60" />
  </div>
</template>

<style scoped>
.reading-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  margin-bottom: 10px;
}

.reading-title {
  font-weight: 600;
  font-size: 14px;
}

.reading-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(280px, 1fr));
  gap: 12px;
}

.reading-card {
  display: flex;
  flex-direction: column;
  gap: 8px;
  border: 1px solid var(--mm-border);
  border-radius: 8px;
  padding: 12px 14px;
  background: var(--mm-surface);
  transition: 0.15s;
}

.reading-card:hover {
  border-color: var(--mm-primary);
  box-shadow: 0 6px 18px rgba(31, 111, 235, 0.08);
}

.card-top {
  display: flex;
  align-items: flex-start;
  gap: 8px;
}

.reading-index {
  flex: 0 0 auto;
  font-family: 'JetBrains Mono', monospace;
  font-size: 11px;
  color: var(--mm-surface);
  background: var(--mm-primary);
  border-radius: 5px;
  padding: 2px 6px;
}

.item-title {
  font-weight: 600;
  font-size: 14px;
  line-height: 1.5;
}

.why {
  font-size: 13px;
  color: var(--mm-text-secondary);
  line-height: 1.65;
  display: -webkit-box;
  -webkit-line-clamp: 4;
  line-clamp: 4;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.card-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-top: auto;
  padding-top: 8px;
  border-top: 1px dashed var(--mm-border);
}

.source {
  display: flex;
  align-items: center;
  gap: 5px;
  font-size: 12px;
  color: var(--mm-muted);
  min-width: 0;
}

.source span {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.no-link {
  font-size: 12px;
}

.link-icon {
  margin-left: 2px;
}
</style>
