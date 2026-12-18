<script setup lang="ts">
/** 学生端三维教学资源卡片：真实 Manifest 能力标签 + 教学说明 + 资源角色。 */
import { computed } from 'vue'
import type { TeachingResourceItem } from '@/api/types'
import {
  TEACHING_ROLE_LABEL,
  TEACHING_ROLE_TONE,
  capabilityTags,
  hasAnyCapability,
  manifestCapabilities,
} from '@/utils/teachingResources'

const props = defineProps<{
  item: TeachingResourceItem
}>()

const emit = defineEmits<{
  (e: 'open', item: TeachingResourceItem): void
}>()

const capabilities = computed(() => manifestCapabilities(props.item.asset.manifest))
const tags = computed(() => capabilityTags(capabilities.value))
const openable = computed(() => hasAnyCapability(capabilities.value))
const roleLabel = computed(() => TEACHING_ROLE_LABEL[props.item.display_role] ?? props.item.display_role)
const roleTone = computed(() => TEACHING_ROLE_TONE[props.item.display_role] ?? 'info')
const summary = computed(() => {
  const note = (props.item.learning_note || '').trim()
  return note || '进入三维查看器观察模型结构与零件关系'
})

function open(): void {
  if (!openable.value) return
  emit('open', props.item)
}
</script>

<template>
  <article
    class="teaching-card"
    :class="{ clickable: openable }"
    role="button"
    :tabindex="openable ? 0 : -1"
    :aria-disabled="!openable"
    @click="open"
    @keydown.enter="open"
  >
    <div class="card-thumb" aria-hidden="true">
      <svg viewBox="0 0 64 64" class="cube-icon" fill="none" stroke="currentColor" stroke-width="2.2">
        <path d="M32 8 54 20v24L32 56 10 44V20L32 8Z" />
        <path d="M10 20l22 12 22-12M32 32v24" />
      </svg>
      <span class="thumb-badge">3D</span>
    </div>
    <div class="card-body">
      <div class="card-head">
        <h4 class="card-title">{{ item.asset.name }}</h4>
        <el-tag size="small" :type="roleTone" effect="plain">{{ roleLabel }}</el-tag>
      </div>
      <p class="card-note">{{ summary }}</p>
      <div v-if="tags.length" class="tag-row">
        <el-tag v-for="tag in tags" :key="tag" size="small" effect="plain" type="info">{{ tag }}</el-tag>
      </div>
      <div class="card-foot">
        <span v-if="openable" class="enter-hint">点击进入三维教学中心 →</span>
        <span v-else class="mm-muted">暂无可用三维演示</span>
      </div>
    </div>
  </article>
</template>

<style scoped>
.teaching-card {
  display: flex;
  flex-direction: column;
  border: 1px solid var(--mm-border);
  border-radius: 10px;
  background: #fff;
  overflow: hidden;
  transition: border-color 0.16s ease, box-shadow 0.16s ease, transform 0.16s ease;
}

.teaching-card.clickable {
  cursor: pointer;
}

.teaching-card.clickable:hover,
.teaching-card.clickable:focus-visible {
  border-color: var(--mm-primary);
  box-shadow: 0 6px 18px rgba(47, 107, 255, 0.12);
  transform: translateY(-1px);
  outline: none;
}

.card-thumb {
  position: relative;
  display: flex;
  align-items: center;
  justify-content: center;
  height: 108px;
  color: #4b6cb7;
  background: linear-gradient(135deg, #eef4ff 0%, #e7ecf7 55%, #f5f7fb 100%);
}

.cube-icon {
  width: 52px;
  height: 52px;
  opacity: 0.85;
}

.thumb-badge {
  position: absolute;
  right: 8px;
  top: 8px;
  padding: 1px 6px;
  border-radius: 4px;
  font-size: 10px;
  font-weight: 600;
  color: #fff;
  background: rgba(47, 107, 255, 0.85);
}

.card-body {
  display: flex;
  flex-direction: column;
  gap: 7px;
  padding: 10px 12px 11px;
  flex: 1;
}

.card-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
}

.card-title {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
  line-height: 1.4;
  color: var(--mm-text, #1f2937);
}

.card-note {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.55;
  color: #475569;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.tag-row {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}

.card-foot {
  margin-top: auto;
  padding-top: 2px;
  font-size: 12px;
}

.enter-hint {
  color: var(--mm-primary);
}
</style>
