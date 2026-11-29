<script setup lang="ts">
/**
 * 学习助手：对话 + 学习情况，一个页面。
 *
 * 与旧实现的两点区别：
 * 1. 检索范围是**整个语料库**（所有已发布课程的资料），不再是单门课。
 *    因此页面不依赖 courseUuid，从侧边栏直接进入。
 * 2. 学习情况由每次提问自动更新（后端静默抽取），不再有第二套"画像对话"。
 *    左侧卡片展示助手已经了解到的信息，并随对话实时刷新。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import * as mech from '@/api/mechmind'
import * as learningApi from '@/api/learning'
import type { Profile } from '@/api/types'
import { SseRequestError } from '@/api/http'
import MarkdownView from '@/components/MarkdownView.vue'

interface Turn {
  question: string
  answer: string
  /** 推理模型的思考过程（流式到达，结束后可折叠） */
  reasoning: string
  /** 网络/鉴权/服务端错误（与"没有答案"无关，是故障） */
  error: string
  degraded: boolean
  streaming: boolean
}

const DIMENSIONS = [
  { key: 'knowledge_base', label: '知识基础', hint: '已掌握的课程与先修内容' },
  { key: 'cognitive_style', label: '认知风格', hint: '视觉型 / 动手型 / 阅读型…' },
  { key: 'pace', label: '学习节奏', hint: '每周可投入时间与推进速度' },
  { key: 'goal', label: '学习目标', hint: '竞赛 / 考证 / 课程通过…' },
  { key: 'weaknesses', label: '薄弱环节', hint: '需要额外支持的知识点' },
  { key: 'interests', label: '兴趣方向', hint: '愿意深入探索的主题' },
]

const question = ref('')
const turns = ref<Turn[]>([])
const asking = ref(false)
const scrollRef = ref<HTMLDivElement | null>(null)
const composing = ref(false)
const profile = ref<Profile | null>(null)
const profileOpen = ref(true)

const route = useRoute()
const router = useRouter()

/**
 * 课程/章节上下文（从课程学习页「询问 AI 助教」带过来）。
 *
 * 只影响提问建议与界面提示：**检索范围始终是全部已发布课程**，不把助手
 * 退化成单课问答。拿不到上下文（课程不存在/无权限）时静默降级为全局问答。
 */
interface AssistantContext {
  courseName: string
  chapterLabel: string
}
const context = ref<AssistantContext | null>(null)

async function loadContext(): Promise<void> {
  const courseUuid = String(route.query.course_uuid ?? '')
  const kpId = Number(route.query.kp_id)
  if (!courseUuid) return
  try {
    // 上下文只是界面提示：用不带正文的学习概览拿课程名与章节标题，
    // 不要为一行字下载整章知识正文。
    const overview = await learningApi.getLearningOverview(courseUuid)
    const chapter = kpId > 0 ? overview.chapters.find((row) => row.kp_id === kpId) : undefined
    context.value = {
      courseName: overview.course.name,
      chapterLabel: chapter ? `第 ${chapter.chapter_no} 章 · ${chapter.title}` : '',
    }
  } catch {
    context.value = null
  }
}

function clearContext(): void {
  context.value = null
  const query = { ...route.query }
  delete query.course_uuid
  delete query.kp_id
  void router.replace({ name: 'assistant', query })
}

let abortController: AbortController | null = null
let componentUnmounted = false

onMounted(async () => {
  await Promise.all([loadProfile(), loadHistory(), loadContext()])
})

onBeforeUnmount(() => {
  componentUnmounted = true
  abortController?.abort()
})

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

async function loadProfile(): Promise<void> {
  try {
    profile.value = await mech.getLearningProfile()
  } catch {
    // 读取失败不影响对话
  }
}

