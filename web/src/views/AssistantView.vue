<script setup lang="ts">
/** 全局学习助手：对话为主，学习情况按需从右侧抽屉查看。 */
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import * as mech from '@/api/mechmind'
import * as learningApi from '@/api/learning'
import type { Profile } from '@/api/types'
import AssistantChat from '@/components/AssistantChat.vue'
import { readContext } from '@/utils/navigationContext'

const DIMENSIONS = [
  { key: 'knowledge_base', label: '知识基础', hint: '已掌握的课程与先修内容' },
  { key: 'cognitive_style', label: '认知风格', hint: '偏好的理解与练习方式' },
  { key: 'pace', label: '学习节奏', hint: '可投入时间与推进速度' },
  { key: 'goal', label: '学习目标', hint: '课程通过、技能提升或项目实践' },
  { key: 'weaknesses', label: '薄弱环节', hint: '需要额外支持的知识点' },
  { key: 'interests', label: '兴趣方向', hint: '愿意深入探索的主题' },
]

const route = useRoute()
const profile = ref<Profile | null>(null)
const profileOpen = ref(false)
const profileLoading = ref(false)
const context = ref<{ courseUuid?: string; kpId?: number; courseName?: string; chapterLabel?: string }>({})
let profilePollTimer: number | undefined

onMounted(async () => {
  await Promise.all([loadProfile(), loadContext()])
})

async function loadProfile(): Promise<void> {
  profileLoading.value = true
  try {
    profile.value = await mech.getLearningProfile()
  } catch {
    // 画像读取失败不影响对话
  } finally {
    profileLoading.value = false
  }
}

async function loadContext(): Promise<void> {
  const ctx = readContext(route.query)
  if (!ctx.courseUuid) return
  try {
    const overview = await learningApi.getLearningOverview(ctx.courseUuid)
    const chapter = ctx.kpId ? overview.chapters.find((row) => row.kp_id === ctx.kpId) : undefined
    context.value = {
      courseUuid: ctx.courseUuid,
      kpId: chapter ? ctx.kpId : undefined,
      courseName: overview.course.name,
      chapterLabel: chapter ? `${chapter.title}` : undefined,
    }
  } catch {
    context.value = {}
  }
}

function dimensionValue(key: string): string[] {
  const value = profile.value?.dimensions?.[key]
  if (Array.isArray(value)) return value.filter(Boolean)
  if (typeof value === 'string' && value.trim()) return [value]
  return []
}

const knownCount = computed(
  () => DIMENSIONS.filter((dim) => dimensionValue(dim.key).length > 0).length,
)

function applyProfile(payload: {
  dimensions: Record<string, string | string[]>
  confidence: Record<string, number>
}): void {
  profile.value = { exists: true, dimensions: payload.dimensions, confidence: payload.confidence }
}

/** 服务端表示画像仍在后台抽取时，有限轮询；只以真实接口返回为准。 */
async function pollProfileUntilChanged(): Promise<void> {
  const before = JSON.stringify(profile.value?.dimensions ?? {})
  if (profilePollTimer) window.clearTimeout(profilePollTimer)
  let attempts = 0
  const tick = async (): Promise<void> => {
    attempts += 1
    await loadProfile()
    if (JSON.stringify(profile.value?.dimensions ?? {}) !== before) return
    if (attempts < 8) profilePollTimer = window.setTimeout(() => void tick(), 1500)
  }
  profilePollTimer = window.setTimeout(() => void tick(), 1500)
}

watch(profileOpen, (open) => {
  if (open) void loadProfile()
})
</script>

<template>
  <div class="assistant-page">
    <header class="assistant-top">
      <div>
        <h1 class="assistant-title">学习助手</h1>
        <p class="assistant-sub">跨课程答疑，回答会标明课程参考内容；学习情况可随时查看。</p>
      </div>
      <el-button @click="profileOpen = true">
        <el-icon><User /></el-icon>
        学习情况
        <span v-if="knownCount" class="known-count">{{ knownCount }}/6</span>
      </el-button>
    </header>

    <AssistantChat
      :course-uuid="context.courseUuid"
      :kp-id="context.kpId ?? null"
      :course-name="context.courseName"
      :chapter-label="context.chapterLabel"
      @profile-updated="applyProfile"
      @profile-pending="pollProfileUntilChanged"
    />

    <el-drawer v-model="profileOpen" title="学习情况" size="380px" direction="rtl">
      <div v-loading="profileLoading" class="profile-body">
        <p class="profile-note">
          助手会从你的提问与学习记录中了解这些信息；这里只展示当前真实记录，不生成分数或排名。
        </p>
        <div class="profile-count">已了解 {{ knownCount }} / 6 项</div>
        <section v-for="dim in DIMENSIONS" :key="dim.key" class="profile-section">
          <h3>{{ dim.label }}</h3>
          <div v-if="dimensionValue(dim.key).length" class="profile-values">
            <el-tag
              v-for="(value, index) in dimensionValue(dim.key)"
              :key="index"
              size="small"
              effect="plain"
            >
              {{ value }}
            </el-tag>
          </div>
          <p v-else class="profile-hint">{{ dim.hint }}</p>
        </section>
      </div>
    </el-drawer>
  </div>
</template>

<style scoped>
.assistant-page {
  height: 100%;
  min-height: 0;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  background: var(--mm-bg);
}

.assistant-top {
  flex: none;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 12px 20px;
  background: var(--mm-surface);
  border-bottom: 1px solid var(--mm-border);
}

.assistant-title {
  margin: 0 0 2px;
  font-size: 18px;
  font-weight: 600;
}

.assistant-sub {
  margin: 0;
  font-size: 12.5px;
  color: var(--mm-text-secondary);
}

.known-count {
  margin-left: 4px;
  font-size: 11.5px;
  color: var(--mm-text-muted);
  font-variant-numeric: tabular-nums;
}

.profile-body {
  padding: 0 2px 20px;
}

.profile-note {
  margin: 0 0 10px;
  padding: 9px 10px;
  border-radius: 6px;
  background: var(--mm-info-bg);
  border: 1px solid var(--mm-info-border);
  color: var(--mm-info);
  font-size: 12.5px;
  line-height: 1.65;
}

.profile-count {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--mm-text-secondary);
  margin-bottom: 4px;
}

.profile-section {
  padding: 12px 0;
  border-bottom: 1px solid var(--el-border-color-lighter);
}

.profile-section:last-child {
  border-bottom: none;
}

.profile-section h3 {
  margin: 0 0 6px;
  font-size: 13.5px;
  font-weight: 600;
}

.profile-values {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}

.profile-values :deep(.el-tag) {
  max-width: 100%;
  white-space: normal;
  height: auto;
  line-height: 1.5;
}

.profile-hint {
  margin: 0;
  font-size: 12px;
  color: var(--mm-text-muted);
}

@media (max-width: 760px) {
  .assistant-top {
    padding: 10px 12px;
    align-items: flex-start;
    flex-direction: column;
    gap: 8px;
  }
  .assistant-sub {
    display: none;
  }
}
</style>
