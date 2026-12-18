<script setup lang="ts">
/**
 * 学习助手对话区（全局助手与章节助教共用）。
 * 检索范围始终是全部已发布课程；课程/章节只作提问语境与检索加权。
 * 保留真实引用、思考折叠与停止操作；停止只中断当前接收，不伪造服务端状态。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import * as mech from '@/api/mechmind'
import { SseRequestError } from '@/api/http'
import MarkdownView from '@/components/MarkdownView.vue'
import CitationList from '@/components/CitationList.vue'
import type { Citation } from '@/api/types'
import { readableAssistantError, stripMetaNotice, summarizeCitations } from '@/utils/assistantText'

interface Turn {
  question: string
  answer: string
  reasoning: string
  citations: Citation[]
  citationMap: Record<string, number>
  evidenceStatus: string
  /** 网络/鉴权/服务端错误（与"没有答案"无关，是故障） */
  error: string
  degraded: boolean
  streaming: boolean
  stopped: boolean
}

const props = withDefaults(
  defineProps<{
    courseUuid?: string
    kpId?: number | null
    courseName?: string
    chapterLabel?: string
    compact?: boolean
    historyLimit?: number
  }>(),
  { historyLimit: 30 },
)

const emit = defineEmits<{
  (
    event: 'profile-updated',
    payload: { dimensions: Record<string, string | string[]>; confidence: Record<string, number> },
  ): void
  (event: 'profile-pending'): void
}>()

const question = ref('')
const turns = ref<Turn[]>([])
const asking = ref(false)
const scrollRef = ref<HTMLDivElement | null>(null)
const inputRef = ref<{ focus?: () => void; blur?: () => void; textarea?: HTMLTextAreaElement } | null>(null)
const composing = ref(false)
const atBottom = ref(true)
const highlightedCitation = ref<string | null>(null)

let abortController: AbortController | null = null
let componentUnmounted = false
let highlightTimer: number | undefined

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
  if (highlightTimer) window.clearTimeout(highlightTimer)
})

async function loadHistory(): Promise<void> {
  try {
    const history = await mech.assistantHistory(props.historyLimit)
    const restored = history
      .slice()
      .reverse()
      .filter((run) => Boolean(run.question) && (Boolean(run.answer) || run.status === 'failed'))
      .map((run) => {
        const { citations, map } = summarizeCitations(run.citations)
        return {
          question: run.question,
          answer: run.answer || '',
          reasoning: run.reasoning || '',
          citations,
          citationMap: map,
          evidenceStatus: '',
          error: run.status === 'failed' ? '该次回答未能完成，请重新提问。' : '',
          degraded: run.status === 'degraded',
          streaming: false,
          stopped: run.status === 'cancelled',
        } satisfies Turn
      })
    turns.value = turns.value.length ? [...restored, ...turns.value] : restored
    await scrollToBottom(true)
  } catch {
    // 历史加载失败不影响提问
  }
}

function displayAnswer(text: string): string {
  return stripMetaNotice(text)
}

function updateAtBottom(): void {
  const el = scrollRef.value
  if (!el) return
  atBottom.value = el.scrollHeight - el.scrollTop - el.clientHeight < 80
}

async function scrollToBottom(force = false): Promise<void> {
  await nextTick()
  const el = scrollRef.value
  if (!el) return
  if (!force && !atBottom.value) return
  el.scrollTop = el.scrollHeight
  atBottom.value = true
}

async function scrollThinking(): Promise<void> {
  if (!atBottom.value) return
  await nextTick()
  const bodies = scrollRef.value?.querySelectorAll<HTMLElement>('.thinking-body')
  const el = bodies?.[bodies.length - 1]
  if (el) el.scrollTop = el.scrollHeight
}

function jumpToLatest(): void {
  atBottom.value = true
  void scrollToBottom(true)
}

function onKeydown(event: KeyboardEvent): void {
  if (event.key !== 'Enter' || event.shiftKey) return
  if (event.isComposing || composing.value) return
  event.preventDefault()
  void ask()
}

