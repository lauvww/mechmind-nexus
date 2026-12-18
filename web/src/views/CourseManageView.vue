<script setup lang="ts">
/**
 * 课程维护（教师/管理员）：从原课程详情页迁移过来的全部维护能力。
 *
 * 学习能力在 `/courses/:courseUuid`（CourseDetailView），维护能力在这里，
 * 两个入口分开：学生只看到学习视图，不会撞见编码、内容条数与删除按钮。
 *
 * 权限：仅课程负责人或管理员（与后端 `ensure_can_edit` 一致，后端仍然逐请求
 * 校验，前端这一层只是提前给出明确提示，不做安全假设）。
 */
import { computed, onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import PageHeader from '@/components/ui/PageHeader.vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import * as api from '@/api/courses'
import * as mech from '@/api/mechmind'
import { useAuthStore } from '@/stores/auth'
import { useCourseStore } from '@/stores/course'
import MarkdownView from '@/components/MarkdownView.vue'
import TeachingResourceManager from '@/components/teaching-resources/TeachingResourceManager.vue'
import type { KnowledgePoint, KnowledgeChunk } from '@/api/types'

const auth = useAuthStore()
const store = useCourseStore()
const route = useRoute()
const router = useRouter()

const courseUuid = computed(() => String(route.params.courseUuid))
const detail = computed(() => store.current)
/** 只有课程负责人（或管理员）能维护；与后端 ensure_can_edit 一致。 */
const canEdit = computed(() => auth.canEditCourse(detail.value?.course ?? null))

const loading = ref(false)
const loadError = ref('')
const courseForm = reactive({ name: '', description: '' })
const savingCourse = ref(false)
const publishing = ref(false)

const pointDialog = ref(false)
const pointForm = reactive({
  id: 0,
  code: '',
  title: '',
  chapter_no: 1,
  sort_order: 10,
  status: 'published' as 'draft' | 'published' | 'archived',
})
const editing = ref(false)
const savingPoint = ref(false)

/** 知识点与辅助资料关联查看：当前选中的知识点及其关联内容。 */
const linkDialog = ref(false)
const linkPoint = ref<KnowledgePoint | null>(null)
const linkChunks = ref<KnowledgeChunk[]>([])
const linkLoading = ref(false)

/** 知识点三维教学资源关联管理 */
const resourceDialog = ref(false)
const resourcePoint = ref<KnowledgePoint | null>(null)

const courseStatusLabel = computed(() => {
  const status = detail.value?.course.status
  if (status === 'published') return '已发布'
  if (status === 'archived') return '已归档'
  return '草稿'
})
const courseStatusTone = computed(() => {
  const status = detail.value?.course.status
  if (status === 'published') return 'success'
  if (status === 'archived') return 'warning'
  return 'info'
})

onMounted(load)

async function load(): Promise<void> {
  loading.value = true
  loadError.value = ''
  try {
    const current = await store.loadCourse(courseUuid.value, true)
    courseForm.name = current.course.name
    courseForm.description = current.course.description ?? ''
    const queryKp = Number(route.query.kp_id)
    if (Number.isFinite(queryKp) && queryKp > 0 && canEdit.value) {
      const matched = (current.knowledge_points ?? []).find((row) => row.id === queryKp)
      if (matched) openTeachingResources(matched)
    }
  } catch (error) {
    loadError.value = error instanceof Error ? error.message : '课程维护内容加载失败'
  } finally {
    loading.value = false
  }
}

async function saveCourse(): Promise<void> {
  if (!courseForm.name.trim()) {
    ElMessage.warning('课程名称不能为空')
    return
  }
  savingCourse.value = true
  try {
    await api.updateCourse(courseUuid.value, {
      name: courseForm.name.trim(),
      description: courseForm.description,
    })
    ElMessage.success('课程信息已更新')
    await load()
  } finally {
    savingCourse.value = false
  }
}

async function togglePublish(): Promise<void> {
  if (!detail.value) return
  const current = detail.value.course.status
  const next = current === 'published' ? 'draft' : 'published'
  if (current === 'archived') {
    try {
      await ElMessageBox.confirm('该课程已归档，重新发布后会再次对学生可见。', '重新发布', {
        type: 'warning',
      })
    } catch {
      return
    }
  }
  publishing.value = true
  try {
    await api.updateCourse(courseUuid.value, { status: next })
    ElMessage.success(next === 'published' ? '已发布' : '已转为草稿')
    await load()
  } finally {
    publishing.value = false
  }
}

function openCreatePoint(): void {
  editing.value = false
  const points = detail.value?.knowledge_points ?? []
  const maxChapter = points.reduce((max, row) => Math.max(max, row.chapter_no), 0)
  const maxSort = points.reduce((max, row) => Math.max(max, row.sort_order), 0)
  Object.assign(pointForm, {
    id: 0,
    code: '',
    title: '',
    chapter_no: maxChapter + 1,
    sort_order: maxSort + 10,
    status: 'published',
  })
  pointDialog.value = true
}

function openEditPoint(point: KnowledgePoint): void {
  editing.value = true
  Object.assign(pointForm, {
    id: point.id,
    code: point.code,
    title: point.title,
    chapter_no: point.chapter_no,
    sort_order: point.sort_order,
    status: point.status,
  })
  pointDialog.value = true
}

async function savePoint(): Promise<void> {
  if (!pointForm.code.trim() || !pointForm.title.trim()) {
    ElMessage.warning('编码与标题必填')
    return
  }
  savingPoint.value = true
  try {
    const payload = {
      code: pointForm.code.trim(),
      title: pointForm.title.trim(),
      chapter_no: pointForm.chapter_no,
      sort_order: pointForm.sort_order,
      status: pointForm.status,
    }
    if (editing.value) {
      await api.updateKnowledgePoint(pointForm.id, payload)
    } else {
      await api.createKnowledgePoint(courseUuid.value, payload)
    }
    ElMessage.success('已保存')
    pointDialog.value = false
    await load()
  } finally {
    savingPoint.value = false
  }
}

async function removePoint(point: KnowledgePoint): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `删除知识点「${point.title}」？关联的知识内容会保留，只是不再属于本章。`,
      '确认删除',
      { type: 'warning' },
    )
  } catch {
    return
  }
  await api.deleteKnowledgePoint(point.id)
  ElMessage.success('已删除')
  await load()
}

