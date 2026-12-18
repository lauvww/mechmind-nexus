<script setup lang="ts">
/** 自主练习测评：选择测验 → 作答 → 提交批改 → 查看解析与掌握度变化。 */
import { computed, onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import * as mech from '@/api/mechmind'
import { useCourseStore } from '@/stores/course'
import QuizQuestionInput from '@/components/QuizQuestionInput.vue'
import PageHeader from '@/components/ui/PageHeader.vue'
import EmptyState from '@/components/ui/EmptyState.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import StatusBadge from '@/components/ui/StatusBadge.vue'
import type { MasteryRow, QuizItemView, Resource } from '@/api/types'

const route = useRoute()
const router = useRouter()
const store = useCourseStore()
const courseUuid = computed(() => String(route.params.courseUuid))

const kpFilter = computed<number | null>(() => {
  const raw = route.query.kp_id
  const value = Number(raw)
  return raw !== undefined && Number.isFinite(value) && value > 0 ? value : null
})
const kpFilterTitle = computed(() => {
  if (kpFilter.value === null) return ''
  const point = store.current?.knowledge_points.find((row) => row.id === kpFilter.value)
  return point ? point.title : '本章测验'
})

const quizzes = ref<Resource[]>([])
const mastery = ref<MasteryRow[]>([])
const selected = ref<Resource | null>(null)
const items = ref<QuizItemView[]>([])
const answers = reactive<Record<number, string>>({})
const loading = ref(false)
const submitting = ref(false)
const quizLoading = ref(false)
const loadError = ref('')
const attempts = ref<Array<Record<string, any>>>([])
const attemptDialog = ref(false)
const attemptDetail = ref<Record<string, any> | null>(null)

const result = ref<{
  attempt_id: number
  score: number
  total: number
  correct: number
  details: Array<Record<string, any>>
  mastery: Array<{ kp_id: number; before: number; after: number; attempts: number; kp_title?: string }>
  weak_knowledge_points: Array<{ kp_id: number; title: string }>
  degraded: boolean
} | null>(null)

onMounted(async () => {
  await store.loadCourse(courseUuid.value)
  await refresh()
})

async function refresh(): Promise<void> {
  loading.value = true
  loadError.value = ''
  try {
    const [list, rows, history] = await Promise.all([
      mech.listResources({
        course_uuid: courseUuid.value,
        resource_type: 'quiz',
        status: 'approved',
        kp_id: kpFilter.value ?? undefined,
      }),
      mech.getMastery(courseUuid.value),
      mech.listAttempts(courseUuid.value).catch(() => []),
    ])
    quizzes.value = list.filter((row) => row.status === 'approved')
    mastery.value = rows
    attempts.value = history
    if (kpFilter.value !== null && quizzes.value.length && !selected.value) {
      await choose(quizzes.value[0]).catch(() => {
        selected.value = null
      })
    }
  } catch (error) {
    loadError.value = (error as Error).message || '练习内容暂时无法加载。'
  } finally {
    loading.value = false
  }
}

async function choose(quiz: Resource): Promise<void> {
  quizLoading.value = true
  selected.value = quiz
  result.value = null
  for (const key of Object.keys(answers)) delete answers[Number(key)]
  try {
    items.value = await mech.quizItems(quiz.id)
  } catch (error) {
    items.value = []
    ElMessage.error((error as Error).message || '题目加载失败，请稍后重试。')
    throw error
  } finally {
    quizLoading.value = false
  }
}

const answeredCount = computed(
  () => items.value.filter((item) => Boolean((answers[item.id] ?? '').trim())).length,
)

function scrollToQuestion(id: number): void {
  const el = document.getElementById(`assess-q-${id}`)
  el?.scrollIntoView({ behavior: 'smooth', block: 'center' })
}

async function submit(): Promise<void> {
  if (!selected.value) return
  if (!items.value.length) {
    ElMessage.warning('当前测验还没有题目。')
    return
  }
  const missing = items.value.filter((item) => !(answers[item.id] ?? '').trim())
  if (missing.length) {
    ElMessage.warning(`还有 ${missing.length} 题未作答，已定位到第一道未答题。`)
    scrollToQuestion(missing[0].id)
    return
  }
  submitting.value = true
  try {
    const payload = items.value.map((item) => ({
      quiz_item_id: item.id,
      answer: answers[item.id] ?? '',
    }))
    result.value = await mech.submitAttempt({
      course_uuid: courseUuid.value,
      resource_id: selected.value.id,
      answers: payload,
    })
    await refresh()
  } catch {
    // 具体原因已由 http 拦截器提示；保留作答
  } finally {
    submitting.value = false
  }
}

function detailFor(itemId: number): Record<string, any> | undefined {
  return result.value?.details.find((row) => row.quiz_item_id === itemId)
}

async function openAttempt(row: Record<string, any>): Promise<void> {
  attemptDetail.value = await mech.getAttempt(row.id as number)
  attemptDialog.value = true
}

function clearKpFilter(): void {
  selected.value = null
  void router.replace({ name: 'learn-practice', params: { courseUuid: courseUuid.value } })
}

function goBack(): void {
  void router.push({ name: 'learn-course', params: { courseUuid: courseUuid.value } })
}

function pct(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return '—'
  return `${Math.round(Number(value) * 100)}%`
}

function formatAttemptDate(value: unknown): string {
  if (!value) return '时间未知'
  const date = new Date(String(value))
  if (Number.isNaN(date.getTime())) return String(value)
  return date.toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' })
}

const scoreText = computed(() => {
  if (!result.value) return ''
  return `${result.value.correct} / ${result.value.total}`
})

const weakCount = computed(() => mastery.value.filter((row) => row.weak).length)
</script>

<template>
  <div class="mm-page assess-page">
    <PageHeader
      eyebrow="练习测评"
      title="自由练习"
      subtitle="提交后自动批改并更新知识点掌握度；作答结果与教师最终成绩分开保存。"
    >
      <template #actions>
        <el-button @click="goBack">← 返回课程</el-button>
      </template>
    </PageHeader>

    <div v-if="kpFilter !== null && store.current?.course.name" class="kp-banner" role="status">
      <span>当前只显示《{{ store.current?.course.name }}》「{{ kpFilterTitle }}」的测验。</span>
      <el-button link type="primary" size="small" @click="clearKpFilter">查看本课程全部测验</el-button>
    </div>

    <ErrorState v-if="loadError && !quizzes.length" title="练习内容暂时无法加载" :message="loadError" @retry="refresh" />

    <div v-else-if="loading && !quizzes.length" class="assess-skeleton">
      <el-skeleton :rows="6" animated />
    </div>

    <EmptyState
      v-else-if="!quizzes.length"
      title="当前没有可作答的测验"
      description="老师发布测验后会出现在这里；你也可以先回到章节学习或资源页。"
      tone="empty"
    >
      <el-button type="primary" @click="goBack">返回课程学习</el-button>
    </EmptyState>

    <div v-else class="assess-layout">
      <main class="question-main">
        <section class="quiz-switcher">
          <label class="switcher-label" for="quiz-select">选择测验</label>
          <el-select
            id="quiz-select"
            :model-value="selected?.id"
            placeholder="选择一个测验"
            style="min-width: 260px; flex: 1"
            @update:model-value="(id: number) => { const q = quizzes.find((row) => row.id === id); if (q) void choose(q) }"
          >
            <el-option
              v-for="quiz in quizzes"
              :key="quiz.id"
              :label="`${quiz.title}（${(quiz.content?.questions ?? []).length} 题）`"
              :value="quiz.id"
            />
          </el-select>
          <el-tag v-if="selected?.degraded" size="small" type="warning" effect="plain">基础练习</el-tag>
        </section>

        <template v-if="selected">
          <section class="quiz-sheet" v-loading="quizLoading">
            <header class="quiz-sheet-head">
              <div>
                <h2>{{ selected.title }}</h2>
                <p class="mm-muted">共 {{ items.length }} 题，已作答 {{ answeredCount }} 题</p>
              </div>
              <div class="quiz-progress" role="status">
                作答进度 <b class="mm-num">{{ answeredCount }} / {{ items.length }}</b>
              </div>
            </header>

            <div v-if="!quizLoading && !items.length" class="inline-empty">这份测验还没有题目。</div>

            <div v-else class="question-list">
              <article
                v-for="(item, index) in items"
                :id="`assess-q-${item.id}`"
                :key="item.id"
                class="question-block"
              >
                <QuizQuestionInput
                  :item="item"
                  :index="index"
                  :model-value="answers[item.id] ?? ''"
                  @update:model-value="answers[item.id] = $event"
                />
                <div v-if="detailFor(item.id)" class="feedback" role="status">
                  <div class="feedback-head">
                    <StatusBadge
                      :label="detailFor(item.id)!.correct ? '正确' : '错误'"
                      :tone="detailFor(item.id)!.correct ? 'success' : 'danger'"
                      size="small"
                    />
                    <span class="mm-muted">得分 {{ pct(detailFor(item.id)!.score) }}</span>
                  </div>
                  <div v-if="detailFor(item.id)!.explanation" class="feedback-text">
                    解析：{{ detailFor(item.id)!.explanation }}
                  </div>
                  <div v-if="detailFor(item.id)!.feedback" class="feedback-text">
                    {{ detailFor(item.id)!.feedback }}
                  </div>
                </div>
              </article>
            </div>

            <footer class="submit-bar">
              <div v-if="result" class="result-summary" role="status">
                本次得分 <b class="mm-num">{{ scoreText }}</b>（{{ pct(result.score) }}）
                <StatusBadge v-if="result.degraded" label="部分参考评分" tone="warning" size="small" />
              </div>
              <div v-else class="mm-muted submit-hint">
                {{ answeredCount === items.length && items.length ? '所有题目已作答，可以提交。' : `还有 ${items.length - answeredCount} 题未作答。` }}
              </div>
              <el-button type="primary" :loading="submitting" :disabled="!items.length" @click="submit">
                提交作答
              </el-button>
            </footer>
          </section>

          <section v-if="result" class="result-block">
            <h3>掌握度变化</h3>
            <div v-if="!result.mastery.length" class="mm-muted empty-line">本次作答未关联知识点。</div>
            <div v-else class="mastery-change-list">
              <div v-for="row in result.mastery" :key="row.kp_id" class="mastery-change-row">
                <span class="mastery-kp">{{ row.kp_title || `知识点 ${row.kp_id}` }}</span>
                <span class="mm-num mastery-delta">{{ pct(row.before) }} → <b>{{ pct(row.after) }}</b></span>
                <span class="mm-muted">累计 {{ row.attempts }} 次</span>
              </div>
            </div>
            <div v-if="result.weak_knowledge_points.length" class="weak-row">
              <span class="mm-muted">建议复习：</span>
              <el-tag
                v-for="point in result.weak_knowledge_points"
                :key="point.kp_id"
                size="small"
                type="warning"
                effect="plain"
              >
                {{ point.title }}
              </el-tag>
            </div>
          </section>
        </template>

        <EmptyState
          v-else
          title="从上方选择一个测验开始"
          description="答案与解析只在提交后显示。"
          tone="select"
        />
      </main>

      <aside class="assess-side">
        <section class="side-block">
          <h3>题号导航</h3>
          <p v-if="!items.length" class="mm-muted side-empty">选择测验后显示题号。</p>
          <div v-else class="question-nav">
            <button
              v-for="(item, index) in items"
              :key="item.id"
              type="button"
              class="nav-num mm-num"
              :class="{
                answered: Boolean((answers[item.id] ?? '').trim()),
                correct: detailFor(item.id)?.correct === true,
                wrong: detailFor(item.id)?.correct === false,
              }"
              :aria-label="`第 ${index + 1} 题${(answers[item.id] ?? '').trim() ? '，已作答' : '，未作答'}`"
              @click="scrollToQuestion(item.id)"
            >
              {{ index + 1 }}
            </button>
          </div>
          <div v-if="items.length" class="nav-legend">
            <span><i class="dot answered"></i>已作答</span>
            <span><i class="dot"></i>未作答</span>
            <span><i class="dot correct"></i>正确</span>
            <span><i class="dot wrong"></i>错误</span>
          </div>
        </section>

        <section class="side-block">
          <h3>掌握情况</h3>
          <p v-if="!mastery.length" class="mm-muted side-empty">还没有测评记录，完成练习后显示。</p>
          <div v-else class="mastery-list">
            <div v-for="row in mastery" :key="row.kp_id" class="mastery-row">
              <div class="mastery-head">
                <span class="mastery-name">{{ row.kp_title }}</span>
                <StatusBadge
                  v-if="row.weak"
                  label="薄弱"
                  tone="danger"
                  size="small"
                />
              </div>
              <div class="mini-bar" aria-hidden="true">
                <span :style="{ width: `${Math.round(row.mastery * 100)}%` }"></span>
              </div>
              <div class="mm-muted mastery-meta">
                掌握度 {{ pct(row.mastery) }} · 作答 {{ row.attempts }} 次
              </div>
            </div>
          </div>
        </section>

        <section class="side-block">
          <details>
            <summary class="side-summary">
              <span>历史作答</span>
              <span class="mm-muted">{{ attempts.length }} 条</span>
            </summary>
            <p v-if="!attempts.length" class="mm-muted side-empty">还没有作答记录。</p>
            <div v-else class="history-list">
              <button
                v-for="row in attempts"
                :key="row.id"
                type="button"
                class="history-row"
                @click="openAttempt(row)"
              >
                <span>{{ formatAttemptDate(row.submitted_at || row.created_at) }}</span>
                <span class="mm-num">{{ pct(row.score) }}</span>
              </button>
            </div>
          </details>
        </section>
      </aside>
    </div>

    <el-dialog v-model="attemptDialog" title="历史作答详情" width="720px">
      <template v-if="attemptDetail">
        <div class="mm-muted detail-summary">
          得分 {{ pct(attemptDetail.score) }} · 答对 {{ attemptDetail.correct }} 题
          <el-tag v-if="attemptDetail.degraded" size="small" type="warning" effect="plain" class="ml8">
            含参考评分
          </el-tag>
        </div>
        <div v-for="row in attemptDetail.details" :key="row.quiz_item_id" class="detail-row">
          <StatusBadge :label="row.correct ? '正确' : '错误'" :tone="row.correct ? 'success' : 'danger'" size="small" />
          <span>{{ row.stem || '题目内容' }}</span>
          <span class="mm-muted">得分 {{ pct(row.score) }}</span>
          <div v-if="row.feedback" class="mm-muted detail-text">{{ row.feedback }}</div>
          <div v-if="row.explanation" class="mm-muted detail-text">解析：{{ row.explanation }}</div>
        </div>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.kp-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  padding: 9px 12px;
  margin-bottom: 14px;
  border: 1px solid var(--mm-info-border);
  background: var(--mm-info-bg);
  color: var(--mm-info);
  border-radius: 6px;
  font-size: 13px;
}

