<script setup lang="ts">
/**
 * 学习情况：对话补充 + 可视化。
 *
 * 完善度用百分比条展示，帮助学生了解还有哪些信息可以补充。
 */
import { computed, nextTick, onMounted, ref } from 'vue'
import * as mech from '@/api/mechmind'
import type { Profile } from '@/api/types'

const DIMENSIONS = [
  { key: 'knowledge_base', label: '知识基础', hint: '已掌握的课程与先修内容' },
  { key: 'cognitive_style', label: '认知风格', hint: '视觉型 / 动手型 / 阅读型…' },
  { key: 'pace', label: '学习节奏', hint: '每周可投入时间与推进速度' },
  { key: 'goal', label: '学习目标', hint: '竞赛 / 考证 / 课程通过…' },
  { key: 'weaknesses', label: '薄弱环节', hint: '需要额外支持的知识点' },
  { key: 'interests', label: '兴趣方向', hint: '愿意深入探索的主题' },
]

const profile = ref<Profile | null>(null)
const loading = ref(false)
const sending = ref(false)
const message = ref('')
const lastDegraded = ref(false)

const chatLog = ref<Array<{ role: string; content: string }>>([])
const logRef = ref<HTMLDivElement | null>(null)

onMounted(async () => {
  await refresh()
  const history = await mech.profileMessages()
  chatLog.value = history.map((row) => ({ role: row.role, content: row.content }))
  await scrollLogToBottom()
})

async function refresh(): Promise<void> {
  loading.value = true
  try {
    profile.value = await mech.getProfile()
  } finally {
    loading.value = false
  }
}

/** 滚到底部：不回到底的话，用户发完消息看到的还是自己那条，以为助手没回。 */
async function scrollLogToBottom(): Promise<void> {
  await nextTick()
  if (logRef.value) {
    logRef.value.scrollTop = logRef.value.scrollHeight
  }
}

async function send(): Promise<void> {
  const text = message.value.trim()
  if (!text || sending.value) return
  sending.value = true
  chatLog.value.push({ role: 'user', content: text })
  message.value = ''
  await scrollLogToBottom()
  try {
    const result = await mech.chatProfile(text)
    lastDegraded.value = result.degraded
    chatLog.value.push({ role: 'assistant', content: result.reply })
    await scrollLogToBottom()
    await refresh()
  } finally {
    sending.value = false
  }
}

function dimensionValue(key: string): string[] {
  const value = profile.value?.dimensions?.[key]
  if (Array.isArray(value)) return value
  if (typeof value === 'string' && value.trim()) return [value]
  return []
}

function completeness(key: string): number {
  // “完善度”只表示这一维是否已经采集到内容；模型把握程度不再直接展示给学生。
  return dimensionValue(key).length ? 100 : 0
}

const filledCount = computed(
  () => DIMENSIONS.filter((dim) => dimensionValue(dim.key).length > 0).length,
)

/** 历史回复里可能残留内部术语，展示时统一换成学生能懂的说法。 */
function displayMessage(entry: { role: string; content: string }): string {
  if (entry.role !== 'assistant') return entry.content
  return entry.content.replace(/画像/g, '学习情况').replace(/置信度/g, '完善度')
}

const samples = [
  '我是机电一体化专业大二学生，学过机械制图和工程力学。',
  '我的薄弱环节是减速器选型和闭环参数整定。',
  '我想准备明年的工业机器人技能大赛，每天能学 2 小时。',
  '我喜欢看动画演示，也喜欢动手拆装。',
]
</script>

