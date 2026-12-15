<script setup lang="ts">
/**
 * 学习助手对话区（可复用）。
 *
 * 两处使用：侧边栏的「学习助手」整页（左画像右对话），以及章节学习页右侧的
 * AI 助教抽屉（边看知识点边提问）。检索范围始终是**全部已发布课程**；
 * 传进来的课程/章节只作为检索加权与提问建议，不缩小范围。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import * as mech from '@/api/mechmind'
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

const props = withDefaults(
  defineProps<{
    /** 检索加权上下文：只影响排序，不影响检索范围 */
    courseUuid?: string
    kpId?: number | null
    courseName?: string
    chapterLabel?: string
    /** 抽屉里的紧凑布局 */
    compact?: boolean
    /** 历史条数上限（抽屉里少加载一些） */
    historyLimit?: number
  }>(),
  { historyLimit: 30 },
)

const emit = defineEmits<{
  (
    event: 'profile-updated',
    payload: {
      dimensions: Record<string, string | string[]>
      confidence: Record<string, number>
    },
  ): void
  /** 服务端说画像抽取还没落库：由外层决定是否轮询刷新 */
  (event: 'profile-pending'): void
}>()

const question = ref('')
const turns = ref<Turn[]>([])
const asking = ref(false)
const scrollRef = ref<HTMLDivElement | null>(null)
const composing = ref(false)

let abortController: AbortController | null = null
let componentUnmounted = false

/**
 * 只终止“离开浏览器”的请求。
 * 路由切换、换章节、关抽屉、退出登录都只卸载组件，不应取消已经发出的回答：
 * 后端继续流式生成并落库，回来时从历史里读到完整答案。
 */
function abortOnUnload(): void {
  abortController?.abort()
}

onMounted(() => {
  window.addEventListener('beforeunload', abortOnUnload)
  void loadHistory()
})

onBeforeUnmount(() => {
  componentUnmounted = true
  window.removeEventListener('beforeunload', abortOnUnload)
})

async function loadHistory(): Promise<void> {
  try {
    const history = await mech.assistantHistory(props.historyLimit)
    const restored = history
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
    // 历史请求与用户提问是并发的：慢的历史回来后不能把刚发出的提问冲掉，
    // 否则气泡直接消失（抽屉刚打开就提问时必现）。已有轮次时只把历史插到前面。
    turns.value = turns.value.length ? [...restored, ...turns.value] : restored
    await scrollToBottom(true)
  } catch {
    // 历史加载失败不影响提问
  }
}

function readableError(text: string): string {
  if (/LLM|模型|供应商|检索|索引|超时|timeout|network|fetch/i.test(text)) {
    return '服务暂时不可用，请稍后再试。'
  }
  return text
}

/** 展示层不出现引用编号：证据留在后端，学生只读自然语言。 */
function displayAnswer(text: string): string {
  const cleaned = text
    .replace(/\[\s*\d+(?:\s*[,，\-–]\s*\d+)*\s*\]/g, '')
    .replace(/[ \t]+([。，；：！？、])/g, '$1')
    .replace(/[ \t]{2,}/g, ' ')
  return stripMetaNotice(cleaned)
}

/**
 * 去掉模型偶尔写在正文开头的“资料范围说明”。
 * 这是展示层的兜底，根因在提示词：系统不再要求模型声明通用/课程资料。
 */
function stripMetaNotice(text: string): string {
  const lines = text.replace(/^\uFEFF/, '').split('\n')
  let removed = false
  while (lines.length) {
    const raw = lines[0].trim()
    if (!raw) {
      lines.shift()
      continue
    }
    const plain = raw.replace(/^>\s*/, '').replace(/[*_`]/g, '')
    const isMeta =
      /^(说明|注)[:：]/.test(plain) &&
      /(通用|非本课程|课程资料|引用编号|资料范围|来源)/.test(plain)
    if (!isMeta) break
    lines.shift()
    removed = true
  }
  return removed ? lines.join('\n').replace(/^\s+/, '') : text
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
  const bodies = scrollRef.value?.querySelectorAll<HTMLElement>('.thinking-body')
  const el = bodies?.[bodies.length - 1]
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
    const courseUuid = props.courseUuid ?? ''
    const kpId = props.kpId ?? 0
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
          emit('profile-updated', event.data as {
            dimensions: Record<string, string | string[]>
            confidence: Record<string, number>
          })
        } else if (event.event === 'done') {
          const done = event.data as { degraded?: boolean; profile_pending?: boolean }
          turn.degraded = Boolean(done.degraded)
          turn.streaming = false
          // 服务端明确告知"抽取还没落库"时才轮询；它说已完成就不必再请求。
          if (done.profile_pending) emit('profile-pending')
        } else if (event.event === 'error') {
          turn.error = readableError((event.data as { message: string }).message)
          turn.streaming = false
        }
        void scrollToBottom()
      },
      abortController.signal,
      courseUuid
        ? {
            course_uuid: courseUuid,
            kp_id: kpId > 0 ? kpId : undefined,
          }
        : undefined,
    )
  } catch (error) {
    if (componentUnmounted) return
    if (error instanceof SseRequestError) {
      turn.error =
        error.status === 401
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
  if (!props.courseUuid) return samples
  const target = props.chapterLabel
    ? `《${props.courseName ?? ''}》${props.chapterLabel}`
    : `《${props.courseName ?? ''}》`
  return [`请讲解${target}的重点内容与常见考点`, ...samples]
})
</script>

<template>
  <div class="assistant-chat" :class="{ compact }">
    <div ref="scrollRef" class="thread">
      <div v-if="!turns.length" class="welcome">
        <div class="welcome-avatar">AI</div>
        <p>你好，我是你的学习助手。</p>
        <p class="mm-muted">我可以回答所有课程资料里的问题，也会记住你的学习情况。</p>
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
              <summary>{{ turn.streaming ? '正在思考…' : '已深度思考' }}</summary>
              <div class="thinking-body">{{ displayAnswer(turn.reasoning) }}</div>
            </details>

            <div v-if="turn.error" class="notice error">
              <strong>回答未能完成</strong>
              <span>{{ turn.error }}</span>
            </div>

            <template v-else>
              <div v-if="turn.degraded" class="notice info">当前显示课程原文摘录，未做改写</div>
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
</template>

<style scoped>
.assistant-chat {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  background: #f2f2f2;
}

.thread {
  flex: 1;
  overflow-y: auto;
  padding: 18px 20px 8px;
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

/* 抽屉里宽度只有 400 出头：气泡占满、内边距收紧，避免气泡窄到只剩两三个字 */
.compact .thread {
  padding: 12px 12px 6px;
}

.compact .welcome {
  margin-top: 6vh;
  font-size: 13px;
}

.compact .welcome-avatar {
  width: 40px;
  height: 40px;
}

.compact .bubble {
  max-width: calc(100% - 40px);
  font-size: 13.5px;
}

.compact .avatar {
  width: 28px;
  height: 28px;
  font-size: 11px;
}

.compact .composer {
  padding: 8px 12px 12px;
}

.compact .turn + .turn {
  margin-top: 14px;
}
</style>
