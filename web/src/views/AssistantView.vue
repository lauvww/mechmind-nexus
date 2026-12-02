<script setup lang="ts">
/**
 * 学习助手（整页）：左侧学习情况 + 右侧对话。
 *
 * 对话区是 ``AssistantChat`` 组件，与章节学习页的 AI 助教抽屉共用同一份实现。
 * 检索范围是整个语料库（所有已发布课程），页面不依赖 courseUuid；
 * 从课程页带过来的 course_uuid / kp_id 只作为检索加权与提问建议。
 */
import { computed, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import * as mech from '@/api/mechmind'
import * as learningApi from '@/api/learning'
import type { Profile } from '@/api/types'
import AssistantChat from '@/components/AssistantChat.vue'

const DIMENSIONS = [
  { key: 'knowledge_base', label: '知识基础', hint: '已掌握的课程与先修内容' },
  { key: 'cognitive_style', label: '认知风格', hint: '视觉型 / 动手型 / 阅读型…' },
  { key: 'pace', label: '学习节奏', hint: '每周可投入时间与推进速度' },
  { key: 'goal', label: '学习目标', hint: '课程通过 / 技能提升 / 项目实践…' },
  { key: 'weaknesses', label: '薄弱环节', hint: '需要额外支持的知识点' },
  { key: 'interests', label: '兴趣方向', hint: '愿意深入探索的主题' },
]

const route = useRoute()
const profile = ref<Profile | null>(null)
const profileOpen = ref(true)

interface AssistantContext {
  courseUuid: string
  kpId: number | null
  courseName: string
  chapterLabel: string
}
const context = ref<AssistantContext | null>(null)

onMounted(async () => {
  await Promise.all([loadProfile(), loadContext()])
})

/**
 * 课程/章节上下文：只作为检索加权与提问建议，检索范围始终是全部已发布课程。
 * 拿不到（课程不存在/无权限）时静默降级为纯全局问答。
 */
async function loadContext(): Promise<void> {
  const courseUuid = String(route.query.course_uuid ?? '')
  const kpId = Number(route.query.kp_id)
  if (!courseUuid) return
  try {
    // 上下文只是提示：用不带正文的学习概览拿课程名与章节标题，不下载整章正文
    const overview = await learningApi.getLearningOverview(courseUuid)
    const chapter = kpId > 0 ? overview.chapters.find((row) => row.kp_id === kpId) : undefined
    context.value = {
      courseUuid,
      kpId: chapter ? kpId : null,
      courseName: overview.course.name,
      chapterLabel: chapter ? `第 ${chapter.chapter_no} 章 · ${chapter.title}` : '',
    }
  } catch {
    context.value = null
  }
}

async function loadProfile(): Promise<void> {
  try {
    profile.value = await mech.getLearningProfile()
  } catch {
    // 读取失败不影响对话
  }
}

/**
 * 画像抽取在回答之后才落库时使用：有限轮询到变化为止。
 *
 * 只由服务端的 ``profile_pending`` 触发，不凭时间猜测；最多 8 次（约 12 秒），
 * 拿到不同结果就停，避免把轮询变成常驻请求。
 */
async function pollProfileUntilChanged(): Promise<void> {
  const before = JSON.stringify(profile.value?.dimensions ?? {})
  for (let attempt = 0; attempt < 8; attempt += 1) {
    await new Promise((resolve) => window.setTimeout(resolve, 1500))
    await loadProfile()
    if (JSON.stringify(profile.value?.dimensions ?? {}) !== before) return
  }
}

function applyProfile(payload: {
  dimensions: Record<string, string | string[]>
  confidence: Record<string, number>
}): void {
  profile.value = { exists: true, dimensions: payload.dimensions, confidence: payload.confidence }
}

function dimensionValue(key: string): string[] {
  const value = profile.value?.dimensions?.[key]
  if (Array.isArray(value)) return value
  if (typeof value === 'string' && value.trim()) return [value]
  return []
}

const knownCount = computed(
  () => DIMENSIONS.filter((dim) => dimensionValue(dim.key).length > 0).length,
)
</script>

<template>
  <div class="mm-page assistant-page">
    <header class="chat-head">
      <div class="head-main">
        <span class="head-title">学习助手</span>
        <span class="head-sub">可跨课程答疑，并自动记住你的学习情况</span>
      </div>
      <el-button text size="small" class="profile-toggle" @click="profileOpen = !profileOpen">
        {{ profileOpen ? '收起学习情况' : '查看学习情况' }}
      </el-button>
    </header>

    <div class="body">
      <aside v-if="profileOpen" class="profile-pane">
        <div class="profile-head">
          <span>学习情况</span>
          <span class="mm-muted">已了解 {{ knownCount }} / 6 项</span>
        </div>
        <p class="profile-tip mm-muted">助手会从你的提问中自动了解这些信息，不必专门填写。</p>
        <div v-for="dim in DIMENSIONS" :key="dim.key" class="dim-card">
          <div class="dim-label">{{ dim.label }}</div>
          <div v-if="dimensionValue(dim.key).length" class="dim-values">
            <el-tag
              v-for="(value, index) in dimensionValue(dim.key)"
              :key="index"
              size="small"
              effect="plain"
              class="value-tag"
            >
              {{ value }}
            </el-tag>
          </div>
          <div v-else class="mm-muted dim-hint">{{ dim.hint }}</div>
        </div>
      </aside>

      <AssistantChat
        :course-uuid="context?.courseUuid"
        :kp-id="context?.kpId ?? null"
        :course-name="context?.courseName"
        :chapter-label="context?.chapterLabel"
        @profile-updated="applyProfile"
        @profile-pending="pollProfileUntilChanged"
      />
    </div>
  </div>
</template>

<style scoped>
.assistant-page {
  display: flex;
  flex-direction: column;
  height: calc(100vh - 52px);
  padding: 0;
  background: #f2f2f2;
  overflow: hidden;
}

.chat-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 20px;
  background: #fff;
  border-bottom: 1px solid #e4e4e4;
}

.head-main {
  display: flex;
  align-items: baseline;
  gap: 10px;
  min-width: 0;
}

.head-title {
  font-size: 16px;
  font-weight: 600;
  color: #1f2329;
}

.head-sub {
  font-size: 13px;
  color: #8a8f99;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.body {
  flex: 1;
  display: flex;
  min-height: 0;
}

.profile-pane {
  flex: none;
  width: 268px;
  padding: 14px 16px;
  background: #fff;
  border-right: 1px solid #e4e4e4;
  overflow-y: auto;
}

.profile-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  font-size: 14px;
  font-weight: 600;
  color: #1f2329;
  margin-bottom: 6px;
}

.profile-head .mm-muted {
  font-size: 12px;
  font-weight: 400;
}

.profile-tip {
  margin: 0 0 12px;
  font-size: 12px;
  line-height: 1.6;
}

.dim-card + .dim-card {
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px dashed #eceef1;
}

.dim-label {
  font-size: 13px;
  color: #3d444d;
  margin-bottom: 4px;
}

.dim-values {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.value-tag {
  max-width: 100%;
  white-space: normal;
  height: auto;
  line-height: 1.5;
  padding: 2px 6px;
}

.dim-hint {
  font-size: 12px;
}
</style>