async function loadHistory(): Promise<void> {
  try {
    const history = await mech.assistantHistory(30)
    turns.value = history
      .slice()
      .reverse()
      .filter(
        (run) =>
          Boolean(run.question) &&
          // 历史里的 running/空回答（例如中途关闭页面）不生成空气泡
          (Boolean(run.answer) || run.status === 'failed'),
      )
      .map((run) => ({
        question: run.question,
        answer: run.answer || '',
        reasoning: run.reasoning || '',
        error: run.status === 'failed' ? '该次回答执行失败' : '',
        degraded: run.status === 'degraded',
        streaming: false,
      }))
    await scrollToBottom(true)
  } catch {
    // 历史加载失败不影响提问
  }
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

function readableError(text: string): string {
  if (/LLM|模型|供应商|检索|索引|超时|timeout|network|fetch/i.test(text)) {
    return '服务暂时不可用，请稍后再试。'
  }
  return text
}

/** 展示层不出现引用编号：证据留在后端，学生只读自然语言。 */
function displayAnswer(text: string): string {
  return text
    .replace(/\[\s*\d+(?:\s*[,，\-–]\s*\d+)*\s*\]/g, '')
    .replace(/[ \t]+([。，；：！？、])/g, '$1')
    .replace(/[ \t]{2,}/g, ' ')
}

async function scrollToBottom(force = false): Promise<void> {
  await nextTick()
  const el = scrollRef.value
  if (!el) return
  // 用户向上翻看历史时不强行拉回底部
  const nearBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 120
  if (force || nearBottom) el.scrollTop = el.scrollHeight
}

async function scrollThinking(): Promise<void> {
  await nextTick()
  const bodies = document.querySelectorAll<HTMLElement>('.thinking-body')
  const el = bodies[bodies.length - 1]
  if (el) el.scrollTop = el.scrollHeight
}

async function ask(): Promise<void> {
  if (composing.value) return
  const text = question.value.trim()
  if (!text || asking.value) return
  asking.value = true
  question.value = ''

  // 必须是 reactive：直接改 push 进 ref 数组的原始对象不会触发视图更新，
  // 曾导致所有 delta 在 done 后一次性显示。
  const turn = reactive<Turn>({
    question: text,
    answer: '',
    reasoning: '',
    error: '',
    degraded: false,
    streaming: true,
  })
  turns.value.push(turn)
  await scrollToBottom(true)

  try {
    abortController?.abort()
    abortController = new AbortController()
    const contextCourseUuid = String(route.query.course_uuid ?? '')
    const contextKpId = Number(route.query.kp_id)
    await mech.askAssistantStream(
      text,
      (event) => {
      if (event.event === 'reasoning') {
        turn.reasoning += (event.data as { text: string }).text
        void scrollThinking()
      } else if (event.event === 'delta') {
        turn.answer += (event.data as { text: string }).text
      } else if (event.event === 'replace') {
        // 后端在降级/引用校验失败时用最终摘录整体替换已流出的模型文本。
        turn.answer = (event.data as { text: string }).text
      } else if (event.event === 'profile_updated') {
        // 后台已抽完画像：直接用服务端返回的结果刷新左卡片，不再额外请求
        const payload = event.data as {
          dimensions: Record<string, string | string[]>
          confidence: Record<string, number>
        }
        profile.value = {
          exists: true,
          dimensions: payload.dimensions,
          confidence: payload.confidence,
        }
      } else if (event.event === 'done') {
        const done = event.data as { degraded?: boolean; profile_pending?: boolean }
        turn.degraded = Boolean(done.degraded)
        turn.streaming = false
        // 服务端明确告知"抽取还没落库"时才轮询；它说已完成就不必再请求。
        if (done.profile_pending) void pollProfileUntilChanged()
      } else if (event.event === 'error') {
        turn.error = readableError((event.data as { message: string }).message)
        turn.streaming = false
      }
      void scrollToBottom()
    },
    abortController.signal,
    contextCourseUuid
      ? {
          course_uuid: contextCourseUuid,
          kp_id: contextKpId > 0 ? contextKpId : undefined,
        }
      : undefined,
  )
  } catch (error) {
    if (componentUnmounted) return
    if (error instanceof SseRequestError) {
      turn.error = error.status === 401
        ? '登录状态已失效，请重新登录后再提问'
        : `提问失败：${readableError(error.detail)}`
    } else if (error instanceof DOMException && error.name === 'AbortError') {
      turn.error = '请求已取消'
    } else {
      const message = error instanceof Error ? error.message : String(error)
      turn.error = `提问失败：${readableError(message.slice(0, 200))}`
    }
    if (turn.error) ElMessage.error(turn.error)
  } finally {
    if (componentUnmounted) return
    turn.streaming = false
    asking.value = false
    // 收尾时思考块会折叠、内容高度变化，必须强制回到最新一条
    await scrollToBottom(true)
  }
}

const samples = [
  '齿轮的失效形式有哪些？',
  '带传动为什么会产生弹性滑动？',
  '轴的疲劳强度怎么计算？',
  '滑动轴承的最小油膜厚度怎么确定？',
]

/** 带上下文时，把针对当前章节的提问放在最前面。 */
const visibleSamples = computed(() => {
  if (!context.value) return samples
  const target = context.value.chapterLabel
    ? `《${context.value.courseName}》${context.value.chapterLabel}`
    : `《${context.value.courseName}》`
  return [`请讲解${target}的重点内容与常见考点`, ...samples]
})
</script>

<template>
  <div class="mm-page assistant-page">
    <header class="chat-head">
      <div class="head-main">
        <span class="head-title">学习助手</span>
        <span class="head-sub">可跨课程答疑，并自动记住你的学习情况</span>
      </div>
      <el-button
        text
        size="small"
        class="profile-toggle"
        @click="profileOpen = !profileOpen"
      >
        {{ profileOpen ? '收起学习情况' : '查看学习情况' }}
      </el-button>
    </header>

    <div class="body" :class="{ 'with-profile': profileOpen }">
      <aside v-if="profileOpen" class="profile-pane">
        <div class="profile-head">
          <span>学习情况</span>
          <span class="mm-muted">已了解 {{ knownCount }} / 6 项</span>
        </div>
        <p class="profile-tip mm-muted">
          助手会从你的提问中自动了解这些信息，不必专门填写。
        </p>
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

      <div class="chat">
        <div v-if="context" class="ctx-bar">
          <el-icon><Notebook /></el-icon>
          <span class="ctx-text">
            当前上下文：{{ context.courseName
            }}<template v-if="context.chapterLabel"> · {{ context.chapterLabel }}</template>
          </span>
          <span class="mm-muted">检索范围仍是全部已发布课程</span>
          <el-button text size="small" @click="clearContext">清除</el-button>
        </div>

        <div ref="scrollRef" class="thread">
          <div v-if="!turns.length" class="welcome">
            <div class="welcome-avatar">AI</div>
            <p>你好，我是你的学习助手。</p>
            <p class="mm-muted">
              我可以回答所有课程资料里的问题，也会记住你的学习情况。
            </p>
            <div class="samples">
              <el-button
                v-for="(sample, index) in visibleSamples"
                :key="index"
                text
                size="small"
                @click="question = sample"
              >
                {{ sample }}
              </el-button>
            </div>
          </div>

          <div v-for="(turn, index) in turns" :key="index" class="turn">
            <!-- 用户：右侧绿色气泡 -->
            <div class="msg user">
              <div class="bubble user-bubble">{{ turn.question }}</div>
              <div class="avatar user-avatar">我</div>
            </div>

            <!-- 模型：左侧白色气泡 -->
            <div class="msg assistant">
              <div class="avatar ai-avatar">AI</div>
              <div class="bubble ai-bubble">
                <details v-if="turn.reasoning" class="thinking" :open="turn.streaming">
                  <summary>
                    {{ turn.streaming ? '正在思考…' : '已深度思考' }}
                  </summary>
                  <div class="thinking-body">{{ displayAnswer(turn.reasoning) }}</div>
                </details>

                <div v-if="turn.error" class="notice error">
                  <strong>回答未能完成</strong>
                  <span>{{ turn.error }}</span>
                </div>

                <template v-else>
                  <div v-if="turn.degraded" class="notice info">
                    当前显示课程原文摘录，未做改写
                  </div>
                  <MarkdownView v-if="turn.answer" :content="displayAnswer(turn.answer)" />
                  <div v-if="turn.streaming" class="typing" :class="{ 'has-text': turn.answer }">
                    <span v-if="!turn.answer && !turn.reasoning">正在思考</span>
                    <span class="dots"><i /><i /><i /></span>
                  </div>
                </template>
              </div>
            </div>
          </div>
        </div>

        <div class="composer">
          <el-input
            v-model="question"
            type="textarea"
            :autosize="{ minRows: 1, maxRows: 4 }"
            resize="none"
            placeholder="输入问题，Enter 发送，Shift+Enter 换行"
            maxlength="2000"
            :disabled="asking"
            @keydown.enter.exact.prevent="ask"
            @compositionstart="composing = true"
            @compositionend="composing = false"
          />
          <el-button type="primary" :loading="asking" class="send" @click="ask">发送</el-button>
        </div>
      </div>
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

.chat {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-width: 0;
}

.thread {
  flex: 1;
  overflow-y: auto;
  padding: 18px 20px 8px;
}

.ctx-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  padding: 8px 20px;
  background: #eef4ff;
  border-bottom: 1px solid #dbe6fb;
  font-size: 12.5px;
  color: #2b4d8f;
}