.assess-layout {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 300px;
  gap: 20px;
  align-items: start;
}

.question-main {
  min-width: 0;
}

.quiz-switcher {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  padding: 12px 14px;
  margin-bottom: 14px;
  background: var(--mm-surface);
  border: 1px solid var(--mm-border);
  border-radius: var(--mm-radius-panel);
}

.switcher-label {
  font-size: 13px;
  font-weight: 600;
  color: var(--mm-text-secondary);
}

.quiz-sheet,
.result-block {
  background: var(--mm-surface);
  border: 1px solid var(--mm-border);
  border-radius: var(--mm-radius-panel);
  margin-bottom: 16px;
}

.quiz-sheet-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 16px;
  padding: 16px 18px;
  border-bottom: 1px solid var(--mm-border);
}

.quiz-sheet-head h2 {
  margin: 0 0 4px;
  font-size: 18px;
  font-weight: 600;
}

.quiz-sheet-head p {
  margin: 0;
  font-size: 12.5px;
}

.quiz-progress {
  font-size: 12.5px;
  color: var(--mm-text-secondary);
  white-space: nowrap;
}

.question-list {
  padding: 4px 18px;
}

.question-block {
  padding: 16px 0;
  border-bottom: 1px solid var(--el-border-color-lighter);
  scroll-margin-top: 16px;
}