/** 维护某知识点关联的三维教学资源（关联表多对多，不改模型）。 */
function openTeachingResources(point: KnowledgePoint): void {
  resourcePoint.value = point
  resourceDialog.value = true
}

/** 查看某知识点关联的核心/辅助资料（只读，不改关联）。 */
async function openLinks(point: KnowledgePoint): Promise<void> {
  linkPoint.value = point
  linkDialog.value = true
  linkLoading.value = true
  linkChunks.value = []
  try {
    linkChunks.value = await mech.listChunks(courseUuid.value, point.id)
  } catch {
    // 拦截器已提示
  } finally {
    linkLoading.value = false
  }
}

const RELATION_LABEL: Record<string, string> = {
  core: '核心',
  supplementary: '辅助',
  reference: '参考',
}

function relationLabels(chunk: KnowledgeChunk): string[] {
  return (chunk.points ?? [])
    .filter((item) => item.kp_id === linkPoint.value?.id)
    .map((item) => RELATION_LABEL[item.relation_type] ?? item.relation_type)
}

const points = computed<KnowledgePoint[]>(() => detail.value?.knowledge_points ?? [])

function pointStatusLabel(status: string): string {
  return status === 'published' ? '已发布' : status === 'archived' ? '已归档' : '草稿'
}

function goLearn(): void {
  router.push({ name: 'learn-course', params: { courseUuid: courseUuid.value } })
}

function goKnowledge(): void {
  router.push({ name: 'teach-course-materials', params: { courseUuid: courseUuid.value } })
}

