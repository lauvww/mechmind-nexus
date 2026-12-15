<script setup lang="ts">
/**
 * 教学任务创建 / 编辑 / 发布管理。
 * - 章节学习：选择本课程知识点；
 * - 练习测评：从现有题库测验资源勾选题目并设置分值与顺序（不复制题干）；
 * - 工程作业：评分要点（名称/分值/说明/关键正确条件），满分可自动按要点合计。
 */
import { computed, onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import * as api from '@/api/teaching'
import * as coursesApi from '@/api/courses'
import * as experimentApi from '@/api/experiments'
import * as mech from '@/api/mechmind'
import { formatDateTime } from '@/utils/format'
import {
  QUESTION_TYPE_LABELS,
  TASK_STATUS_LABELS,
  fromLocalInput,
  statusTagType,
  taskStatusLabel,
  taskTypeLabel,
  toLocalInput,
} from '@/utils/teaching'
import type { RubricItem, TaskQuestion } from '@/api/teaching'
import type { KnowledgePoint, QuizItemView, Resource } from '@/api/types'

const route = useRoute()
const router = useRouter()
const offeringId = computed(() => Number(route.params.offeringId))
const taskId = computed(() => (route.params.taskId ? Number(route.params.taskId) : null))
const isEdit = computed(() => taskId.value !== null)

const offering = ref<api.Offering | null>(null)
const task = ref<api.TeachingTask | null>(null)
const knowledgePoints = ref<KnowledgePoint[]>([])
const loading = ref(false)
const saving = ref(false)
const publishing = ref(false)

const form = reactive({
  task_type: 'chapter' as 'chapter' | 'quiz' | 'assignment' | 'experiment',
  title: '',
  description: '',
  knowledge_point_id: null as number | null,
  experiment_id: null as number | null,
  start_at: '',
  due_at: '',
  max_attempts: 1,
  total_points: '' as string,
  allow_resubmission: false,
})
const rubric = ref<RubricItem[]>([])
const experiments = ref<experimentApi.ExperimentPayload[]>([])
const selectedQuestions = ref<TaskQuestion[]>([])

// 题库选择（测验任务）
const quizResources = ref<Resource[]>([])
const selectedResourceId = ref<number | null>(null)
const resourceItems = ref<QuizItemView[]>([])
const loadingItems = ref(false)

const pageTitle = computed(() => (isEdit.value ? '编辑教学任务' : '新建教学任务'))
const isLocked = computed(() => task.value?.status === 'archived')

onMounted(async () => {
  loading.value = true
  try {
    offering.value = await api.getOffering(offeringId.value)
    if (offering.value?.course_uuid) {
      const detail = await coursesApi.getCourse(offering.value.course_uuid)
      knowledgePoints.value = detail.knowledge_points ?? []
    }
    if (taskId.value) {
      const loaded = await api.getTask(taskId.value)
      task.value = loaded
      form.task_type = loaded.task_type
      form.title = loaded.title
      form.description = loaded.description ?? ''
      form.knowledge_point_id = loaded.knowledge_point_id
      form.experiment_id = loaded.experiment_id ?? null
      form.start_at = toLocalInput(loaded.start_at)
      form.due_at = toLocalInput(loaded.due_at)
      form.max_attempts = loaded.max_attempts ?? 1
      form.total_points = loaded.total_points ? String(loaded.total_points) : ''
      form.allow_resubmission = loaded.allow_resubmission
      rubric.value = (loaded.rubric_json ?? []).map((item) => ({ ...item }))
      selectedQuestions.value = (loaded.questions ?? []).map((item) => ({ ...item }))
    } else {
      // 默认选中第一个知识点
      form.knowledge_point_id = knowledgePoints.value[0]?.id ?? null
    }
    if (form.task_type === 'quiz') await loadQuizResources()
    await loadExperiments(offering.value?.course_uuid)
    if (taskId.value) form.experiment_id = task.value?.experiment_id ?? null
  } finally {
    loading.value = false
  }
})

async function loadQuizResources(): Promise<void> {
  if (!offering.value?.course_uuid) return
  try {
    quizResources.value = await mech.listResources({
      course_uuid: offering.value.course_uuid,
      resource_type: 'quiz',
    })
  } catch {
    quizResources.value = []
  }
}

async function loadExperiments(courseUuid?: string): Promise<void> {
  if (!courseUuid) {
    experiments.value = []
    return
  }
  try {
    const result = await experimentApi.listCatalog({ course_uuid: courseUuid })
    experiments.value = result.experiments
  } catch {
    experiments.value = []
  }
}

async function onExperimentChange(id: number | null): Promise<void> {
  if (!id) return
  try {
    const detail = await experimentApi.getExperiment(id)
    const criteria = detail.config?.evaluation?.criteria ?? []
    if (!rubric.value.length && criteria.length) {
      const total = criteria.reduce((sum, item) => sum + Number(item.weight || 0), 0) || 1
      rubric.value = criteria.map((item) => ({
        name: item.label,
        points: Math.round((100 * Number(item.weight || 0)) / total * 100) / 100,
        description: item.description ?? '',
        key_condition: '',
      }))
    }
    if (!form.knowledge_point_id && detail.knowledge_points.length) {
      const local = detail.knowledge_points.find((kp) => knowledgePoints.value.some((p) => p.id === kp.id))
      if (local) form.knowledge_point_id = local.id
    }
  } catch {
    // 忽略
  }
}

async function loadResourceItems(): Promise<void> {
  if (!selectedResourceId.value) return
  loadingItems.value = true
  try {
    resourceItems.value = await mech.quizItems(selectedResourceId.value)
  } catch {
    resourceItems.value = []
  } finally {
    loadingItems.value = false
  }
}

function questionSelected(quizItemId: number): boolean {
  return selectedQuestions.value.some((row) => row.quiz_item_id === quizItemId)
}

function toggleQuestion(item: QuizItemView): void {
  if (isLocked.value) return
  const index = selectedQuestions.value.findIndex((row) => row.quiz_item_id === item.id)
  if (index >= 0) {
    selectedQuestions.value.splice(index, 1)
    selectedQuestions.value.forEach((row, idx) => {
      row.order_index = idx + 1
    })
    return
  }
  selectedQuestions.value.push({
    quiz_item_id: item.id,
    points: 1,
    order_index: selectedQuestions.value.length + 1,
    stem: item.stem,
    question_type: item.question_type,
    options: item.options,
    difficulty: item.difficulty,
  })
}

function removeSelectedQuestion(index: number): void {
  selectedQuestions.value.splice(index, 1)
  selectedQuestions.value.forEach((row, idx) => {
    row.order_index = idx + 1
  })
}

function addRubricItem(): void {
  rubric.value.push({ name: '', points: 10, description: '', key_condition: '' })
}

function removeRubricItem(index: number): void {
  rubric.value.splice(index, 1)
}

function rubricTotal(): number {
  return rubric.value.reduce((sum, item) => sum + (Number(item.points) || 0), 0)
}

function onTypeChange(): void {
  if (form.task_type === 'quiz' && !quizResources.value.length) {
    void loadQuizResources()
  }
}

function buildPayload(): api.TaskCreatePayload | null {
  if (!form.title.trim()) {
    ElMessage.warning('请填写任务标题')
    return null
  }
  if (form.task_type === 'chapter' && !form.knowledge_point_id) {
    ElMessage.warning('请选择章节知识点')
    return null
  }
  if (form.task_type === 'quiz' && !selectedQuestions.value.length) {
    ElMessage.warning('请至少选择一道题目')
    return null
  }
  if (form.task_type === 'experiment' && !form.experiment_id) {
    ElMessage.warning('请选择已发布的虚拟实验')
    return null
  }
  if (form.task_type === 'assignment' || (form.task_type === 'experiment' && rubric.value.length)) {
    if (form.task_type === 'assignment' && !rubric.value.length) {
      ElMessage.warning('请至少添加一个评分要点')
      return null
    }
    if (rubric.value.some((item) => !item.name.trim() || !(Number(item.points) > 0))) {
      ElMessage.warning('评分要点的名称和分值必须填写完整')
      return null
    }
  }
  if (form.start_at && form.due_at && new Date(form.start_at) > new Date(form.due_at)) {
    ElMessage.warning('截止时间不能早于开始时间')
    return null
  }
  const payload: api.TaskCreatePayload = {
    task_type: form.task_type,
    title: form.title.trim(),
    description: form.description,
    start_at: fromLocalInput(form.start_at),
    due_at: fromLocalInput(form.due_at),
    max_attempts: Number(form.max_attempts) || 1,
    allow_resubmission: form.task_type === 'assignment' ? form.allow_resubmission : false,
  }
  if (form.task_type === 'chapter') {
    payload.knowledge_point_id = form.knowledge_point_id
  } else if (form.task_type === 'assignment' || form.task_type === 'experiment') {
    payload.knowledge_point_id = form.knowledge_point_id
    if (form.task_type === 'experiment') payload.experiment_id = form.experiment_id
    if (form.task_type === 'assignment' || rubric.value.length) {
      payload.rubric_json = rubric.value.map((item, index) => ({
        name: item.name.trim(),
        points: Number(item.points),
        description: item.description ?? '',
        key_condition: item.key_condition ?? '',
        order_index: index + 1,
      }))
    }
  } else {
    payload.questions = [...selectedQuestions.value]
      .sort((a, b) => (a.order_index ?? 0) - (b.order_index ?? 0))
      .map((row, index) => ({
        quiz_item_id: row.quiz_item_id,
        points: Number(row.points) || 1,
        order_index: index + 1,
      }))
  }
  if (form.total_points.trim()) {
    const value = Number(form.total_points)
    if (!(value > 0)) {
      ElMessage.warning('任务满分必须大于 0')
      return null
    }
    payload.total_points = value
  }
  return payload
}

async function saveDraft(): Promise<void> {
  const payload = buildPayload()
  if (!payload) return
  saving.value = true
  try {
    let saved: api.TeachingTask
    if (taskId.value) {
      const updatePayload: Record<string, any> = { ...payload }
      delete updatePayload.task_type
      saved = await api.updateTask(taskId.value, updatePayload)
    } else {
      saved = await api.createTask(offeringId.value, payload)
    }
    task.value = saved
    ElMessage.success('任务已保存为草稿')
    router.push({ name: 'teaching-task-edit', params: { offeringId: offeringId.value, taskId: saved.id } })
    if (!taskId.value) return
    await reloadTask()
  } finally {
    saving.value = false
  }
}

async function reloadTask(): Promise<void> {
  if (!taskId.value) return
  const loaded = await api.getTask(taskId.value)
  task.value = loaded
  form.title = loaded.title
  form.description = loaded.description ?? ''
  form.knowledge_point_id = loaded.knowledge_point_id
  form.experiment_id = loaded.experiment_id ?? null
  form.start_at = toLocalInput(loaded.start_at)
  form.due_at = toLocalInput(loaded.due_at)
  form.max_attempts = loaded.max_attempts
  form.total_points = loaded.total_points ? String(loaded.total_points) : ''
  form.allow_resubmission = loaded.allow_resubmission
  rubric.value = (loaded.rubric_json ?? []).map((item) => ({ ...item }))
  selectedQuestions.value = (loaded.questions ?? []).map((item) => ({ ...item }))
}

async function saveAndPublish(): Promise<void> {
  let current = task.value
  if (!current || current.status === 'draft') {
    const payload = buildPayload()
    if (!payload) return
    publishing.value = true
    try {
      if (current && taskId.value) {
        const updatePayload: Record<string, any> = { ...payload }
        delete updatePayload.task_type
        current = await api.updateTask(taskId.value, updatePayload)
      } else {
        current = await api.createTask(offeringId.value, payload)
      }
      current = await api.publishTask(current.id)
      task.value = current
      ElMessage.success('任务已发布')
      router.push({ name: 'teaching-class', params: { offeringId: offeringId.value }, query: { tab: 'tasks' } })
    } finally {
      publishing.value = false
    }
    return
  }
  if (current.status === 'published') {
    ElMessage.info('任务已经是发布状态')
  }
}

async function publishCurrent(): Promise<void> {
  if (!task.value) return
  try {
    task.value = await api.publishTask(task.value.id)
    ElMessage.success('任务已发布')
    router.push({ name: 'teaching-class', params: { offeringId: offeringId.value }, query: { tab: 'tasks' } })
  } catch {
    // 已提示
  }
}

async function closeCurrent(): Promise<void> {
  if (!task.value) return
  task.value = await api.closeTask(task.value.id)
  ElMessage.success('任务已关闭')
}

async function archiveCurrent(): Promise<void> {
  if (!task.value) return
  await ElMessageBox.confirm('归档后任务不再接收提交，历史数据保留。', '归档任务', { type: 'warning' })
  task.value = await api.archiveTask(task.value.id)
  ElMessage.success('任务已归档')
}

function back(): void {
  router.push({ name: 'teaching-class', params: { offeringId: offeringId.value }, query: { tab: 'tasks' } })
}
</script>

<template>
  <div class="mm-page">
    <div class="mm-page-title">
      <div class="title-row">
        <el-button text size="small" @click="back">← 返回教学班</el-button>
        <h2>{{ pageTitle }}</h2>
        <el-tag v-if="task" size="small" :type="statusTagType(task.status)" effect="plain">
          {{ taskStatusLabel(task.status) }}
        </el-tag>
        <span v-if="offering" class="mm-muted sub-inline">
          {{ offering.course_name }} · {{ offering.name }}
        </span>
      </div>
      <div v-if="task" class="header-actions">
        <el-button v-if="task.status === 'draft'" type="success" plain size="small" @click="publishCurrent">
          发布任务
        </el-button>
        <el-button v-if="task.status === 'published'" type="warning" plain size="small" @click="closeCurrent">
          关闭任务
        </el-button>
        <el-button v-if="task.status !== 'archived'" type="danger" plain size="small" @click="archiveCurrent">
          归档任务
        </el-button>
      </div>
    </div>

    <div v-loading="loading">
      <el-card shadow="never" class="block">
        <el-form label-width="110px">
          <el-form-item label="任务类型">
            <el-radio-group v-model="form.task_type" :disabled="isEdit || isLocked" @change="onTypeChange">
              <el-radio-button value="chapter">章节学习</el-radio-button>
              <el-radio-button value="quiz">练习测评</el-radio-button>
              <el-radio-button value="assignment">工程作业</el-radio-button>
              <el-radio-button value="experiment">虚拟实验</el-radio-button>
            </el-radio-group>
            <span class="mm-muted form-hint">归属当前学期教学班，不直接归课程或行政班</span>
          </el-form-item>
          <el-form-item label="任务标题" required>
            <el-input v-model="form.title" maxlength="300" placeholder="例如：第2章 机械臂结构学习" />
          </el-form-item>
          <el-form-item label="任务说明">
            <el-input
              v-model="form.description"
              type="textarea"
              :rows="3"
              maxlength="20000"
              placeholder="学习要求 / 作业说明 / 提交要求"
            />
          </el-form-item>
          <el-form-item v-if="form.task_type === 'chapter'" label="目标知识点" required>
            <el-select v-model="form.knowledge_point_id" filterable placeholder="选择本课程章节知识点" style="width: 100%">
              <el-option
                v-for="point in knowledgePoints"
                :key="point.id"
                :label="`第${point.chapter_no}章 ${point.code} ${point.title}`"
                :value="point.id"
              />
            </el-select>
          </el-form-item>
          <el-form-item v-if="form.task_type === 'experiment'" label="关联虚拟实验" required>
            <el-select
              v-model="form.experiment_id"
              filterable
              placeholder="选择已发布且属于本课程的虚拟实验"
              style="width: 100%"
              @change="onExperimentChange"
            >
              <el-option
                v-for="item in experiments"
                :key="item.id"
                :label="`${item.title}（配置 v${item.config_version} · ${item.parameter_count} 个可调参数）`"
                :value="item.id"
              />
            </el-select>
            <div v-if="!experiments.length" class="mm-muted" style="font-size: 12px; margin-top: 4px">
              当前课程暂无已发布虚拟实验，请先到「虚拟实验中心 → 教师实验管理」创建并发布实验。
            </div>
          </el-form-item>
          <el-form-item v-if="form.task_type === 'assignment' || form.task_type === 'experiment'" label="关联知识点">
            <el-select v-model="form.knowledge_point_id" clearable filterable placeholder="可选：关联一个课程知识点" style="width: 100%">
              <el-option
                v-for="point in knowledgePoints"
                :key="point.id"
                :label="`第${point.chapter_no}章 ${point.code} ${point.title}`"
                :value="point.id"
              />
            </el-select>
          </el-form-item>
          <el-form-item label="开始时间">
            <el-date-picker
              v-model="form.start_at"
              type="datetime"
              value-format="YYYY-MM-DDTHH:mm:ss"
              placeholder="可选：任务开始时间"
              style="width: 240px"
            />
          </el-form-item>
          <el-form-item label="截止时间">
            <el-date-picker
              v-model="form.due_at"
              type="datetime"
              value-format="YYYY-MM-DDTHH:mm:ss"
              placeholder="可选：截止时间"
              style="width: 240px"
            />
          </el-form-item>
          <template v-if="form.task_type !== 'chapter'">
            <el-form-item label="满分">
              <el-input
                v-model="form.total_points"
                placeholder="留空则按题目/评分要点分值自动合计"
                style="width: 280px"
              />
            </el-form-item>
            <el-form-item label="允许次数">
              <el-input-number v-model="form.max_attempts" :min="1" :max="1000" />
              <span class="mm-muted form-hint">允许提交的次数上限（1~1000）</span>
            </el-form-item>
          </template>
          <el-form-item v-if="form.task_type === 'assignment'" label="重复提交">
            <el-switch v-model="form.allow_resubmission" active-text="允许重新提交并保留历史" />
          </el-form-item>
        </el-form>
      </el-card>

      <!-- 测验题目选择 -->
      <el-card v-if="form.task_type === 'quiz'" shadow="never" class="block">
        <template #header><span>题库选题（复用现有题库，不复制题干）</span></template>
        <div class="toolbar">
          <el-select
            v-model="selectedResourceId"
            filterable
            placeholder="选择本课程测验资源"
            style="width: 320px"
            @change="loadResourceItems"
          >
            <el-option
              v-for="resource in quizResources"
              :key="resource.id"
              :label="`${resource.title}（${(resource.content?.questions ?? []).length} 题）`"
              :value="resource.id"
            />
          </el-select>
          <span class="mm-muted">可切换多个测验资源继续勾选题目</span>
        </div>
        <el-table v-loading="loadingItems" :data="resourceItems" size="small" empty-text="请选择测验资源加载题目">
          <el-table-column label="选择" width="64">
            <template #default="{ row }">
              <el-checkbox
                :model-value="questionSelected(row.id)"
                :disabled="isLocked"
                @change="toggleQuestion(row)"
              />
            </template>
          </el-table-column>
          <el-table-column prop="stem" label="题干" min-width="280" />
          <el-table-column label="题型" width="80">
            <template #default="{ row }">
              {{ QUESTION_TYPE_LABELS[row.question_type] ?? row.question_type }}
            </template>
          </el-table-column>
        </el-table>

        <div class="sub-title">已选题目（{{ selectedQuestions.length }}）</div>
        <el-empty v-if="!selectedQuestions.length" description="还没有选择题目" :image-size="50" />
        <el-table v-else :data="selectedQuestions" size="small">
          <el-table-column label="顺序" width="100">
            <template #default="{ row }">
              <el-input-number v-model="row.order_index" :min="1" size="small" controls-position="right" style="width: 78px" :disabled="isLocked" />
            </template>
          </el-table-column>
          <el-table-column label="题目" min-width="280">
            <template #default="{ row }">{{ row.stem || `题目 #${row.quiz_item_id}` }}</template>
          </el-table-column>
          <el-table-column label="分值" width="130">
            <template #default="{ row }">
              <el-input-number v-model="row.points" :min="0.5" :step="1" size="small" controls-position="right" style="width: 100px" :disabled="isLocked" />
            </template>
          </el-table-column>
          <el-table-column label="操作" width="80">
            <template #default="{ $index }">
              <el-button text size="small" type="danger" :disabled="isLocked" @click="removeSelectedQuestion($index)">
                移除
              </el-button>
            </template>
          </el-table-column>
        </el-table>
      </el-card>

      <!-- 工程作业评分标准 -->
      <el-card v-if="form.task_type === 'assignment' || form.task_type === 'experiment'" shadow="never" class="block">
        <template #header>
          <div class="card-head">
            <span>{{ form.task_type === 'experiment' ? '评分标准（默认取实验评价标准，可调整；提交后逐项批改）' : '评分标准（逐评分要点批改，AI 建议与教师最终成绩分开保存）' }}</span>
            <el-button size="small" type="primary" plain :disabled="isLocked" @click="addRubricItem">
              添加评分要点
            </el-button>
          </div>
        </template>
        <el-empty v-if="!rubric.length" description="请添加评分要点" :image-size="50" />
        <div v-for="(item, index) in rubric" :key="index" class="rubric-row">
          <div class="rubric-fields">
            <el-input v-model="item.name" placeholder="评分项目名称（如：模数选择）" :disabled="isLocked" style="width: 220px" />
            <el-input-number v-model="item.points" :min="0.5" :step="1" :disabled="isLocked" style="width: 120px" />
            <el-input v-model="item.description" placeholder="评价说明" :disabled="isLocked" />
            <el-button text type="danger" :disabled="isLocked" @click="removeRubricItem(index)">删除</el-button>
          </div>
          <el-input
            v-model="item.key_condition"
            placeholder="关键正确条件（用于 AI 建议与批改参考）"
            :disabled="isLocked"
            class="rubric-condition"
          />
        </div>
        <div class="rubric-sum">评分要点合计：{{ rubricTotal() }} 分</div>
      </el-card>

      <div class="submit-bar">
        <el-button @click="back">取消</el-button>
        <el-button type="primary" plain :loading="saving" :disabled="isLocked" @click="saveDraft">
          保存草稿
        </el-button>
        <el-button
          v-if="!task || task.status === 'draft'"
          type="primary"
          :loading="publishing"
          :disabled="isLocked"
          @click="saveAndPublish"
        >
          保存并发布
        </el-button>
      </div>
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
.sub-inline {
  font-size: 12.5px;
}
.header-actions {
  display: flex;
  gap: 8px;
}
.block {
  margin-bottom: 16px;
  border-radius: var(--mm-radius);
}
.form-hint {
  margin-left: 10px;
  font-size: 12px;
}
.toolbar {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 12px;
}
.sub-title {
  font-weight: 600;
  font-size: 13px;
  margin: 16px 0 8px;
}
.card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}
.rubric-row {
  border: 1px solid var(--mm-border);
  border-radius: 8px;
  padding: 10px 12px;
  margin-bottom: 10px;
}
.rubric-fields {
  display: flex;
  gap: 8px;
  align-items: center;
  flex-wrap: wrap;
}
.rubric-fields .el-input {
  flex: 1 1 180px;
}
.rubric-condition {
  margin-top: 8px;
}
.rubric-sum {
  text-align: right;
  font-size: 13px;
  color: var(--mm-muted);
}
.submit-bar {
  display: flex;
  justify-content: flex-end;
  gap: 10px;
  padding: 8px 0 30px;
}
</style>
