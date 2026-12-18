<script setup lang="ts">
/**
 * 错题详情与重新练习：展示原题、学生作答、正确答案/参考答案、评分反馈、
 * 历史作答与关联知识点；重新练习复用现有答题控件与评分流程。
 */
import { computed, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import * as api from '@/api/wrongQuestions'
import QuizQuestionInput from '@/components/QuizQuestionInput.vue'
import MarkdownView from '@/components/MarkdownView.vue'
import { formatDateTime } from '@/utils/format'
import { percent } from '@/utils/teaching'
import {
  QUESTION_TYPE_LABELS,
  REVIEW_STATUS_LABELS,
  reviewStatusTone,
} from '@/api/wrongQuestions'
import type { WrongPracticeResult, WrongQuestionDetail } from '@/api/wrongQuestions'
import PageHeader from '@/components/ui/PageHeader.vue'

const route = useRoute()
const router = useRouter()
const wrongId = computed(() => Number(route.params.wrongId))

const detail = ref<WrongQuestionDetail | null>(null)
const loading = ref(false)
const practiceAnswer = ref('')
const practiceLoading = ref(false)
const practiceResult = ref<WrongPracticeResult | null>(null)

onMounted(load)

async function load(): Promise<void> {
  loading.value = true
  try {
    detail.value = await api.getWrongQuestionDetail(wrongId.value)
  } finally {
    loading.value = false
  }
}

async function submitPractice(): Promise<void> {
  if (!detail.value) return
  if (!practiceAnswer.value.trim()) {
    ElMessage.warning('请先作答')
    return
  }
  practiceLoading.value = true
  try {
    const result = await api.practiceWrongQuestion(wrongId.value, practiceAnswer.value)
    practiceResult.value = result
    ElMessage.success('已批改并更新复习状态')
    await load()
  } finally {
    practiceLoading.value = false
  }
}

function goChapter(): void {
  const kpId = detail.value?.knowledge_point.kp_id
  const courseUuid = detail.value?.course.course_uuid
  if (!kpId || !courseUuid) return
  router.push({
    name: 'learn-chapter',
    params: { courseUuid, kpId: String(kpId) },
  })
}

const typeLabel = computed(() => {
  const type = detail.value?.question.question_type ?? ''
  return QUESTION_TYPE_LABELS[type] ?? type
})

const practiceDetail = computed<Record<string, any> | null>(() => {
  const details = (practiceResult.value?.details ?? []) as Array<Record<string, any>>
  return details[0] ?? null
})

const questionForInput = computed(() => {
  const q = detail.value?.question
  if (!q) return null
  return {
    id: q.quiz_item_id,
    question_type: q.question_type,
    stem: q.stem,
    options: q.options,
  }
})
</script>

<template>
  <div class="mm-page mistake-detail-page">
    <PageHeader eyebrow="错题本" title="错题详情与重练" subtitle="查看原始题目、作答反馈与解析；重新练习会创建新记录，不覆盖历史。">
      <template #actions>
        <el-button @click="router.push({ name: 'learn-mistakes' })">← 返回错题本</el-button>
        <el-tag
          v-if="detail"
          size="small"
          :type="reviewStatusTone(detail.review_status)"
          effect="plain"
        >
          {{ REVIEW_STATUS_LABELS[detail.review_status] ?? detail.review_status }}
        </el-tag>
      </template>
    </PageHeader>

    <div v-loading="loading">
      <template v-if="detail">
        <el-row :gutter="16">
          <el-col :xs="24" :lg="14">
            <el-card shadow="never" class="block">
              <template #header>
                <div class="card-head">
                  <span>原始题目</span>
                  <span class="mm-muted small">
                    {{ detail.course.course_name }}
                    <template v-if="detail.knowledge_point.kp_title">
                      · {{ detail.knowledge_point.kp_code }} {{ detail.knowledge_point.kp_title }}
                    </template>
                  </span>
                </div>
              </template>
              <div class="q-tags">
                <el-tag size="small" effect="plain">{{ typeLabel }}</el-tag>
                <span class="mm-muted small">错误 {{ detail.wrong_count }} 次 · 连续答对 {{ detail.consecutive_correct_count }} 次</span>
              </div>
              <div class="question-stem">{{ detail.question.stem }}</div>
              <div v-if="detail.question.options?.length" class="options">
                <div v-for="(option, index) in detail.question.options" :key="index" class="option-row">
                  <b>{{ String.fromCharCode(65 + index) }}.</b> {{ option }}
                </div>
              </div>

              <div class="answer-grid">
                <div class="answer-cell wrong">
                  <div class="cell-label">学生最近错误作答</div>
                  <div class="cell-value">{{ detail.latest_wrong.answer || '（未作答）' }}</div>
                  <div class="mm-muted small">
                    得分 {{ percent(detail.latest_wrong.score, 0) }} · {{ detail.latest_wrong.correct ? '判定正确' : '判定错误' }}
                  </div>
                </div>
                <div class="answer-cell right">
                  <div class="cell-label">正确答案 / 参考答案</div>
                  <div class="cell-value">{{ detail.question.correct_answer || '—' }}</div>
                  <div v-if="detail.question.explanation" class="mm-muted small">
                    解析：{{ detail.question.explanation }}
                  </div>
                </div>
              </div>

              <template v-if="detail.latest_wrong.matched_points.length || detail.latest_wrong.missing_points.length">
                <div class="sub-title">评分要点反馈</div>
                <div class="point-row">
                  <el-tag
                    v-for="point in detail.latest_wrong.matched_points"
                    :key="`m-${point}`"
                    size="small"
                    type="success"
                    effect="plain"
                  >
                    命中：{{ point }}
                  </el-tag>
                  <el-tag
                    v-for="point in detail.latest_wrong.missing_points"
                    :key="`x-${point}`"
                    size="small"
                    type="danger"
                    effect="plain"
                  >
                    缺失：{{ point }}
                  </el-tag>
                </div>
              </template>
              <p v-if="detail.latest_wrong.feedback" class="feedback-text">
                {{ detail.latest_wrong.feedback }}
              </p>
            </el-card>

            <!-- 重新练习 -->
            <el-card shadow="never" class="block practice-card">
              <template #header>
                <div class="card-head">
                  <span>重新练习</span>
                  <span class="mm-muted small">每次练习都会创建新的作答记录，不覆盖历史</span>
                </div>
              </template>
              <template v-if="questionForInput">
                <QuizQuestionInput
                  :item="questionForInput"
                  :index="0"
                  v-model="practiceAnswer"
                />
              </template>
              <div class="action-row">
                <el-button type="primary" :loading="practiceLoading" @click="submitPractice">
                  提交练习并批改
                </el-button>
                <span class="mm-muted small">
                  连续两次完整答对后自动标记「已掌握」
                </span>
              </div>
              <div v-if="practiceResult" class="practice-result">
                <div class="result-head">
                  <el-tag
                    size="small"
                    :type="practiceDetail?.correct ? 'success' : 'danger'"
                    effect="plain"
                  >
                    {{ practiceDetail?.correct ? '答对' : '答错' }} · 得分 {{ percent(practiceDetail?.score ?? 0, 0) }}
                  </el-tag>
                  <span class="mm-muted small">
                    当前状态：{{ REVIEW_STATUS_LABELS[practiceResult.wrong_question.review_status] ?? practiceResult.wrong_question.review_status }}
                    · 错误 {{ practiceResult.wrong_question.wrong_count }} 次
                    · 连续答对 {{ practiceResult.wrong_question.consecutive_correct_count }} 次
                  </span>
                </div>
                <div v-if="practiceDetail?.matched_points?.length || practiceDetail?.missing_points?.length" class="point-row">
                  <el-tag
                    v-for="point in practiceDetail?.matched_points ?? []"
                    :key="`pm-${point}`"
                    size="small"
                    type="success"
                    effect="plain"
                  >
                    命中：{{ point }}
                  </el-tag>
                  <el-tag
                    v-for="point in practiceDetail?.missing_points ?? []"
                    :key="`px-${point}`"
                    size="small"
                    type="danger"
                    effect="plain"
                  >
                    缺失：{{ point }}
                  </el-tag>
                </div>
                <p v-if="practiceDetail?.feedback" class="feedback-text">
                  {{ practiceDetail.feedback }}
                </p>
              </div>
            </el-card>
          </el-col>

          <el-col :xs="24" :lg="10">
            <el-card shadow="never" class="block">
              <template #header><span>复习状态</span></template>
              <div class="state-grid">
                <div><span class="mm-muted">首次错误：</span>{{ formatDateTime(detail.first_wrong_at) }}</div>
                <div><span class="mm-muted">最近错误：</span>{{ formatDateTime(detail.last_wrong_at) }}</div>
                <div><span class="mm-muted">最近复习：</span>{{ formatDateTime(detail.last_reviewed_at) }}</div>
                <div><span class="mm-muted">已掌握时间：</span>{{ formatDateTime(detail.mastered_at) }}</div>
              </div>
            </el-card>

            <el-card shadow="never" class="block">
              <template #header><span>关联知识点</span></template>
              <template v-if="detail.knowledge_point.kp_id">
                <div class="kp-title">
                  {{ detail.knowledge_point.kp_code }} {{ detail.knowledge_point.kp_title }}
                </div>
                <div class="mm-muted small">
                  {{ detail.course.course_name }} · 第 {{ detail.knowledge_point.chapter_no ?? '—' }} 章
                </div>
                <el-button
                  type="primary"
                  plain
                  size="small"
                  class="chapter-link"
                  @click="goChapter"
                >
                  进入章节学习 →
                </el-button>
              </template>
              <span v-else class="mm-muted">该题未关联知识点</span>

              <template v-if="detail.knowledge_excerpts.length">
                <div class="sub-title">相关知识内容</div>
                <div v-for="(excerpt, index) in detail.knowledge_excerpts" :key="index" class="excerpt">
                  <div class="excerpt-title">{{ excerpt.title }}</div>
                  <MarkdownView :content="excerpt.excerpt" compact />
                </div>
              </template>
            </el-card>

            <el-card shadow="never" class="block">
              <template #header><span>历史作答记录（{{ detail.history.length }}）</span></template>
              <el-empty v-if="!detail.history.length" description="暂无记录" :image-size="50" />
              <div v-for="row in detail.history" :key="row.attempt_id" class="history-item">
                <div class="history-head">
                  <span class="mm-muted small">{{ formatDateTime(row.created_at) }}</span>
                  <el-tag
                    size="small"
                    :type="row.fully_correct ? 'success' : row.correct ? 'warning' : 'danger'"
                    effect="plain"
                  >
                    {{ row.fully_correct ? '完整答对' : row.correct ? '部分正确' : '错误' }}
                    · {{ percent(row.score, 0) }}
                  </el-tag>
                </div>
                <div class="history-answer">作答：{{ row.answer || '（未作答）' }}</div>
                <div v-if="row.feedback" class="mm-muted small">{{ row.feedback }}</div>
              </div>
            </el-card>
          </el-col>
        </el-row>
      </template>
      <el-empty :image-size="48" v-else-if="!loading" description="错题记录不存在或无权查看" />
    </div>
  </div>
</template>

<style scoped>
.title-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.block {
  margin-bottom: 16px;
  border-radius: var(--mm-radius);
}
.card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}
.q-tags {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 8px;
}
.question-stem {
  font-size: 16px;
  font-weight: 600;
  line-height: 1.65;
}
.options {
  margin-top: 10px;
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 13px;
}
.option-row {
  background: var(--mm-surface-subtle);
  border-radius: 6px;
  padding: 5px 10px;
}
.answer-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
  margin-top: 14px;
}
.answer-cell {
  border-radius: 8px;
  padding: 10px 12px;
  border: 1px solid var(--mm-border);
}
.answer-cell.wrong {
  background: var(--mm-danger-bg);
  border-color: var(--mm-danger-border);
}
.answer-cell.right {
  background: var(--mm-success-bg);
  border-color: var(--mm-success-border);
}
.cell-label {
  font-size: 12px;
  color: var(--mm-muted);
  margin-bottom: 4px;
}
.cell-value {
  font-size: 14px;
  font-weight: 500;
  white-space: pre-wrap;
}
.sub-title {
  font-weight: 600;
  font-size: 13px;
  margin: 14px 0 8px;
}
.point-row {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 8px;
}
.feedback-text {
  margin: 10px 0 0;
  font-size: 13px;
  white-space: pre-wrap;
  color: var(--mm-text);
}
.practice-card {
  border-color: var(--mm-info-border);
}
.action-row {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  margin-top: 12px;
}
.practice-result {
  margin-top: 14px;
  border-top: 1px dashed var(--mm-border);
  padding-top: 12px;
}
.result-head {
  display: flex;
  gap: 8px;
  align-items: center;
  flex-wrap: wrap;
}
.state-grid {
  display: flex;
  flex-direction: column;
  gap: 6px;
  font-size: 13px;
}
.kp-title {
  font-weight: 600;
  font-size: 14px;
}
.chapter-link {
  margin-top: 10px;
}
.excerpt {
  border: 1px solid var(--mm-border);
  border-radius: 8px;
  padding: 8px 10px;
  margin-bottom: 8px;
  background: var(--mm-surface-subtle);
}
.excerpt-title {
  font-size: 12.5px;
  font-weight: 600;
  margin-bottom: 4px;
}
.history-item {
  border-bottom: 1px dashed var(--mm-border);
  padding: 8px 0;
}
.history-item:last-child {
  border-bottom: none;
}
.history-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.history-answer {
  font-size: 13px;
  margin: 4px 0;
  white-space: pre-wrap;
}
.small {
  font-size: 12px;
}
@media (max-width: 900px) {
  .answer-grid {
    grid-template-columns: 1fr;
  }
}
</style>
