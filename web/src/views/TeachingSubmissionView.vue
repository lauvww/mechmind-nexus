<script setup lang="ts">
/**
 * 工程作业提交查看与批改页。
 * 明确区分：AI 评分建议（只读参考）与教师最终确认成绩（独立字段）。
 */
import { computed, onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import * as api from '@/api/teaching'
import { formatDateTime } from '@/utils/format'
import { QUESTION_TYPE_LABELS, percent } from '@/utils/teaching'
import type { Submission } from '@/api/teaching'
import PageHeader from '@/components/ui/PageHeader.vue'

const route = useRoute()
const router = useRouter()
const submissionId = computed(() => Number(route.params.submissionId))

const submission = ref<Submission | null>(null)
const pageTitle = computed(() => {
  const type = submission.value?.task.task_type
  if (type === 'experiment') return '实验报告批改'
  if (type === 'quiz') return '练习测评批改'
  return '作业提交批改'
})
const loading = ref(false)
const aiLoading = ref(false)
const grading = ref(false)

const gradeForm = reactive({
  teacher_score_percent: 0,
  teacher_feedback: '',
})
const criteriaScores = ref<Array<{ name: string; score_percent: number; comment: string }>>([])

onMounted(load)

async function load(): Promise<void> {
  loading.value = true
  try {
    const row = await api.getSubmission(submissionId.value)
    submission.value = row
    initGradeForm(row)
  } finally {
    loading.value = false
  }
}

function initGradeForm(row: Submission): void {
  const teacherGrade = row.teacher_grade as Record<string, any> | null
  gradeForm.teacher_score_percent =
    row.teacher_score_ratio !== null ? Math.round(row.teacher_score_ratio * 100) : 0
  gradeForm.teacher_feedback = row.teacher_feedback || ''
  const existing = (teacherGrade?.criteria ?? []) as Array<Record<string, any>>
  criteriaScores.value = (row.task.rubric_json ?? []).map((item) => {
    const match = existing.find((entry) => entry.name === item.name)
    return {
      name: item.name,
      score_percent: match ? Math.round(Number(match.score_ratio ?? 0) * 100) : 0,
      comment: String(match?.comment ?? ''),
    }
  })
}

function adoptAiSuggestion(): void {
  if (!submission.value?.ai_suggestion) return
  const suggestion = submission.value.ai_suggestion as Record<string, any>
  gradeForm.teacher_score_percent = Math.round(Number(suggestion.score_ratio ?? 0) * 100)
  gradeForm.teacher_feedback = String(suggestion.feedback ?? '')
  const criteria = (suggestion.criteria ?? []) as Array<Record<string, any>>
  for (const row of criteriaScores.value) {
    const match = criteria.find((entry) => entry.name === row.name)
    if (match) {
      row.score_percent = Math.round(Number(match.score_ratio ?? 0) * 100)
      row.comment = String(match.comment ?? '')
    }
  }
  ElMessage.info('已把 AI 建议填入批改表单，请核对后点击「确认最终成绩」')
}

async function requestAiSuggestion(): Promise<void> {
  if (!submission.value) return
  aiLoading.value = true
  try {
    submission.value = await api.aiSuggestSubmission(submission.value.id)
    ElMessage.success('AI 评分建议已生成（仅供教师参考）')
  } finally {
    aiLoading.value = false
  }
}

async function confirmGrade(): Promise<void> {
  if (!submission.value) return
  grading.value = true
  try {
    submission.value = await api.gradeSubmission(submission.value.id, {
      teacher_score_ratio: Number(gradeForm.teacher_score_percent) / 100,
      teacher_feedback: gradeForm.teacher_feedback,
      rubric_results: criteriaScores.value.map((row) => ({
        name: row.name,
        score_ratio: Number(row.score_percent) / 100,
        comment: row.comment,
      })),
    })
    initGradeForm(submission.value)
    ElMessage.success('最终成绩已确认并保存')
  } finally {
    grading.value = false
  }
}

function back(): void {
  const offeringId = submission.value?.offering_id
  if (offeringId) {
    router.push({
      name: 'teach-class',
      params: { offeringId },
      query: { tab: 'grading' },
    })
  } else {
    router.back()
  }
}

const aiSuggestion = computed<Record<string, any> | null>(
  () => (submission.value?.ai_suggestion as Record<string, any> | null) ?? null,
)
const teacherCriteria = computed<Array<Record<string, any>>>(() => {
  const list = submission.value?.teacher_grade?.criteria
  return Array.isArray(list) ? list : []
})
</script>

<template>
  <div class="mm-page">
    <PageHeader
      eyebrow="教学管理 · 批改评分"
      :title="pageTitle"
      subtitle="AI 评分建议只作参考并与教师最终确认成绩分开保存，正式成绩以教学提交记录为准。"
    >
      <template #meta>
        <el-button text size="small" @click="back">← 返回教学班批改列表</el-button>
        <el-tag
          v-if="submission"
          size="small"
          :type="submission.grading_status === 'graded' ? 'success' : 'warning'"
          effect="plain"
        >
          {{ submission.grading_status === 'graded' ? '已批改' : '待批改' }}
        </el-tag>
      </template>
    </PageHeader>

    <div v-loading="loading">
      <template v-if="submission">
        <el-row :gutter="16">
          <el-col :xs="24" :lg="14">
            <el-card shadow="never" class="block">
              <template #header>
                <div class="card-head">
                  <span>{{ submission.task.title }}</span>
                  <span class="mm-muted small">
                    {{ submission.task.course_name }} · {{ submission.task.offering_name }}
                  </span>
                </div>
              </template>
              <div class="meta-grid">
                <div><span class="mm-muted">学生：</span>{{ submission.student.username || '未设置姓名' }}（{{ submission.student.email }}）</div>
                <div><span class="mm-muted">提交次数：</span>第 {{ submission.submission_no }} 次</div>
                <div><span class="mm-muted">提交时间：</span>{{ formatDateTime(submission.submitted_at) }}</div>
                <div><span class="mm-muted">满分：</span>{{ submission.task.total_points }} 分</div>
              </div>
              <p v-if="submission.task.description" class="task-desc">{{ submission.task.description }}</p>
              <div class="sub-title">学生提交内容</div>
              <div v-if="submission.answer_text" class="answer-box">{{ submission.answer_text }}</div>
              <div v-else class="mm-muted">（未填写文字答案）</div>
              <template v-if="submission.attachments.length">
                <div class="sub-title">附件</div>
                <div class="attachments">
                  <a
                    v-for="file in submission.attachments"
                    :key="file.media_uuid"
                    :href="file.url"
                    target="_blank"
                    rel="noopener noreferrer"
                    class="attachment-link"
                  >
                    {{ file.filename }}
                  </a>
                </div>
              </template>

              <!-- 实验任务记录：供教师批改时查看真实实验数据 -->
              <template v-if="submission.task.task_type === 'experiment' && submission.experiment_attempt">
                <div class="sub-title">实验记录</div>
                <div class="score-line">
                  {{ submission.experiment_attempt.experiment_title || '虚拟实验' }}
                  · 版本 v{{ submission.experiment_attempt.experiment_version }}
                  · 自动评分 {{ submission.experiment_attempt.score ?? '—' }}
                </div>
                <div class="mm-muted small">
                  参数：
                  <code>{{ JSON.stringify(submission.experiment_attempt.parameter_values || {}) }}</code>
                </div>
                <div v-if="submission.experiment_attempt.prediction_answers" class="mm-muted small">
                  预测：{{ JSON.stringify(submission.experiment_attempt.prediction_answers) }}
                </div>
                <div v-if="submission.experiment_attempt.observation_data" class="mm-muted small">
                  观察：{{ JSON.stringify(submission.experiment_attempt.observation_data) }}
                </div>
                <div v-if="submission.experiment_attempt.analysis_answers" class="mm-muted small">
                  分析：{{ JSON.stringify(submission.experiment_attempt.analysis_answers) }}
                </div>
                <p v-if="submission.experiment_attempt.teacher_feedback" class="grade-feedback">
                  {{ submission.experiment_attempt.teacher_feedback }}
                </p>
              </template>

              <!-- 测验任务自动批改结果 -->
              <template v-if="submission.task.task_type === 'quiz' && submission.attempt">
                <div class="sub-title">自动批改结果</div>
                <div class="score-line">
                  得分 {{ percent(submission.attempt.score, 1) }} · 折算
                  {{ submission.final_score ?? '—' }} / {{ submission.task.total_points }}
                  <el-tag v-if="submission.attempt.degraded" size="small" type="warning" effect="plain">
                    含参考评分
                  </el-tag>
                </div>
                <div v-for="detail in submission.attempt.details" :key="detail.quiz_item_id" class="attempt-row">
                  <el-tag size="small" :type="detail.correct ? 'success' : 'danger'" effect="plain">
                    {{ detail.correct ? '正确' : '错误' }}
                  </el-tag>
                  <span>{{ detail.stem }}</span>
                  <span class="mm-muted">作答：{{ detail.answer || '未作答' }} · 得分 {{ percent(detail.score) }}</span>
                  <div v-if="detail.feedback" class="mm-muted small">{{ detail.feedback }}</div>
                </div>
              </template>
            </el-card>

            <!-- AI 建议 -->
            <el-card v-if="submission.task.task_type === 'assignment'" shadow="never" class="block ai-card">
              <template #header>
                <div class="card-head">
                  <span>AI 评分建议（仅供教师参考，未确认前不作为最终成绩）</span>
                  <el-button type="primary" plain size="small" :loading="aiLoading" @click="requestAiSuggestion">
                    {{ aiSuggestion ? '重新生成 AI 建议' : '生成 AI 评分建议' }}
                  </el-button>
                </div>
              </template>
              <div v-if="!aiSuggestion" class="mm-muted">
                还没有 AI 建议。可点击右上角生成；AI 建议分只写入 AI 建议字段，不会自动成为最终成绩。
              </div>
              <template v-else>
                <div class="ai-score">
                  <div>
                    <div class="mm-muted small">AI 建议得分率</div>
                    <b>{{ percent(submission.ai_score_ratio, 1) }}</b>
                    <span v-if="aiSuggestion.suggested_score !== undefined" class="mm-muted small">
                      （建议折算 {{ aiSuggestion.suggested_score }} / {{ submission.task.total_points }} 分）
                    </span>
                  </div>
                  <el-tag v-if="aiSuggestion.degraded" size="small" type="warning" effect="plain">
                    模型不可用，规则估算
                  </el-tag>
                </div>
                <p class="mm-muted small">{{ submission.ai_feedback }}</p>
                <el-table v-if="aiSuggestion.criteria?.length" :data="aiSuggestion.criteria" size="small">
                  <el-table-column prop="name" label="评分要点" min-width="140" />
                  <el-table-column label="建议得分率" width="110">
                    <template #default="{ row }">{{ percent(row.score_ratio, 1) }}</template>
                  </el-table-column>
                  <el-table-column label="是否命中" width="90">
                    <template #default="{ row }">
                      <el-tag size="small" :type="row.met ? 'success' : 'danger'" effect="plain">
                        {{ row.met ? '命中' : '缺失' }}
                      </el-tag>
                    </template>
                  </el-table-column>
                  <el-table-column prop="comment" label="说明" min-width="180" />
                </el-table>
                <div v-if="aiSuggestion.matched_points?.length || aiSuggestion.missing_points?.length" class="point-tags">
                  <el-tag v-for="point in aiSuggestion.matched_points ?? []" :key="`ai-m-${point}`" size="small" type="success" effect="plain">
                    命中：{{ point }}
                  </el-tag>
                  <el-tag v-for="point in aiSuggestion.missing_points ?? []" :key="`ai-x-${point}`" size="small" type="danger" effect="plain">
                    缺失：{{ point }}
                  </el-tag>
                </div>
              </template>
            </el-card>
          </el-col>

          <el-col :xs="24" :lg="10">
            <el-card
              v-if="submission.task.task_type === 'assignment' || submission.task.task_type === 'experiment'"
              shadow="never"
              class="block"
            >
              <template #header>
                <div class="card-head">
                  <span>教师最终成绩确认</span>
                  <el-button v-if="aiSuggestion" text size="small" type="primary" @click="adoptAiSuggestion">
                    填入 AI 建议
                  </el-button>
                </div>
              </template>
              <el-form label-width="100px">
                <el-form-item label="最终得分率">
                  <div class="score-input">
                    <el-input-number v-model="gradeForm.teacher_score_percent" :min="0" :max="100" :step="1" />
                    <span>%</span>
                    <span class="mm-muted">
                      ≈ {{ ((gradeForm.teacher_score_percent / 100) * submission.task.total_points).toFixed(1) }} /
                      {{ submission.task.total_points }} 分
                    </span>
                  </div>
                </el-form-item>
                <el-form-item label="教师反馈">
                  <el-input
                    v-model="gradeForm.teacher_feedback"
                    type="textarea"
                    :rows="4"
                    maxlength="5000"
                    placeholder="针对学生回答的反馈与改进建议"
                  />
                </el-form-item>
              </el-form>

              <template v-if="criteriaScores.length">
                <div class="sub-title">逐评分要点评分</div>
                <div v-for="row in criteriaScores" :key="row.name" class="criteria-row">
                  <div class="criteria-head">
                    <span>{{ row.name }}</span>
                    <el-input-number v-model="row.score_percent" :min="0" :max="100" size="small" style="width: 110px" />
                    <span class="mm-muted">%</span>
                  </div>
                  <el-input v-model="row.comment" size="small" placeholder="要点评价说明（可选）" />
                </div>
              </template>

              <div class="grade-actions">
                <el-button type="primary" :loading="grading" @click="confirmGrade">
                  确认最终成绩
                </el-button>
                <span class="mm-muted small">确认后写入教师成绩并更新学生任务状态</span>
              </div>
            </el-card>

            <el-card v-if="submission.grading_status === 'graded'" shadow="never" class="block current-grade">
              <template #header><span>已确认成绩</span></template>
              <div class="final-score">
                {{ submission.final_score }} <span>/ {{ submission.task.total_points }} 分</span>
              </div>
              <div class="mm-muted small">
                得分率 {{ percent(submission.teacher_score_ratio, 1) }} · 批改人
                {{ submission.graded_by_name || '—' }} · {{ formatDateTime(submission.graded_at) }}
              </div>
              <p v-if="submission.teacher_feedback" class="grade-feedback">{{ submission.teacher_feedback }}</p>
              <el-table v-if="teacherCriteria.length" :data="teacherCriteria" size="small">
                <el-table-column prop="name" label="评分要点" min-width="120" />
                <el-table-column label="得分率" width="90">
                  <template #default="{ row }">{{ percent(row.score_ratio, 1) }}</template>
                </el-table-column>
                <el-table-column prop="comment" label="评价" min-width="140" />
              </el-table>
            </el-card>
          </el-col>
        </el-row>
      </template>
      <el-empty :image-size="48" v-else-if="!loading" description="提交记录不存在或无权查看" />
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
.small {
  font-size: 12px;
}
.meta-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px 16px;
  font-size: 13px;
}
.task-desc {
  margin: 12px 0 0;
  padding: 10px 12px;
  background: var(--mm-surface-subtle);
  border-radius: 8px;
  white-space: pre-wrap;
  font-size: 13px;
}
.sub-title {
  font-weight: 600;
  font-size: 13px;
  margin: 16px 0 8px;
}
.answer-box {
  white-space: pre-wrap;
  background: var(--mm-surface-subtle);
  border: 1px solid var(--mm-border);
  border-radius: 8px;
  padding: 12px;
  font-size: 13.5px;
  line-height: 1.7;
}
.attachments {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.attachment-link {
  display: inline-block;
  border: 1px solid var(--mm-border);
  border-radius: 6px;
  padding: 4px 10px;
  font-size: 12.5px;
  background: var(--mm-surface);
}
.score-line {
  font-size: 13px;
  margin-bottom: 8px;
}
.attempt-row {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  align-items: baseline;
  padding: 8px 0;
  border-bottom: 1px dashed var(--mm-border);
  font-size: 13px;
}
.ai-card {
  border-color: var(--mm-info-border);
}
.ai-score {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}
.ai-score b {
  font-size: 22px;
  margin-right: 4px;
}
.point-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 10px;
}
.score-input {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.criteria-row {
  border: 1px solid var(--mm-border);
  border-radius: 8px;
  padding: 8px 10px;
  margin-bottom: 8px;
}
.criteria-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 6px;
  font-size: 13px;
}
.grade-actions {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  margin-top: 14px;
}
.current-grade {
  border-color: var(--mm-success-border);
  background: var(--mm-success-bg);
}
.final-score {
  font-size: 26px;
  font-weight: 600;
  color: var(--mm-success);
}
.final-score span {
  font-size: 13px;
  color: var(--mm-muted);
  font-weight: 400;
}
.grade-feedback {
  margin: 10px 0;
  font-size: 13px;
  white-space: pre-wrap;
}
@media (max-width: 900px) {
  .meta-grid {
    grid-template-columns: 1fr;
  }
}
</style>