async function ask(): Promise<void> {
  if (composing.value || asking.value) return
  const text = question.value.trim()
  if (!text) return
  asking.value = true
  question.value = ''

  const turn = reactive<Turn>({
    question: text,
    answer: '',
    reasoning: '',
    citations: [],
    citationMap: {},
    evidenceStatus: '',
    error: '',
    degraded: false,
    streaming: true,
    stopped: false,
  })
  turns.value.push(turn)
  atBottom.value = true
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
          turn.reasoning += (event.data as { text?: string }).text ?? ''
          void scrollThinking()
        } else if (event.event === 'delta') {
          turn.answer += (event.data as { text?: string }).text ?? ''
          void scrollToBottom()
        } else if (event.event === 'citations') {
          const payload = event.data as { citations?: unknown; evidence_status?: string }
          const summarized = summarizeCitations(payload.citations)
          turn.citations = summarized.citations
          turn.citationMap = summarized.map
          if (payload.evidence_status) turn.evidenceStatus = payload.evidence_status
        } else if (event.event === 'done') {
          const done = event.data as {
            answer?: string
            reasoning?: string
            citations?: unknown
            evidence_status?: string
          }
          if (done.answer && !turn.answer) turn.answer = done.answer
          if (done.reasoning && !turn.reasoning) turn.reasoning = done.reasoning
          if (done.citations) {
            const summarized = summarizeCitations(done.citations)
            turn.citations = summarized.citations
            turn.citationMap = summarized.map
          }
          if (done.evidence_status) turn.evidenceStatus = done.evidence_status
          turn.streaming = false
        } else if (event.event === 'error') {
          turn.error = readableAssistantError((event.data as { message?: string }).message ?? '回答未能完成，请稍后重试。')
          turn.streaming = false
        }
        void scrollToBottom()
      },
      abortController.signal,
      courseUuid ? { course_uuid: courseUuid, kp_id: kpId > 0 ? kpId : undefined } : undefined,
    )
  } catch (error) {
    if (componentUnmounted) return
    if (error instanceof DOMException && error.name === 'AbortError') {
      turn.stopped = true
      turn.error = ''
    } else if (error instanceof SseRequestError) {
      if (error.status === 401) {
        turn.error = '登录状态已失效，请重新登录后再提问。'
      } else if (error.status === 429) {
        turn.error = '提问过于频繁，请稍后再试。'
      } else {
        turn.error = readableAssistantError(error.detail) || '回答未能完成，请稍后重试。'
      }
    } else {
      const message = error instanceof Error ? error.message : String(error)
      turn.error = message && !/abort/i.test(message) ? readableAssistantError(message.slice(0, 200)) : ''
      if (!turn.error) turn.stopped = true
    }
  } finally {
    if (!componentUnmounted) {
      turn.streaming = false
      asking.value = false
      abortController = null
      // 收尾只在用户仍停留底部时跟随，不强制把正在回看的用户拉回底部。
      await scrollToBottom(false)
    }
  }
}

function stop(): void {
  if (!abortController) return
  abortController.abort()
  abortController = null
  const latest = turns.value[turns.value.length - 1]
  if (latest) latest.stopped = true
  asking.value = false
}

function evidenceNotice(turn: Turn): { text: string; tone: 'info' | 'warning' } | null {
  if (turn.degraded) return { text: '当前显示课程原文摘录，未做改写。', tone: 'info' }
  if (turn.evidenceStatus === 'CONFLICT') {
    return { text: '课程资料中存在不同表述，请结合参考内容判断。', tone: 'warning' }
  }
  if (turn.evidenceStatus === 'INPUT_INSUFFICIENT') {
    return { text: '问题条件不完整，补充条件后可以得到更准确的回答。', tone: 'info' }
  }
  if (turn.evidenceStatus === 'INSUFFICIENT') {
    return { text: '课程资料中没有找到直接依据，以下为通用知识讲解。', tone: 'info' }
  }
  if (turn.evidenceStatus === 'UNCERTAIN') {
    return { text: '本次未能核对课程依据，请结合教材确认关键结论。', tone: 'info' }
  }
  return null
}

