<script setup lang="ts">
/**
 * 展示层不出现引用编号与来源列表：检索证据仍在后端记录，用于审计与防幻觉，
 * 学生只看到自然语言答案。拒答/故障作为对话内的一条提示，不弹错误框。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage } from 'element-plus'
import * as mech from '@/api/mechmind'
import { SseRequestError } from '@/api/http'
import { useCourseStore } from '@/stores/course'
import MarkdownView from '@/components/MarkdownView.vue'

interface Turn {
  question: string
  answer: string
  /** 推理模型的思考过程（流式到达，结束后可折叠） */
  reasoning: string
  refused: boolean
  reason: string
  /** 与"拒答"区分：网络/鉴权/服务端错误是故障，不是知识库没依据 */
  error: string
  degraded: boolean
  streaming: boolean
}

const route = useRoute()
const store = useCourseStore()
const courseUuid = computed(() => String(route.params.courseUuid))

const question = ref('')
const turns = ref<Turn[]>([])
const asking = ref(false)
const scrollRef = ref<HTMLDivElement | null>(null)
/** 中文输入法候选框里的回车不应触发发送。 */
const composing = ref(false)

/** 当前流式请求的取消器：离开页面时中止，避免后端继续消耗 token。 */
let abortController: AbortController | null = null
let componentUnmounted = false

onMounted(async () => {
  await store.loadCourse(courseUuid.value)
  try {
    const history = await mech.tutorHistory(courseUuid.value, 20)
    turns.value = history
      .slice()
      .reverse()
      .filter(
        (run) =>
          Boolean(run.question)
          // 历史里的 running/空回答（例如中途关闭页面）不生成空气泡
          && (Boolean(run.answer) || run.status === 'refused' || run.status === 'failed'),
      )
      .map((run) => ({
        question: run.question,
        answer: run.answer || '',
        reasoning: run.reasoning || '',
        refused: run.status === 'refused',
        reason: '',
        error: run.status === 'failed' ? '该次回答执行失败' : '',
        degraded: run.status === 'degraded',
        streaming: false,
      }))
    await scrollToBottom(true)
  } catch {
    // 历史加载失败不影响提问
  }
})

onBeforeUnmount(() => {
  componentUnmounted = true
  abortController?.abort()
})

/** 面向学生的失败说明：不展示模型、检索等实现细节。 */
function readableReason(text: string): string {
  if (/知识库|检索|模型|LLM|依据|供应商|降级/i.test(text)) {
    return '这个问题暂时没有足够的课程内容可以作答，换个问法或补充相关资料后再试试。'
  }
  return text
}

function readableError(text: string): string {
  if (/LLM|模型|供应商|检索|索引|超时|timeout|network|fetch/i.test(text)) {
    return '服务暂时不可用，请稍后再试。'
  }
  return text
}