.question-block:last-child {
  border-bottom: none;
}

.feedback {
  margin-top: 10px;
  padding: 9px 10px;
  border-radius: 6px;
  background: var(--mm-surface-subtle);
  border: 1px solid var(--mm-border);
  font-size: 12.5px;
}

.feedback-head {
  display: flex;
  align-items: center;
  gap: 8px;
}

.feedback-text {
  margin-top: 4px;
  color: var(--mm-text-secondary);
  line-height: 1.6;
}

.submit-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding: 12px 18px;
  border-top: 1px solid var(--mm-border);
}

.submit-hint,
.result-summary {
  font-size: 13px;
  color: var(--mm-text-secondary);
}

.result-summary {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.result-block {
  padding: 14px 18px;
}

.result-block h3 {
  margin: 0 0 10px;
  font-size: 15px;
  font-weight: 600;
}

.mastery-change-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.mastery-change-row {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  font-size: 13px;
}

.mastery-kp {
  flex: 1;
  min-width: 160px;
  font-weight: 500;
}

.mastery-delta {
  color: var(--mm-text-secondary);
}

.weak-row {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  margin-top: 12px;
  font-size: 12.5px;
}

.assess-side {
  display: flex;
  flex-direction: column;
  gap: 14px;
  position: sticky;
  top: 0;
}

.side-block {
  background: var(--mm-surface);
  border: 1px solid var(--mm-border);
  border-radius: var(--mm-radius-panel);
  padding: 14px 16px;
}

.side-block h3 {
  margin: 0 0 10px;
  font-size: 14px;
  font-weight: 600;
}

.side-empty {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.6;
}

.question-nav {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.nav-num {
  width: 32px;
  height: 32px;
  border: 1px solid var(--mm-control-border);
  border-radius: 6px;
  background: var(--mm-surface);
  color: var(--mm-text-secondary);
  font-size: 12px;
  cursor: pointer;
}

.nav-num:hover {
  border-color: var(--mm-primary);
  color: var(--mm-primary);
}

.nav-num.answered {
  background: var(--mm-primary-soft);
  border-color: var(--mm-selected-border);
  color: var(--mm-primary-active);
}

.nav-num.correct {
  background: var(--mm-success-bg);
  border-color: var(--mm-success-border);
  color: var(--mm-success);
}

.nav-num.wrong {
  background: var(--mm-danger-bg);
  border-color: var(--mm-danger-border);
  color: var(--mm-danger);
}

.nav-legend {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 10px;
  margin-top: 10px;
  font-size: 11.5px;
  color: var(--mm-text-muted);
}

.nav-legend span {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.dot {
  width: 7px;
  height: 7px;
  border-radius: 2px;
  border: 1px solid var(--mm-control-border);
  background: var(--mm-surface);
}

.dot.answered {
  background: var(--mm-primary-soft);
  border-color: var(--mm-primary);
}
.dot.correct {
  background: var(--mm-success);
  border-color: var(--mm-success);
}
.dot.wrong {
  background: var(--mm-danger);
  border-color: var(--mm-danger);
}

.mastery-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.mastery-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}

.mastery-name {
  font-size: 13px;
  font-weight: 500;
  color: var(--mm-text);
}

.mini-bar {
  height: 6px;
  border-radius: 3px;
  background: var(--mm-surface-subtle);
  overflow: hidden;
  margin: 5px 0 4px;
}

.mini-bar span {
  display: block;
  height: 100%;
  background: var(--mm-primary);
  border-radius: 3px;
}

.mastery-meta {
  font-size: 11.5px;
}

.side-summary {
  display: flex;
  align-items: center;
  justify-content: space-between;
  cursor: pointer;
  font-size: 14px;
  font-weight: 600;
}

.history-list {
  display: flex;
  flex-direction: column;
  gap: 4px;
  margin-top: 10px;
}

.history-row {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  border: none;
  border-bottom: 1px dashed var(--mm-border);
  background: transparent;
  padding: 6px 2px;
  font-size: 12.5px;
  color: var(--mm-text-secondary);
  cursor: pointer;
}

.history-row:hover {
  color: var(--mm-primary);
}

.empty-line {
  font-size: 12.5px;
}

.inline-empty {
  padding: 24px 18px;
  color: var(--mm-text-muted);
  font-size: 13px;
}

.assess-skeleton {
  padding: 20px;
  background: var(--mm-surface);
  border: 1px solid var(--mm-border);
  border-radius: var(--mm-radius-panel);
}

.detail-summary {
  margin-bottom: 10px;
  font-size: 13px;
}

.detail-row {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 8px 0;
  border-bottom: 1px dashed var(--mm-border);
  font-size: 13px;
}

.detail-text {
  font-size: 12.5px;
  line-height: 1.6;
}

@media (max-width: 980px) {
  .assess-layout {
    grid-template-columns: 1fr;
  }
  .assess-side {
    position: static;
  }
}
</style>