function focusCitation(turnIndex: number, turn: Turn, position: number): void {
  const citation = turn.citations[position]
  if (!citation) return
  const key = `${turnIndex}-${citation.index}`
  highlightedCitation.value = key
  if (highlightTimer) window.clearTimeout(highlightTimer)
  highlightTimer = window.setTimeout(() => {
    highlightedCitation.value = null
  }, 1800)
  const target = document.getElementById(`cite-${turnIndex}-${citation.index}`)
  if (!target) return
  const details = target.closest('details')
  if (details) details.open = true
  target.scrollIntoView({ behavior: 'smooth', block: 'nearest' })
}

function citationActiveFor(turnIndex: number): number | null {
  const key = highlightedCitation.value
  if (!key) return null
  const [turnPart, indexPart] = key.split('-')
  if (Number(turnPart) !== turnIndex) return null
  return Number(indexPart)
}

/** 点击示例只填入输入区，由用户确认发送。 */
function useSample(sample: string): void {
  question.value = sample
  void nextTick(() => inputRef.value?.focus?.())
}

const samples = [
  '齿轮的失效形式有哪些？',
  '带传动为什么会产生弹性滑动？',
  '轴的疲劳强度怎么计算？',
  '滑动轴承的最小油膜厚度怎么确定？',
]

const visibleSamples = computed(() => {
  if (!props.courseUuid) return samples
  const target = props.chapterLabel
    ? `《${props.courseName ?? ''}》${props.chapterLabel}`
    : `《${props.courseName ?? ''}》`
  return [`讲解${target}的重点内容`, ...samples]
})
</script>

<template>
  <div class="assistant-chat" :class="{ compact }">
    <div ref="scrollRef" class="thread" @scroll.passive="updateAtBottom">
      <div class="thread-inner">
        <div v-if="!turns.length" class="welcome">
          <div class="welcome-mark" aria-hidden="true">
            <el-icon :size="22"><ChatDotRound /></el-icon>
          </div>
          <h2 class="welcome-title">学习助手</h2>
          <p class="welcome-desc">可以回答全部已发布课程的内容，也会记住你的学习情况。</p>
          <div class="samples" aria-label="示例问题">
            <button
              v-for="(sample, index) in visibleSamples"
              :key="index"
              type="button"
              class="sample-item"
              @click="useSample(sample)"
            >
              {{ sample }}
            </button>
          </div>
        </div>

        <div v-for="(turn, index) in turns" :key="index" class="turn">
          <div class="msg user">
            <div class="user-bubble">{{ turn.question }}</div>
          </div>

          <div class="msg assistant">
            <div class="ai-mark" aria-hidden="true">AI</div>
            <div class="ai-bubble">
              <details v-if="turn.reasoning" class="thinking" :open="turn.streaming">
                <summary>{{ turn.streaming ? '正在思考…' : '已深度思考' }}</summary>
                <div class="thinking-body">{{ displayAnswer(turn.reasoning) }}</div>
              </details>

              <div v-if="turn.error" class="notice error" role="alert">
                <strong>回答未能完成</strong>
                <span>{{ turn.error }}</span>
              </div>

              <template v-if="!turn.error">
                <div v-if="evidenceNotice(turn)" class="notice" :class="evidenceNotice(turn)!.tone" role="status">
                  {{ evidenceNotice(turn)!.text }}
                </div>
                <MarkdownView
                  v-if="turn.answer"
                  :content="displayAnswer(turn.answer)"
                  :citation-map="turn.citationMap"
                  @citation-click="(position: number) => focusCitation(index, turn, position)"
                />
                <div v-if="turn.stopped" class="notice neutral" role="status">
                  {{ turn.answer ? '已停止生成。以上是已收到的内容。' : '已停止等待本次回答。' }}
                </div>
                <div v-else-if="turn.streaming" class="typing" :class="{ 'has-text': turn.answer }">
                  <span v-if="!turn.answer && !turn.reasoning">正在整理回答…</span>
                  <span v-else-if="turn.answer">正在继续生成…</span>
                  <span class="dots" aria-hidden="true"><i /><i /><i /></span>
                </div>
              </template>

              <CitationList
                v-if="turn.citations.length"
                :citations="turn.citations"
                :id-prefix="`cite-${index}`"
                :active-index="citationActiveFor(index)"
              />
            </div>
          </div>
        </div>
      </div>
    </div>

    <button
      v-if="!atBottom && turns.length"
      type="button"
      class="jump-latest"
      @click="jumpToLatest"
    >
      回到最新 ↓
    </button>

    <div class="composer-wrap">
      <div class="composer">
        <el-input
          ref="inputRef"
          v-model="question"
          type="textarea"
          :autosize="{ minRows: 1, maxRows: 4 }"
          resize="none"
          placeholder="输入问题，Enter 发送，Shift+Enter 换行"
          maxlength="2000"
          @keydown="onKeydown"
          @compositionstart="composing = true"
          @compositionend="composing = false"
        />
        <el-button
          v-if="asking"
          class="stop-btn"
          @click="stop"
        >
          <el-icon><VideoPause /></el-icon> 停止
        </el-button>
        <el-button v-else type="primary" class="send" :disabled="!question.trim()" @click="ask">
          发送
        </el-button>
      </div>
      <p class="composer-hint">回答依据会以引用形式标出；请结合课程资料核对重要结论。</p>
    </div>
  </div>