<template>
  <div class="mm-page">
    <div class="mm-page-title">
      <div>
        <h2>学习情况</h2>
        <div class="mm-muted sub">
          根据你的学习经历与目标，持续完善学习建议
        </div>
      </div>
      <el-tag :type="filledCount >= 4 ? 'success' : 'info'" effect="plain">
        已完善 {{ filledCount }} / 6 项
      </el-tag>
    </div>

    <div class="layout">
      <div class="dims">
        <el-skeleton v-if="loading && !profile" :rows="6" animated />
        <div v-for="dim in DIMENSIONS" :key="dim.key" class="dim-card">
          <div class="dim-head">
            <span class="dim-label">{{ dim.label }}</span>
            <span class="mm-muted conf">完善度 {{ completeness(dim.key) }}%</span>
          </div>
          <div class="dim-hint mm-muted">{{ dim.hint }}</div>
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
          <div v-else class="mm-muted empty">待补充</div>
          <el-progress
            :percentage="completeness(dim.key)"
            :show-text="false"
            :stroke-width="5"
            class="conf-bar"
            :status="completeness(dim.key) >= 70 ? 'success' : undefined"
          />
        </div>
      </div>

      <div class="chat">
        <el-card shadow="never" class="chat-card">
          <template #header>
            <div class="chat-head">
              <span>补充学习情况</span>
            </div>
          </template>

          <div ref="logRef" class="log">
            <el-empty v-if="!chatLog.length" description="介绍一下你的学习情况吧" :image-size="60" />
            <div
              v-for="(entry, index) in chatLog"
              :key="index"
              class="msg"
              :class="entry.role === 'user' ? 'is-user' : 'is-assistant'"
            >
              <div class="msg-role">{{ entry.role === 'user' ? '你' : '助手' }}</div>
              <div>{{ displayMessage(entry) }}</div>
            </div>
          </div>

          <el-alert
            v-if="lastDegraded"
            type="info"
            :closable="false"
            show-icon
            title="可以继续补充更多信息，让学习建议更准确"
            class="degraded"
          />

          <div class="samples">
            <span class="mm-muted">示例：</span>
            <el-button
              v-for="(sample, index) in samples"
              :key="index"
              text
              size="small"
              @click="message = sample"
            >
              {{ sample.slice(0, 14) }}…
            </el-button>
          </div>

          <div class="composer">
            <el-input
              v-model="message"
              type="textarea"
              :rows="2"
              placeholder="例如：我的薄弱环节是液压传动，想多练计算题"
              @keydown.enter.exact.prevent="send"
            />
            <el-button type="primary" :loading="sending" @click="send">发送</el-button>
          </div>
        </el-card>
      </div>
    </div>
  </div>
</template>

<style scoped>
.sub {
  font-size: 13px;
  margin-top: 4px;
}

.layout {
  display: grid;
  grid-template-columns: 1fr 420px;
  gap: 16px;
  align-items: start;
}

.dims {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(280px, 1fr));
  gap: 12px;
}

.dim-card {
  background: #fff;
  border: 1px solid var(--mm-border);
  border-radius: var(--mm-radius);
  padding: 14px;
}

.dim-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.dim-label {
  font-weight: 600;
}

.conf {
  font-size: 12px;
}

.dim-hint {
  font-size: 12px;
  margin: 2px 0 8px;
}

.dim-values {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.value-tag {
  white-space: normal;
  height: auto;
  line-height: 1.5;
  padding: 2px 8px;
}

.empty {
  font-size: 12px;
}

.conf-bar {
  margin-top: 10px;
}

.chat-card {
  border-radius: var(--mm-radius);
}

.chat-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.log {
  max-height: 340px;
  overflow-y: auto;
  margin-bottom: 10px;
}

.msg {
  border-radius: 8px;
  padding: 8px 10px;
  margin-bottom: 8px;
  font-size: 13px;
}

.msg.is-user {
  background: #eef4ff;
}

.msg.is-assistant {
  background: #fafbfc;
  border: 1px solid var(--mm-border);
}

.msg-role {
  font-size: 11px;
  color: var(--mm-muted);
  margin-bottom: 2px;
  font-weight: 600;
}

.degraded {
  margin-bottom: 10px;
}

.samples {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 2px;
  margin-bottom: 8px;
}

.composer {
  display: flex;
  gap: 8px;
  align-items: flex-end;
}

@media (max-width: 1180px) {
  .layout {
    grid-template-columns: 1fr;
  }
}
</style>