/** 去掉回答里的 [1]/[2,3] 引用编号；证据仍由后端保留。 */
function displayAnswer(text: string): string {
  return text
    .replace(/\[\s*\d+(?:\s*[,，\-–]\s*\d+)*\s*\]/g, '')
    // 去掉引用编号后残留在中文标点前的空格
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
    refused: false,
    reason: '',
    error: '',
    degraded: false,
    streaming: true,
  })
  turns.value.push(turn)
  await scrollToBottom(true)

  try {
    abortController?.abort()
    abortController = new AbortController()
    await mech.askTutorStream(
      { course_uuid: courseUuid.value, question: text },
      (event) => {
        if (event.event === 'reasoning') {
          turn.reasoning += (event.data as { text: string }).text
          void scrollThinking()
        } else if (event.event === 'delta') {
          turn.answer += (event.data as { text: string }).text
        } else if (event.event === 'replace') {
          // 后端在降级/引用校验失败时用最终摘录整体替换已流出的模型文本。
          turn.answer = (event.data as { text: string }).text
        } else if (event.event === 'refused') {
          const payload = event.data as { reason: string }
          turn.refused = true
          turn.reason = readableReason(payload.reason)
        } else if (event.event === 'done') {
          turn.degraded = Boolean((event.data as { degraded?: boolean }).degraded)
          turn.streaming = false
        } else if (event.event === 'error') {
          // 服务端执行错误 ≠ 知识库无依据，不能显示成"已拒绝作答"
          turn.error = readableError((event.data as { message: string }).message)
          turn.streaming = false
        }
        void scrollToBottom()
      },
      abortController.signal,
    )
  } catch (error) {
    // 主动离开页面时的 abort 不是错误，不要在新页面弹“请求已取消”。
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
</script>

<template>
  <div class="mm-page tutor-page">
    <header class="chat-head">
      <div class="head-main">
        <span class="head-title">智能辅导</span>
        <span class="head-sub">{{ store.current?.course.title || '本课程' }}</span>
      </div>
      <span class="head-hint">围绕本课程内容解答</span>
    </header>

    <div ref="scrollRef" class="thread">
      <div v-if="!turns.length" class="empty">
        <div class="empty-avatar">AI</div>
        <p>你好，我是这门课的助教。</p>
        <p class="mm-muted">可以问我知识点、原理或题目，例如「齿轮传动的失效形式有哪些？」</p>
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

            <div v-if="turn.refused" class="notice warn">
              <strong>暂时没有找到足够的课程内容</strong>
              <span v-if="turn.reason">{{ turn.reason }}</span>
            </div>

            <div v-else-if="turn.error" class="notice error">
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
</template>

<style scoped>
.tutor-page {
  display: flex;
  flex-direction: column;
  height: calc(100vh - 52px);
  padding: 0;
  background: #f2f2f2;
  overflow: hidden;
}

.chat-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
  padding: 12px 20px;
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

.head-hint {
  flex: none;
  font-size: 12px;
  color: #9aa0a8;
}

.thread {
  flex: 1;
  overflow-y: auto;
  padding: 18px 20px 8px;
}

.empty {
  max-width: 420px;
  margin: 12vh auto 0;
  text-align: center;
  color: #4b5159;
  font-size: 14px;
  line-height: 1.9;
}

.empty-avatar {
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

.empty p {
  margin: 4px 0;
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
  max-width: min(72%, 760px);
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

/* 气泡小尾巴（微信式） */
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

.ai-bubble :deep(table) {
  display: block;
  overflow-x: auto;
  max-width: 100%;
}

.notice {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 7px 9px;
  margin-bottom: 6px;
  border-radius: 4px;
  font-size: 12.5px;
  line-height: 1.6;
}

.notice:last-child {
  margin-bottom: 0;
}

.notice.warn {
  background: #fff7e6;
  color: #8a5a00;
}

.notice.error {
  background: #fff1f0;
  color: #a8071a;
}

.notice.info {
  background: #eef4ff;
  color: #2f5fbf;
}

.thinking {
  margin: 0 0 8px;
  padding: 6px 8px;
  border-radius: 4px;
  background: #f6f7f8;
  color: #6b7280;
  font-size: 12.5px;
}

.thinking summary {
  cursor: pointer;
  color: #8a8f99;
  user-select: none;
}

.thinking-body {
  max-height: 220px;
  overflow-y: auto;
  margin-top: 5px;
  line-height: 1.65;
  white-space: pre-wrap;
}

.typing {
  display: flex;
  align-items: center;
  gap: 7px;
  min-height: 20px;
  font-size: 12px;
  color: #9aa0a8;
}

.dots {
  display: inline-flex;
  gap: 3px;
}

.dots i {
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: #b9bec6;
  animation: bounce 1.2s infinite ease-in-out;
}

.dots i:nth-child(2) {
  animation-delay: 0.15s;
}

.dots i:nth-child(3) {
  animation-delay: 0.3s;
}

@keyframes bounce {
  0%,
  60%,
  100% {
    transform: translateY(0);
    opacity: 0.55;
  }
  30% {
    transform: translateY(-4px);
    opacity: 1;
  }
}

.composer {
  display: flex;
  gap: 10px;
  align-items: flex-end;
  padding: 10px 16px 14px;
  background: #fff;
  border-top: 1px solid #e4e4e4;
}

.composer :deep(.el-textarea__inner) {
  border-radius: 6px;
  padding: 8px 10px;
  box-shadow: 0 0 0 1px #dcdfe6 inset;
  font-size: 14px;
  line-height: 1.6;
}

.composer :deep(.el-textarea__inner:focus) {
  box-shadow: 0 0 0 1px var(--mm-primary) inset;
}

.send {
  flex: none;
  height: 36px;
  padding: 0 18px;
}

@media (max-width: 720px) {
  .thread {
    padding: 14px 10px 6px;
  }

  .bubble {
    max-width: 80%;
  }

  .chat-head {
    padding: 10px 12px;
  }

  .head-hint {
    display: none;
  }
}
</style>