</template>

<style scoped>
.assistant-chat {
  position: relative;
  flex: 1;
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  background: var(--mm-bg);
}

.thread {
  flex: 1;
  overflow-y: auto;
  padding: 20px 20px 8px;
  scroll-behavior: smooth;
}

.thread-inner {
  width: 100%;
  max-width: 880px;
  margin: 0 auto;
}

.welcome {
  max-width: 560px;
  margin: 7vh auto 0;
  text-align: center;
}

.welcome-mark {
  width: 46px;
  height: 46px;
  margin: 0 auto 12px;
  border-radius: 10px;
  background: var(--mm-primary-soft);
  color: var(--mm-primary);
  display: flex;
  align-items: center;
  justify-content: center;
}

.welcome-title {
  margin: 0 0 6px;
  font-size: 20px;
  font-weight: 600;
}

.welcome-desc {
  margin: 0 0 16px;
  color: var(--mm-text-secondary);
  font-size: 13px;
  line-height: 1.65;
}

.samples {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
  text-align: left;
}

.sample-item {
  border: 1px solid var(--mm-border);
  border-radius: 8px;
  background: var(--mm-surface);
  padding: 9px 11px;
  font-size: 12.5px;
  line-height: 1.5;
  color: var(--mm-text-secondary);
  cursor: pointer;
  text-align: left;
  transition:
    border-color var(--mm-duration-fast) var(--mm-ease-standard),
    background-color var(--mm-duration-fast) var(--mm-ease-standard);
}

.sample-item:hover,
.sample-item:focus-visible {
  border-color: var(--mm-selected-border);
  background: var(--mm-primary-soft);
  color: var(--mm-primary-active);
}

.turn + .turn {
  margin-top: 22px;
}

.msg {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  margin-bottom: 12px;
}

.msg.user {
  justify-content: flex-end;
}

.user-bubble {
  max-width: min(78%, 680px);
  padding: 9px 13px;
  border-radius: 10px 10px 3px 10px;
  background: var(--mm-primary-soft);
  border: 1px solid var(--mm-selected-border);
  color: var(--mm-text);
  font-size: 14px;
  line-height: 1.65;
  white-space: pre-wrap;
  word-break: break-word;
}

.ai-mark {
  flex: none;
  width: 30px;
  height: 30px;
  border-radius: 7px;
  background: var(--mm-surface);
  border: 1px solid var(--mm-border);
  color: var(--mm-primary);
  font-size: 11px;
  font-weight: 700;
  display: flex;
  align-items: center;
  justify-content: center;
}

.ai-bubble {
  flex: 1;
  min-width: 0;
  max-width: 820px;
  padding: 12px 14px;
  background: var(--mm-surface);
  border: 1px solid var(--mm-border);
  border-radius: 4px 10px 10px 10px;
  color: var(--mm-text);
  font-size: 14px;
  line-height: 1.75;
  overflow-wrap: anywhere;
}

.ai-bubble :deep(.mm-markdown) {
  font-size: 14px;
  line-height: 1.75;
}

.thinking {
  margin-bottom: 10px;
  padding: 4px 0 4px 10px;
  border-left: 2px solid var(--mm-border);
}