.ctx-bar .ctx-text {
  font-weight: 500;
}

.ctx-bar .el-button {
  margin-left: auto;
}

.welcome {
  max-width: 520px;
  margin: 10vh auto 0;
  text-align: center;
  color: #4b5159;
  font-size: 14px;
  line-height: 1.9;
}

.welcome-avatar {
  width: 46px;
  height: 46px;
  margin: 0 auto 12px;
  border-radius: 10px;
  background: #d8e6ff;
  color: #2f6bff;
  font-weight: 700;
  display: flex;
  align-items: center;
  justify-content: center;
}

.welcome p {
  margin: 4px 0;
}

.samples {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 2px;
  margin-top: 10px;
}

.turn + .turn {
  margin-top: 18px;
}

.msg {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  margin-bottom: 10px;
}

.msg.user {
  justify-content: flex-end;
}

.avatar {
  flex: none;
  width: 32px;
  height: 32px;
  border-radius: 6px;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 12px;
  font-weight: 600;
  user-select: none;
}

.user-avatar {
  background: #7fd35a;
  color: #fff;
}

.ai-avatar {
  background: #d8e6ff;
  color: #2f6bff;
}

.bubble {
  position: relative;
  max-width: min(76%, 820px);
  padding: 9px 12px;
  border-radius: 6px;
  font-size: 14px;
  line-height: 1.68;
  word-break: break-word;
  overflow-wrap: anywhere;
}

