<script setup lang="ts">
/**
 * 智能辅导：流式问答 + 引用 + 拒答提示。
 *
 * 关键交互：拒答不是"错误弹窗"，而是页面里一条明确的说明，
 * 告诉学生"知识库里没有这方面的资料"——这比假装答出来更有教育价值。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage } from 'element-plus'
import * as mech from '@/api/mechmind'
import { useCourseStore } from '@/stores/course'
import CitationList from '@/components/CitationList.vue'
import MarkdownView from '@/components/MarkdownView.vue'
import TracePanel from '@/components/TracePanel.vue'
import type { Citation, TraceEvent } from '@/api/types'

interface Turn {
  question: string
  answer: string
  refused: boolean
  reason: string
  /** 与"拒答"区分：网络/鉴权/服务端错误是故障，不是知识库没依据 */
  error: string
  degraded: boolean
  citations: Citation[]
  trace: TraceEvent[]
  streaming?: boolean
}

const route = useRoute()
const store = useCourseStore()
const courseUuid = computed(() => String(route.params.courseUuid))

const question = ref('')
const turns = ref<Turn[]>([])
const asking = ref(false)
const streamMode = ref(true)
const scrollRef = ref<HTMLDivElement | null>(null)
/** 中文输入法候选框里的回车不应触发发送。 */
const composing = ref(false)

/** 当前流式请求的取消器：离开页面或追问时中止，避免后端继续消耗 token。 */
let abortController: AbortController | null = null

onMounted(async () => {
  await store.loadCourse(courseUuid.value)
  // 恢复历史对话：后端早已提供 /tutor/history，前端此前没接，
  // 刷新页面就把刚才的讲解和引用全丢了。
  try {
    const history = await mech.tutorHistory(courseUuid.value, 20)
    turns.value = history
      .slice()
      .reverse()
      .filter((run) => run.question)
      .map((run) => ({
        question: run.question,
        answer: run.answer || '',
        refused: run.status === 'refused',
        reason: run.status === 'refused' ? '知识库中没有找到相关依据' : '',
        error: run.status === 'failed' ? '该次回答执行失败' : '',
        degraded: run.status === 'degraded',
        citations: (run.citations ?? []) as unknown as Citation[],
        trace: [],
      }))
    await scrollToBottom()
  } catch {
    // 历史加载失败不影响提问
  }
})

onBeforeUnmount(() => {
  abortController?.abort()
})

async function scrollToBottom(): Promise<void> {
  await nextTick()
  if (scrollRef.value) {
    scrollRef.value.scrollTop = scrollRef.value.scrollHeight
  }
}

async function ask(): Promise<void> {
  if (composing.value) return
  const text = question.value.trim()
  if (!text || asking.value) return
  asking.value = true
  question.value = ''

  const turn: Turn = {
    question: text,
    answer: '',
    refused: false,
    reason: '',
    error: '',
    degraded: false,
    citations: [],
    trace: [],
    streaming: streamMode.value,
  }
  turns.value.push(turn)
  await scrollToBottom()

  try {
    if (streamMode.value) {
      abortController?.abort()
      abortController = new AbortController()
      await mech.askTutorStream(
        { course_uuid: courseUuid.value, question: text },
        (event) => {
          if (event.event === 'trace') {
            turn.trace.push((event.data as { event: TraceEvent }).event)
          } else if (event.event === 'delta') {
            turn.answer += (event.data as { text: string }).text
          } else if (event.event === 'refused') {
            const payload = event.data as { reason: string }
            turn.refused = true
            turn.reason = payload.reason
          } else if (event.event === 'citations') {
            turn.citations = (event.data as { citations: Citation[] }).citations
          } else if (event.event === 'done') {
            turn.degraded = Boolean((event.data as { degraded?: boolean }).degraded)
            turn.streaming = false
          } else if (event.event === 'error') {
            // 服务端执行错误 ≠ 知识库无依据，不能显示成"已拒绝作答"
            turn.error = (event.data as { message: string }).message
            turn.streaming = false
          }
          void scrollToBottom()
        },
        abortController.signal,
      )
    } else {
      const result = await mech.askTutor(courseUuid.value, text)
      turn.answer = result.answer
      turn.refused = result.refused
      turn.reason = result.reason ?? ''
      turn.degraded = result.degraded
      turn.citations = (result.citations ?? []) as unknown as Citation[]
      turn.trace = result.trace ?? []
    }
  } catch (error) {
    // 流式接口走 fetch，不经过 axios 拦截器；不接住就只剩一个空气泡，
    // 401 时用户既不知道要重新登录，也看不到任何提示。
    const message = error instanceof Error ? error.message : String(error)
    if (message.includes('401')) {
      turn.error = '登录状态已失效，请重新登录后再提问'
    } else if (message.includes('abort')) {
      turn.error = '请求已取消'
    } else {
      turn.error = `提问失败：${message.slice(0, 200)}`
    }
    ElMessage.error(turn.error)
  } finally {
    turn.streaming = false
    asking.value = false
    await scrollToBottom()
  }
}
</script>