.thinking summary {
  cursor: pointer;
  font-size: 12px;
  color: var(--mm-text-muted);
  user-select: none;
}

.thinking-body {
  max-height: 180px;
  overflow-y: auto;
  margin-top: 6px;
  font-size: 12.5px;
  line-height: 1.7;
  color: var(--mm-text-muted);
  white-space: pre-wrap;
}

.notice {
  border-radius: 6px;
  padding: 8px 10px;
  font-size: 12.5px;
  line-height: 1.65;
  margin-bottom: 8px;
  border: 1px solid var(--notice-border);
  background: var(--notice-bg);
  color: var(--notice-text);
}

.notice strong {
  display: block;
  margin-bottom: 2px;
}

.notice.info {
  --notice-bg: var(--mm-info-bg);
  --notice-border: var(--mm-info-border);
  --notice-text: var(--mm-info);
}

.notice.warning {
  --notice-bg: var(--mm-warning-bg);
  --notice-border: var(--mm-warning-border);
  --notice-text: var(--mm-warning);
}

.notice.error {
  --notice-bg: var(--mm-danger-bg);
  --notice-border: var(--mm-danger-border);
  --notice-text: var(--mm-danger);
}

.notice.neutral {
  --notice-bg: var(--mm-surface-subtle);
  --notice-border: var(--mm-border);
  --notice-text: var(--mm-text-secondary);
}

.typing {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-top: 6px;
  color: var(--mm-text-muted);
  font-size: 12.5px;
}

.dots {
  display: inline-flex;
  gap: 3px;
}

.dots i {
  width: 4px;
  height: 4px;
  border-radius: 50%;
  background: var(--mm-text-muted);
  animation: mm-blink 1.2s infinite ease-in-out;
}

.dots i:nth-child(2) {
  animation-delay: 0.2s;
}

.dots i:nth-child(3) {
  animation-delay: 0.4s;
}

@keyframes mm-blink {
  0%,
  80%,
  100% {
    opacity: 0.25;
  }
  40% {
    opacity: 1;
  }
}

@media (prefers-reduced-motion: reduce) {
  .dots i {
    animation: none;
  }
  .thread {
    scroll-behavior: auto;
  }
}

.jump-latest {
  position: absolute;
  left: 50%;
  bottom: 116px;
  transform: translateX(-50%);
  z-index: 4;
  border: 1px solid var(--mm-border);
  background: var(--mm-surface);
  color: var(--mm-primary);
  border-radius: 999px;
  padding: 4px 12px;
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  box-shadow: var(--mm-shadow-popover);
}

.composer-wrap {
  flex: none;
  padding: 10px 20px 12px;
  background: var(--mm-surface);
  border-top: 1px solid var(--mm-border);
}

.composer {
  width: 100%;
  max-width: 880px;
  margin: 0 auto;
  display: flex;
  align-items: flex-end;
  gap: 8px;
}

.composer :deep(.el-textarea__inner) {
  font-size: 14px;
  line-height: 1.6;
  min-height: 38px;
}

.composer-hint {
  max-width: 880px;
  margin: 5px auto 0;
  font-size: 11.5px;
  color: var(--mm-text-muted);
}

.send,
.stop-btn {
  flex: none;
  min-width: 68px;
}

.stop-btn {
  border-color: var(--mm-control-border);
}

.compact .thread {
  padding: 12px 12px 6px;
}

.compact .welcome {
  margin-top: 4vh;
}

.compact .samples {
  grid-template-columns: 1fr;
}

.compact .ai-bubble {
  padding: 10px 11px;
  font-size: 13.5px;
}

.compact .ai-mark {
  width: 26px;
  height: 26px;
  font-size: 10px;
}

.compact .user-bubble {
  max-width: 86%;
  font-size: 13.5px;
}

.compact .composer-wrap {
  padding: 8px 10px 10px;
}

.compact .composer-hint {
  display: none;
}

.compact .jump-latest {
  bottom: 92px;
}

@media (max-width: 600px) {
  .samples {
    grid-template-columns: 1fr;
  }
  .thread {
    padding: 14px 12px 6px;
  }
  .composer-wrap {
    padding: 8px 10px 10px;
  }
}
</style>
