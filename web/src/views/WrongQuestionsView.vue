<script setup lang="ts">
/**
 * 学生错题本：统计、筛选、错题列表。
 * 自动收录有评分结果且未完整答对的作答；同一学生同一道题只保留一条记录。
 */
import { onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import * as api from '@/api/wrongQuestions'
import { formatDateTime } from '@/utils/format'
import {
  QUESTION_TYPE_LABELS,
  REVIEW_STATUS_LABELS,
  reviewStatusTone,
} from '@/api/wrongQuestions'
import type { WrongQuestionFilters, WrongQuestionItem, WrongQuestionStats } from '@/api/wrongQuestions'
import { percent } from '@/utils/teaching'

const router = useRouter()

const loading = ref(false)
const items = ref<WrongQuestionItem[]>([])
const stats = ref<WrongQuestionStats>({
  total: 0,
  new: 0,
  reviewing: 0,
  mastered: 0,
  knowledge_point_count: 0,
})
const filters = ref<WrongQuestionFilters>({
  courses: [],
  knowledge_points: [],
  question_types: [],
})

const courseUuid = ref('')
const kpId = ref<number | null>(null)
const questionType = ref('')
const reviewStatus = ref('')
const dateRange = ref<[string, string] | null>(null)
const sort = ref('recent')

onMounted(load)

async function load(): Promise<void> {
  loading.value = true
  try {
    const data = await api.listWrongQuestions({
      course_uuid: courseUuid.value || undefined,
      kp_id: kpId.value ?? undefined,
      question_type: questionType.value || undefined,
      review_status: reviewStatus.value || undefined,
      wrong_since: dateRange.value?.[0] || undefined,
      wrong_until: dateRange.value?.[1] || undefined,
      sort: sort.value,
    })
    items.value = data.items
    stats.value = data.stats
    filters.value = data.filters
  } finally {
    loading.value = false
  }
}

function resetFilters(): void {
  courseUuid.value = ''
  kpId.value = null
  questionType.value = ''
  reviewStatus.value = ''
  dateRange.value = null
  sort.value = 'recent'
  void load()
}

function openDetail(row: WrongQuestionItem): void {
  router.push({ name: 'wrong-question-detail', params: { wrongId: row.id } })
}

function statusLabel(status: string): string {
  return REVIEW_STATUS_LABELS[status] ?? status
}

function typeLabel(type: string): string {
  return QUESTION_TYPE_LABELS[type] ?? type
}
</script>

<template>
  <div class="mm-page">
    <div class="mm-page-title">
      <div class="title-row">
        <h2>错题本</h2>
        <span class="mm-muted sub-inline">练习测评中未完整答对的题目会自动归档；连续两次完整答对即标记已掌握</span>
      </div>
    </div>

    <div class="stat-grid">
      <el-card shadow="never" class="stat-card">
        <div class="stat-label">待复习</div>
        <div class="stat-value danger">{{ stats.new }}</div>
      </el-card>
      <el-card shadow="never" class="stat-card">
        <div class="stat-label">复习中</div>
        <div class="stat-value warning">{{ stats.reviewing }}</div>
      </el-card>
      <el-card shadow="never" class="stat-card">
        <div class="stat-label">已掌握</div>
        <div class="stat-value success">{{ stats.mastered }}</div>
      </el-card>
      <el-card shadow="never" class="stat-card">
        <div class="stat-label">涉及知识点</div>
        <div class="stat-value">{{ stats.knowledge_point_count }}</div>
      </el-card>
    </div>

    <el-card shadow="never" class="filter-card">
      <div class="filters">
        <el-select v-model="courseUuid" clearable placeholder="全部课程" style="width: 200px" @change="load">
          <el-option
            v-for="course in filters.courses"
            :key="course.course_uuid"
            :label="course.course_name"
            :value="course.course_uuid"
          />
        </el-select>
        <el-select v-model="kpId" clearable filterable placeholder="全部知识点" style="width: 220px" @change="load">
          <el-option
            v-for="point in filters.knowledge_points"
            :key="point.kp_id"
            :label="`${point.code} ${point.title}`"
            :value="point.kp_id"
          />
        </el-select>
        <el-select v-model="questionType" clearable placeholder="全部题型" style="width: 130px" @change="load">
          <el-option
            v-for="type in filters.question_types"
            :key="type"
            :label="typeLabel(type)"
            :value="type"
          />
        </el-select>
        <el-select v-model="reviewStatus" clearable placeholder="全部状态" style="width: 140px" @change="load">
          <el-option label="待复习" value="new" />
          <el-option label="复习中" value="reviewing" />
          <el-option label="已掌握" value="mastered" />
        </el-select>
        <el-date-picker
          v-model="dateRange"
          type="daterange"
          value-format="YYYY-MM-DD"
          range-separator="至"
          start-placeholder="最近错误开始日期"
          end-placeholder="结束日期"
          style="width: 260px"
          @change="load"
        />
        <el-select v-model="sort" style="width: 140px" @change="load">
          <el-option label="最近错误优先" value="recent" />
          <el-option label="错误次数优先" value="wrong_count" />
          <el-option label="按复习状态" value="status" />
        </el-select>
        <el-button @click="resetFilters">重置筛选</el-button>
      </div>
    </el-card>

    <div v-loading="loading">
      <el-empty
        v-if="!items.length && !loading"
        description="还没有错题记录；完成练习测评后，未完整答对的题目会自动收录"
      />
      <div v-else class="wrong-list">
        <div v-for="row in items" :key="row.id" class="wrong-card">
          <div class="wrong-main">
            <div class="wrong-tags">
              <el-tag size="small" effect="plain">{{ typeLabel(row.question_type) }}</el-tag>
              <el-tag size="small" :type="reviewStatusTone(row.review_status)" effect="plain">
                {{ statusLabel(row.review_status) }}
              </el-tag>
              <span class="mm-muted small">{{ row.course_name }}</span>
              <span v-if="row.kp_title" class="mm-muted small">
                · {{ row.kp_code }} {{ row.kp_title }}
              </span>
            </div>
            <div class="wrong-stem">{{ row.stem }}</div>
            <div v-if="row.options?.length" class="wrong-options">
              <span v-for="(option, index) in row.options" :key="index" class="option-chip">
                {{ String.fromCharCode(65 + index) }}. {{ option }}
              </span>
            </div>
            <div class="wrong-meta">
              <span>最近错误：{{ formatDateTime(row.last_wrong_at) }}</span>
              <span>错误次数：<b>{{ row.wrong_count }}</b></span>
              <span>最近得分：{{ percent(row.latest_score, 0) }}</span>
              <span v-if="row.consecutive_correct_count > 0">
                连续答对：{{ row.consecutive_correct_count }} 次
              </span>
            </div>
            <div v-if="row.latest_missing_points?.length" class="missing-points">
              缺失要点：
              <el-tag
                v-for="point in row.latest_missing_points"
                :key="point"
                size="small"
                type="danger"
                effect="plain"
              >
                {{ point }}
              </el-tag>
            </div>
          </div>
          <div class="wrong-actions">
            <el-button type="primary" plain @click="openDetail(row)">
              {{ row.review_status === 'mastered' ? '查看详情' : '查看并复习' }}
            </el-button>
          </div>
        </div>
      </div>
    </div>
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
.stat-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 16px;
  margin-bottom: 16px;
}
.stat-card {
  border-radius: var(--mm-radius);
}
.stat-label {
  font-size: 13px;
  color: var(--mm-muted);
}
.stat-value {
  font-size: 28px;
  font-weight: 600;
  margin-top: 4px;
}
.stat-value.danger {
  color: #b91c1c;
}
.stat-value.warning {
  color: #b45309;
}
.stat-value.success {
  color: #15803d;
}
.filter-card {
  margin-bottom: 16px;
  border-radius: var(--mm-radius);
}
.filter-card :deep(.el-card__body) {
  padding: 12px 16px;
}
.filters {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  align-items: center;
}
.wrong-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.wrong-card {
  background: #fff;
  border: 1px solid var(--mm-border);
  border-radius: 10px;
  padding: 14px 16px;
  display: flex;
  gap: 16px;
  justify-content: space-between;
  align-items: center;
}
.wrong-main {
  min-width: 0;
  flex: 1;
}
.wrong-tags {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.wrong-stem {
  font-size: 15px;
  font-weight: 600;
  margin: 8px 0 6px;
  line-height: 1.55;
}
.wrong-options {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 6px;
}
.option-chip {
  font-size: 12.5px;
  color: var(--mm-muted);
  background: #f8fafc;
  border: 1px solid var(--mm-border);
  border-radius: 6px;
  padding: 2px 8px;
}
.wrong-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 14px;
  font-size: 12.5px;
  color: var(--mm-muted);
  margin-top: 4px;
}
.wrong-meta b {
  color: #b91c1c;
}
.missing-points {
  margin-top: 8px;
  font-size: 12.5px;
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
}
.wrong-actions {
  flex: 0 0 auto;
}
.small {
  font-size: 12px;
}
@media (max-width: 900px) {
  .stat-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .wrong-card {
    flex-direction: column;
    align-items: flex-start;
  }
}
</style>