<template>
  <div class="mm-page tutor-page">
    <div class="mm-page-title">
      <div>
        <h2>智能辅导</h2>
        <div class="mm-muted sub">
          回答只依据本课程知识库；检索不到依据时会直接拒答，不会编造
        </div>
      </div>
      <el-checkbox v-model="streamMode">流式输出</el-checkbox>
    </div>

    <div ref="scrollRef" class="thread">
      <el-empty v-if="!turns.length" description="问点什么吧，例如：机械臂由哪些部分组成？" />

      <div v-for="(turn, index) in turns" :key="index" class="turn">
        <div class="bubble question">
          <div class="role">你</div>
          <div>{{ turn.question }}</div>
        </div>

        <div class="bubble answer">
          <div class="role">助教</div>

          <el-alert
            v-if="turn.refused"
            type="warning"
            :closable="false"
            show-icon
            title="知识库中没有找到相关依据，已拒绝作答"
            :description="turn.reason"
          />

          <el-alert
            v-else-if="turn.error"
            type="error"
            :closable="false"
            show-icon
            title="回答未能完成"
            :description="turn.error"
          />

          <template v-else>
            <el-alert
              v-if="turn.degraded"
              type="info"
              :closable="false"
              show-icon
              title="AI 未配置：以下为知识库原文摘录，未做改写"
              class="mb8"
            />
            <MarkdownView :content="turn.answer" class="answer-markdown" />
            <div v-if="turn.streaming" class="streaming-hint">
              <span class="cursor">▍</span>
              <span class="mm-muted">正在生成…</span>
            </div>
            <CitationList v-if="turn.citations.length" :citations="turn.citations" />
          </template>

          <el-collapse v-if="turn.trace.length" class="trace-collapse">
            <el-collapse-item title="查看执行轨迹" name="trace">
              <TracePanel :events="turn.trace" :running="turn.streaming" />
            </el-collapse-item>
          </el-collapse>
        </div>
      </div>
    </div>

    <div class="composer">
      <el-input
        v-model="question"
        type="textarea"
        :rows="2"
        placeholder="输入问题，Enter 发送（Shift+Enter 换行）"
        maxlength="2000"
        show-word-limit
        :disabled="asking"
        @keydown.enter.exact.prevent="ask"
        @compositionstart="composing = true"
        @compositionend="composing = false"
      />
      <el-button type="primary" :loading="asking" @click="ask">发送</el-button>
    </div>
  </div>
</template>

<style scoped>
.tutor-page {
  display: flex;
  flex-direction: column;
  height: calc(100vh - 52px);
  padding-bottom: 12px;
}

.sub {
  font-size: 13px;
  margin-top: 4px;
}

.thread {
  flex: 1;
  overflow-y: auto;
  padding-right: 4px;
}

.turn {
  margin-bottom: 18px;
}

.bubble {
  border-radius: 10px;
  padding: 12px 14px;
  margin-bottom: 8px;
}

.question {
  background: #eef4ff;
  border: 1px solid #dbe7ff;
}

.answer {
  background: #fff;
  border: 1px solid var(--mm-border);
}

.role {
  font-size: 11px;
  color: var(--mm-muted);
  margin-bottom: 4px;
  font-weight: 600;
}

.mb8 {
  margin-bottom: 8px;
}

.answer-markdown {
  min-height: 20px;
}

.streaming-hint {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  margin-top: 4px;
}

.cursor {
  animation: blink 1s steps(2) infinite;
  color: var(--mm-primary);
}

@keyframes blink {
  50% {
    opacity: 0;
  }
}

.trace-collapse {
  margin-top: 8px;
}

.composer {
  display: flex;
  gap: 10px;
  align-items: flex-end;
  padding-top: 12px;
  border-top: 1px solid var(--mm-border);
}
</style>