.user-bubble {
  background: #95ec69;
  color: #111;
}

.ai-bubble {
  background: #fff;
  color: #1f2329;
  min-width: 48px;
}

.user-bubble::after {
  content: '';
  position: absolute;
  top: 11px;
  right: -5px;
  border-width: 5px 0 5px 6px;
  border-style: solid;
  border-color: transparent transparent transparent #95ec69;
}

.ai-bubble::after {
  content: '';
  position: absolute;
  top: 11px;
  left: -5px;
  border-width: 5px 6px 5px 0;
  border-style: solid;
  border-color: transparent #fff transparent transparent;
}

.ai-bubble :deep(p) {
  margin: 0 0 8px;
}

.ai-bubble :deep(p:last-child) {
  margin-bottom: 0;
}

.ai-bubble :deep(ul),
.ai-bubble :deep(ol) {
  margin: 4px 0 8px;
  padding-left: 22px;
}

.ai-bubble :deep(pre) {
  overflow-x: auto;
  background: #f6f8fa;
  padding: 8px 10px;
  border-radius: 4px;
}

.thinking {
  margin-bottom: 8px;
  border-left: 2px solid #e2e8f0;
  padding-left: 8px;
}

.thinking summary {
  cursor: pointer;
  font-size: 12px;
  color: #8a8f99;
  user-select: none;
}

.thinking-body {
  max-height: 180px;
  overflow-y: auto;
  margin-top: 6px;
  font-size: 12.5px;
  line-height: 1.7;
  color: #6b7280;
  white-space: pre-wrap;
}

.notice {
  border-radius: 4px;
  padding: 8px 10px;
  font-size: 13px;
  line-height: 1.7;
  margin-bottom: 6px;
}

.notice strong {
  display: block;
  margin-bottom: 2px;
}

.notice.warn {
  background: #fff8e6;
  color: #8a6100;
}

.notice.info {
  background: #eef4ff;
  color: #2b4d8f;
}

.notice.error {
  background: #fdeeee;
  color: #a12727;
}

.typing {
  display: flex;
  align-items: center;
  gap: 6px;
  color: #8a8f99;
  font-size: 13px;
}

.typing.has-text {
  margin-top: 4px;
}

.dots {
  display: inline-flex;
  gap: 3px;
}

.dots i {
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: #b6bcc6;
  animation: blink 1.2s infinite ease-in-out;
}

.dots i:nth-child(2) {
  animation-delay: 0.2s;
}

.dots i:nth-child(3) {
  animation-delay: 0.4s;
}

@keyframes blink {
  0%, 80%, 100% { opacity: 0.25; }
  40% { opacity: 1; }
}

.composer {
  display: flex;
  align-items: flex-end;
  gap: 8px;
  padding: 10px 20px 14px;
  background: #fff;
  border-top: 1px solid #e4e4e4;
}

.composer :deep(.el-textarea__inner) {
  font-size: 14px;
  line-height: 1.6;
}

.send {
  flex: none;
}
</style>