function goResources(): void {
  router.push({ name: 'learn-resources', params: { courseUuid: courseUuid.value } })
}
</script>

<template>
  <div class="mm-page">
    <PageHeader
      eyebrow="教学管理 · 课程"
      title="课程维护"
      :subtitle="`${detail?.course.name ?? ''} · 课程信息、章级知识点与课程资料`"
    >
      <template #actions>
        <el-button @click="goLearn">返回学习视图</el-button>
        <el-button v-if="canEdit" @click="goKnowledge">课程资料</el-button>
        <el-button v-if="canEdit" @click="goResources">学习资源</el-button>
      </template>
    </PageHeader>

    <el-alert
      v-if="loadError"
      type="error"
      show-icon
      :closable="false"
      title="课程维护内容加载失败"
      :description="loadError"
      class="deny"
    >
      <el-button size="small" @click="load">重试</el-button>
    </el-alert>

    <el-alert
      v-if="!loading && detail && !canEdit"
      type="warning"
      show-icon
      :closable="false"
      title="只有课程负责人或管理员可以维护这门课程"
      description="你正在查看的是只读页面；后端同样会拒绝越权写入。"
      class="deny"
    />

    <el-skeleton v-if="loading && !detail" :rows="6" animated />

    <template v-else-if="detail">
      <!-- 课程基本信息 -->
      <el-card shadow="never" class="block">
        <template #header>
          <div class="card-head">
            <span>课程信息</span>
            <div class="head-actions">
              <el-tag :type="courseStatusTone" effect="plain">{{ courseStatusLabel }}</el-tag>
              <el-button
                v-if="canEdit"
                size="small"
                :disabled="loading || publishing"
                @click="togglePublish"
              >
                {{ detail.course.status === 'published' ? '转为草稿' : detail.course.status === 'archived' ? '重新发布' : '发布课程' }}
              </el-button>
            </div>
          </div>
        </template>

        <el-form label-position="top" :disabled="!canEdit">
          <div class="row2">
            <el-form-item label="课程名称" required>
              <el-input v-model="courseForm.name" maxlength="200" />
            </el-form-item>
            <el-form-item label="专业方向">
              <el-input :model-value="detail.course.category" disabled />
            </el-form-item>
          </div>
          <el-form-item label="课程简介">
            <el-input
              v-model="courseForm.description"
              type="textarea"
              :rows="3"
              maxlength="2000"
            />
          </el-form-item>
          <div class="form-actions">
            <el-button
              type="primary"
              :loading="savingCourse"
              :disabled="!canEdit"
              @click="saveCourse"
            >
              保存课程信息
            </el-button>
          </div>
        </el-form>
      </el-card>

      <!-- 章级知识点 -->
      <el-card shadow="never" class="block">
        <template #header>
          <div class="card-head">
            <span>章级知识点</span>
            <el-button
              v-if="canEdit"
              size="small"
              type="primary"
              @click="openCreatePoint"
            >
              新建知识点
            </el-button>
          </div>
        </template>

        <el-empty :image-size="48"
          v-if="!points.length"
          description="还没有知识点，先新建章级知识点再导入知识内容"
        />

        <el-table v-else :data="points" size="small">
          <el-table-column prop="code" label="编码" width="110" />
          <el-table-column prop="chapter_no" label="章号" width="70" />
          <el-table-column prop="title" label="标题" min-width="200" show-overflow-tooltip />
          <el-table-column label="状态" width="90">
            <template #default="{ row }">
              <el-tag
                size="small"
                :type="row.status === 'published' ? 'success' : row.status === 'archived' ? 'warning' : 'info'"
                effect="plain"
              >
                {{ pointStatusLabel(row.status) }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="知识内容" width="100">
            <template #default="{ row }">{{ row.chunk_count ?? 0 }} 条</template>
          </el-table-column>
          <el-table-column label="操作" width="280">
            <template #default="{ row }">
              <el-button text size="small" @click="openLinks(row)">关联资料</el-button>
              <el-button text size="small" type="primary" @click="openTeachingResources(row)">三维资源</el-button>
              <template v-if="canEdit">
                <el-button text size="small" @click="openEditPoint(row)">编辑</el-button>
                <el-button text size="small" type="danger" @click="removePoint(row)">删除</el-button>
              </template>
            </template>
          </el-table-column>
        </el-table>
      </el-card>
    </template>

    <!-- 知识点编辑 -->
    <el-dialog v-model="pointDialog" :title="editing ? '编辑知识点' : '新建知识点'" width="560px">
      <el-form label-position="top">
        <div class="row2">
          <el-form-item label="编码" required>
            <el-input v-model="pointForm.code" placeholder="td01" maxlength="64" />
          </el-form-item>
          <el-form-item label="章号" required>
            <el-input-number v-model="pointForm.chapter_no" :min="1" :max="200" style="width: 100%" />
          </el-form-item>
        </div>
        <el-form-item label="标题" required>
          <el-input v-model="pointForm.title" maxlength="200" placeholder="第1章 绪论" />
        </el-form-item>
        <div class="row2">
          <el-form-item label="状态">
            <el-select v-model="pointForm.status" style="width: 100%">
              <el-option label="已发布" value="published" />
              <el-option label="草稿" value="draft" />
              <el-option label="已归档" value="archived" />
            </el-select>
          </el-form-item>
          <el-form-item label="排序（越小越靠前）">
            <el-input-number v-model="pointForm.sort_order" :min="0" :max="9999" style="width: 100%" />
          </el-form-item>
        </div>
      </el-form>
      <template #footer>
        <el-button @click="pointDialog = false">取消</el-button>
        <el-button type="primary" :loading="savingPoint" @click="savePoint">保存</el-button>
      </template>
    </el-dialog>

    <!-- 知识点与辅助资料关联 -->
    <el-dialog
      v-model="linkDialog"
      :title="`关联资料 · ${linkPoint?.title ?? ''}`"
      width="760px"
    >
      <div class="link-head">
        <el-tag size="small" effect="plain">{{ linkPoint?.code }}</el-tag>
        <span class="mm-muted">同一段知识内容可以服务多个知识点；这里的关联是只读视图</span>
      </div>
      <el-skeleton v-if="linkLoading" :rows="3" animated />
      <el-empty :image-size="48" v-else-if="!linkChunks.length" description="这个知识点还没有关联知识内容" />
      <div v-else class="link-list">
        <div v-for="chunk in linkChunks" :key="chunk.id" class="link-item">
          <div class="link-item-head">
            <span class="link-title">{{ chunk.title || '未命名内容' }}</span>
            <el-tag
              v-for="label in relationLabels(chunk)"
              :key="label"
              size="small"
              effect="plain"
            >
              {{ label }}
            </el-tag>
            <span class="mm-muted">{{ chunk.char_count }} 字</span>
          </div>
          <MarkdownView :content="chunk.content" compact />
        </div>
      </div>
    </el-dialog>

    <TeachingResourceManager
      v-model="resourceDialog"
      :kp-id="resourcePoint?.id ?? 0"
      :kp-title="resourcePoint?.title"
    />
  </div>
</template>

<style scoped>
.sub {
  font-size: 13px;
  margin-top: 4px;
}

.actions {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

.block {
  margin-bottom: 16px;
  border-radius: var(--mm-radius);
}

.deny {
  margin-bottom: 16px;
}

.card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.head-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.row2 {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
}

.form-actions {
  display: flex;
  justify-content: flex-end;
}

.link-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 12px;
  font-size: 12px;
}

.link-list {
  max-height: 60vh;
  overflow-y: auto;
  padding-right: 4px;
}

.link-item {
  border: 1px solid var(--mm-border);
  border-radius: 8px;
  padding: 10px 12px;
  margin-bottom: 10px;
}

.link-item-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 6px;
  font-size: 13px;
}

.link-title {
  font-weight: 600;
}
</style>
