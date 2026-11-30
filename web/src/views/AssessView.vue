<script setup lang="ts">
/**
 * 练习测评：选测验 → 作答 → 提交批改 → 查看掌握度与薄弱点。
 *
 * 学生看不到答案（后端不下发），提交后才拿到逐题解析。
 */
import { computed, onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import * as mech from '@/api/mechmind'
import { useCourseStore } from '@/stores/course'
import type { MasteryRow, QuizItemView, Resource } from '@/api/types'

const route = useRoute()
const router = useRouter()
const store = useCourseStore()
const courseUuid = computed(() => String(route.params.courseUuid))

function backToCourse(): void {
  router.push({ name: 'course-detail', params: { courseUuid: courseUuid.value } })
}

/**
 * 章节筛选：从章节学习页带 `?kp_id=` 进来时，只列出本章的测验，
 * 不混入其他课程/章节的题目（后端按 kp_id 精确过滤）。
 */
const kpFilter = computed<number | null>(() => {
  const raw = route.query.kp_id
  const value = Number(raw)
  return raw !== undefined && Number.isFinite(value) && value > 0 ? value : null
})

/** 章节筛选时的标题提示（课程名 + 章节名从课程详情里取，不发额外请求）。 */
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

const attempts = ref<Array<Record<string, any>>>([])
const attemptDialog = ref(false)
const attemptDetail = ref<Record<string, any> | null>(null)

const result = ref<{
  attempt_id: number
  score: number
  total: number
  correct: number
  details: Array<Record<string, any>>
  mastery: Array<{ kp_id: number; before: number; after: number; attempts: number }>
  weak_knowledge_points: Array<{ kp_id: number; title: string }>
  degraded: boolean
} | null>(null)

onMounted(async () => {
  await store.loadCourse(courseUuid.value)
  await refresh()
})

const loadError = ref('')

async function refresh(): Promise<void> {
  loading.value = true
  loadError.value = ''
  try {
    const [list, rows] = await Promise.all([
      mech.listResources({
        course_uuid: courseUuid.value,
        resource_type: 'quiz',
        status: 'approved',
        kp_id: kpFilter.value ?? undefined,
      }),
      mech.getMastery(courseUuid.value),
    ])
    // 学生只能取到 approved；教师能看到 draft，但只有 approved 适合作答
    quizzes.value = list.filter((row) => row.status === 'approved')
    mastery.value = rows
    attempts.value = await mech.listAttempts(courseUuid.value)
    // 从章节学习页带 kp_id 进来：直接打开本章第一份测验，省一步点击。
    // 自动开测失败只退化为“不自动打开”，不把整个测验列表拖进 catch。
    if (kpFilter.value !== null && quizzes.value.length && !selected.value) {
      try {
        await choose(quizzes.value[0])
      } catch {
        selected.value = null
      }
    }
  } catch (error) {
    loadError.value = error instanceof Error ? error.message : '加载失败'
  } finally {
    loading.value = false
  }
}

async function choose(quiz: Resource): Promise<void> {
  selected.value = quiz
  result.value = null
  Object.keys(answers).forEach((key) => delete answers[Number(key)])
  items.value = await mech.quizItems(quiz.id)
}

function optionsOf(item: QuizItemView): string[] {
  return item.options ?? []
}

function optionLetter(index: number): string {
  return String.fromCharCode(65 + index)
}

function toggleMulti(item: QuizItemView, value: string): void {
  const current = (answers[item.id] ?? '').split(',').filter(Boolean)
  const next = current.includes(value) ? current.filter((v) => v !== value) : [...current, value]
  answers[item.id] = next.join(',')
}

function isMultiChecked(item: QuizItemView, value: string): boolean {
  return (answers[item.id] ?? '').split(',').includes(value)
}

async function submit(): Promise<void> {
  if (!selected.value) return
  const missing = items.value.filter((item) => !(answers[item.id] ?? '').trim())
  if (missing.length) {
    ElMessage.warning(`还有 ${missing.length} 题未作答`)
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
    ElMessage.success('已批改')
    await refresh()
  } catch {
    // 422/403 的具体原因已由 http 拦截器统一提示，这里只结束 loading。
  } finally {
    submitting.value = false
  }
}

async function openAttempt(row: Record<string, any>): Promise<void> {
  attemptDetail.value = await mech.getAttempt(row.id as number)
  attemptDialog.value = true
}

function detailFor(itemId: number): Record<string, any> | undefined {
  return result.value?.details.find((row) => row.quiz_item_id === itemId)
}

/** 取消章节筛选：路由变化会重建本页并重新加载，不在这里重复 refresh。 */
function clearKpFilter(): void {
  selected.value = null
  void router.replace({ name: 'assess', params: { courseUuid: courseUuid.value } })
}

const scoreText = computed(() => {
  if (!result.value) return ''
  const total = result.value.total || 1
  return `${result.value.correct} / ${total}`
})
</script>

<template>
  <div class="mm-page">
    <div class="mm-page-title">
      <div class="title-row">
        <h2>练习测评</h2>
        <span class="mm-muted sub-inline">提交后自动批改，并根据答题情况更新知识点掌握度</span>
        <el-button text size="small" class="back-link" @click="backToCourse">← 返回课程</el-button>
      </div>
    </div>

    <el-alert
      v-if="kpFilter !== null && store.current?.course.name"
      class="kp-filter"
      type="info"
      :closable="false"
      show-icon
    >
      <template #title>
        <span>
          正在练习《{{ store.current?.course.name ?? '' }}》的「{{ kpFilterTitle }}」，只显示本章测验
        </span>
      </template>
      <el-button size="small" text @click="clearKpFilter">查看本课程全部测验</el-button>
    </el-alert>

    <div class="layout">
      <div class="left">
        <el-card shadow="never" class="block">
          <template #header><span>可用测验</span></template>
          <el-skeleton v-if="loading" :rows="3" animated />
          <el-alert
            v-else-if="loadError"
            type="error"
            show-icon
            :closable="false"
            title="加载失败"
            :description="loadError"
          />
          <div v-else-if="!quizzes.length" class="mm-muted empty">
            还没有可作答的测验，请稍后再来看看。
          </div>
          <div
            v-for="quiz in quizzes"
            :key="quiz.id"
            class="quiz-item"
            :class="{ active: selected?.id === quiz.id }"
            @click="choose(quiz)"
          >
            <div class="quiz-title">{{ quiz.title }}</div>
            <div class="mm-muted quiz-meta">
              {{ (quiz.content?.questions ?? []).length }} 题
              <span v-if="quiz.degraded">· 基础练习</span>
            </div>
          </div>
        </el-card>

        <el-card shadow="never" class="block">
          <template #header><span>历史作答</span></template>
          <el-empty v-if="!attempts.length" description="还没有作答记录" :image-size="60" />
          <el-table v-else :data="attempts" size="small">
            <el-table-column prop="id" label="#" width="60" />
            <el-table-column label="得分" width="90">
              <template #default="{ row }">{{ (row.score * 100).toFixed(0) }}%</template>
            </el-table-column>
            <el-table-column prop="correct" label="答对" width="70" />
            <el-table-column label="操作" width="80">
              <template #default="{ row }">
                <el-button text size="small" @click="openAttempt(row)">详情</el-button>
              </template>
            </el-table-column>
          </el-table>
        </el-card>

        <el-card shadow="never" class="block">
          <template #header><span>掌握度</span></template>
          <el-empty v-if="!mastery.length" description="还没有测评记录" :image-size="60" />
          <div v-for="row in mastery" :key="row.kp_id" class="mastery-row">
            <div class="mastery-head">
              <span>{{ row.kp_code }} {{ row.kp_title }}</span>
              <el-tag v-if="row.weak" size="small" type="danger" effect="plain">薄弱</el-tag>
            </div>
            <el-progress
              :percentage="Math.round(row.mastery * 100)"
              :status="row.mastery >= 0.6 ? 'success' : 'warning'"
              :stroke-width="8"
            />
            <div class="mm-muted mastery-meta">作答 {{ row.attempts }} 次 · 最近 {{ (row.last_score * 100).toFixed(0) }}%</div>
          </div>
        </el-card>
      </div>

      <div class="right">
        <el-empty v-if="!selected" description="从左侧选择一个测验开始" />
        <template v-else>
          <el-card shadow="never" class="block">
            <template #header>
              <div class="quiz-header">
                <span>{{ selected.title }}</span>
                <el-tag v-if="selected.degraded" size="small" type="warning" effect="plain">
                  基础练习
                </el-tag>
              </div>
            </template>

            <div v-for="(item, index) in items" :key="item.id" class="question">
              <div class="stem">
                <span class="num">{{ index + 1 }}.</span>
                <span>{{ item.stem }}</span>
                <el-tag size="small" effect="plain" class="type-tag">
                  {{ { single_choice: '单选', multi_choice: '多选', true_false: '判断', short_answer: '简答' }[item.question_type] }}
                </el-tag>
              </div>

              <el-radio-group
                v-if="item.question_type === 'single_choice' || item.question_type === 'true_false'"
                v-model="answers[item.id]"
                class="options"
              >
                <el-radio
                  v-for="(option, optIndex) in item.question_type === 'true_false' ? ['true', 'false'] : optionsOf(item)"
                  :key="optIndex"
                  :value="item.question_type === 'true_false' ? option : optionLetter(optIndex)"
                >
                  {{ item.question_type === 'true_false' ? (option === 'true' ? '正确' : '错误') : `${optionLetter(optIndex)}. ${option}` }}
                </el-radio>
              </el-radio-group>

              <div v-else-if="item.question_type === 'multi_choice'" class="options">
                <el-checkbox
                  v-for="(option, optIndex) in optionsOf(item)"
                  :key="optIndex"
                  :model-value="isMultiChecked(item, optionLetter(optIndex))"
                  @change="toggleMulti(item, optionLetter(optIndex))"
                >
                  {{ optionLetter(optIndex) }}. {{ option }}
                </el-checkbox>
              </div>

              <el-input
                v-else
                v-model="answers[item.id]"
                type="textarea"
                :rows="3"
                placeholder="请分点作答"
              />

              <div v-if="detailFor(item.id)" class="feedback">
                <el-tag size="small" :type="detailFor(item.id)!.correct ? 'success' : 'danger'" effect="plain">
                  {{ detailFor(item.id)!.correct ? '正确' : '错误' }} · 得分
                  {{ (detailFor(item.id)!.score * 100).toFixed(0) }}%
                </el-tag>
                <div v-if="detailFor(item.id)!.explanation" class="mm-muted feedback-text">
                  解析：{{ detailFor(item.id)!.explanation }}
                </div>
                <div v-if="detailFor(item.id)!.feedback" class="mm-muted feedback-text">
                  {{ detailFor(item.id)!.feedback }}
                </div>
              </div>
            </div>

            <div class="submit-row">
              <el-button type="primary" :loading="submitting" @click="submit">提交作答</el-button>
              <span v-if="result" class="result-summary">
                得分 {{ scoreText }}（{{ (result.score * 100).toFixed(0) }}%）
                <el-tag v-if="result.degraded" size="small" type="warning" effect="plain" class="ml8">
                  部分题目为参考评分
                </el-tag>
              </span>
            </div>
          </el-card>

          <el-card v-if="result" shadow="never" class="block">
            <template #header><span>掌握度变化</span></template>
            <el-table :data="result.mastery" size="small">
              <el-table-column prop="kp_title" label="知识点" min-width="160" />
              <el-table-column label="作答前" width="100">
                <template #default="{ row }">{{ (row.before * 100).toFixed(0) }}%</template>
              </el-table-column>
              <el-table-column label="作答后" width="100">
                <template #default="{ row }">{{ (row.after * 100).toFixed(0) }}%</template>
              </el-table-column>
              <el-table-column prop="attempts" label="累计次数" width="100" />
            </el-table>
            <div v-if="result.weak_knowledge_points.length" class="weak">
              <span class="mm-muted">薄弱知识点：</span>
              <el-tag
                v-for="point in result.weak_knowledge_points"
                :key="point.kp_id"
                size="small"
                type="danger"
                effect="plain"
                class="mr6"
              >
                {{ point.title }}
              </el-tag>
            </div>
          </el-card>
        </template>
      </div>
    </div>

    <el-dialog v-model="attemptDialog" title="作答详情" width="720px">
      <template v-if="attemptDetail">
        <div class="mm-muted detail-summary">
          得分 {{ (attemptDetail.score * 100).toFixed(0) }}% · 答对 {{ attemptDetail.correct }} 题
          <el-tag v-if="attemptDetail.degraded" size="small" type="warning" effect="plain" class="ml8">
            含参考评分
          </el-tag>
        </div>
        <div v-for="row in attemptDetail.details" :key="row.quiz_item_id" class="detail-row">
          <el-tag size="small" :type="row.correct ? 'success' : 'danger'" effect="plain">
            {{ row.correct ? '正确' : '错误' }}
          </el-tag>
          <span>{{ row.stem || '题目内容' }}</span>
          <span class="mm-muted">得分 {{ (row.score * 100).toFixed(0) }}%</span>
          <div class="mm-muted detail-text">{{ row.feedback }}</div>
          <div v-if="row.explanation" class="mm-muted detail-text">解析：{{ row.explanation }}</div>
        </div>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.title-row {
  display: flex;
  align-items: baseline;
  gap: 10px;
  flex-wrap: wrap;
}

.sub-inline {
  font-size: 12.5px;
}

.back-link {
  margin-left: 2px;
}

.layout {
  display: grid;
  grid-template-columns: 320px 1fr;
  gap: 16px;
  align-items: start;
}

.block {
  margin-bottom: 16px;
  border-radius: var(--mm-radius);
}

.empty {
  font-size: 13px;
}

.quiz-item {
  border: 1px solid var(--mm-border);
  border-radius: 8px;
  padding: 10px 12px;
  margin-bottom: 8px;
  cursor: pointer;
  transition: 0.15s;
}

.quiz-item:hover,
.quiz-item.active {
  border-color: var(--mm-primary);
  background: #f7faff;
}

.quiz-title {
  font-weight: 500;
}

.quiz-meta {
  font-size: 12px;
  margin-top: 2px;
}

.mastery-row {
  margin-bottom: 12px;
}

.mastery-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 13px;
  margin-bottom: 4px;
}

.mastery-meta {
  font-size: 11px;
  margin-top: 2px;
}

.kp-filter {
  margin-bottom: 16px;
}

.quiz-header {
  display: flex;
  align-items: center;
  gap: 8px;
}

.question {
  padding: 14px 0;
  border-bottom: 1px dashed var(--mm-border);
}

.stem {
  display: flex;
  gap: 6px;
  align-items: baseline;
  font-weight: 500;
}

.num {
  color: var(--mm-primary);
  font-weight: 600;
}

.type-tag {
  margin-left: auto;
}

.options {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin-top: 10px;
  padding-left: 20px;
}

.feedback {
  margin-top: 8px;
  padding-left: 20px;
}

.feedback-text {
  font-size: 12px;
  margin-top: 4px;
}

.submit-row {
  display: flex;
  align-items: center;
  gap: 14px;
  padding-top: 14px;
}

.result-summary {
  font-size: 13px;
}

.ml8 {
  margin-left: 8px;
}

.detail-summary {
  font-size: 13px;
  margin-bottom: 10px;
}

.detail-row {
  display: flex;
  gap: 10px;
  align-items: baseline;
  flex-wrap: wrap;
  padding: 8px 0;
  border-bottom: 1px dashed var(--mm-border);
}

.detail-text {
  flex-basis: 100%;
  font-size: 12px;
}

.weak {
  margin-top: 10px;
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.mr6 {
  margin-right: 6px;
}

@media (max-width: 1000px) {
  .layout {
    grid-template-columns: 1fr;
  }
}
</style>
