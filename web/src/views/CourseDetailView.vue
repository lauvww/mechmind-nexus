<script setup lang="ts">
/**
 * 课程详情：课程信息 + 章级知识点编辑（教师）+ 各功能入口。
 * 学生看到的是只读的知识点列表和功能入口卡片。
 * 结构上没有独立章节层：课程直接包含章级知识点。
 */
import { computed, onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import * as api from '@/api/courses'
import { useAuthStore } from '@/stores/auth'
import { useCourseStore } from '@/stores/course'
import MarkdownView from '@/components/MarkdownView.vue'
import type { ContentBlock, KnowledgePoint } from '@/api/types'

const auth = useAuthStore()

/** 课程状态：archived 是独立状态，不能并入"草稿" */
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
const store = useCourseStore()
const route = useRoute()
const router = useRouter()

const courseUuid = computed(() => String(route.params.courseUuid))
const detail = computed(() => store.current)
const loading = ref(false)
/** 只有课程负责人（或管理员）能编辑；与后端 ensure_can_edit 一致。 */
const canEdit = computed(() => auth.canEditCourse(detail.value?.course ?? null))

const pointDialog = ref(false)
const pointForm = reactive({
  id: 0,
  code: '',
  title: '',
  description: '',
  chapter_no: 1,
  sort_order: 10,
})
const editing = ref(false)

onMounted(load)

async function load(): Promise<void> {
  loading.value = true
  try {
    await store.loadCourse(courseUuid.value, true)
  } finally {
    loading.value = false
  }
}

const entries = computed(() => [
  { title: '课程资料', desc: '上传与管理课程讲义、资料', path: 'knowledge', icon: 'Files', teacherOnly: true },
  { title: '学习资源', desc: '讲义、导图、测验等学习材料', path: 'resources', icon: 'Reading', teacherOnly: false },
  { title: '学习路径', desc: '按学习情况安排学习顺序', path: 'paths', icon: 'Guide', teacherOnly: false },
  { title: '练习测评', desc: '随堂练习、批改与薄弱点分析', path: 'assess', icon: 'EditPen', teacherOnly: false },
])

const visibleEntries = computed(() =>
  entries.value.filter((item) => !item.teacherOnly || canEdit.value),
)

function openCreatePoint(): void {
  editing.value = false
  const last = detail.value?.knowledge_points.at(-1)
  Object.assign(pointForm, {
    id: 0,
    code: '',
    title: '',
    description: '',
    chapter_no: last ? last.chapter_no + 1 : 1,
    sort_order: last ? last.sort_order + 10 : 10,
  })
  pointDialog.value = true
}

function openEditPoint(point: KnowledgePoint): void {
  editing.value = true
  Object.assign(pointForm, {
    id: point.id,
    code: point.code,
    title: point.title,
    description: point.description ?? '',
    chapter_no: point.chapter_no,
    sort_order: point.sort_order,
  })
  pointDialog.value = true
}

async function savePoint(): Promise<void> {
  if (!pointForm.code.trim() || !pointForm.title.trim()) {
    ElMessage.warning('编码与标题必填')
    return
  }
  const payload = {
    code: pointForm.code.trim(),
    title: pointForm.title.trim(),
    description: pointForm.description,
    chapter_no: pointForm.chapter_no,
    sort_order: pointForm.sort_order,
  }
  if (editing.value) {
    await api.updateKnowledgePoint(pointForm.id, payload)
  } else {
    await api.createKnowledgePoint(courseUuid.value, payload)
  }
  ElMessage.success('已保存')
  pointDialog.value = false
  await load()
}

async function removePoint(point: KnowledgePoint): Promise<void> {
  try {
    await ElMessageBox.confirm(`删除知识点「${point.title}」？`, '确认删除', { type: 'warning' })
  } catch {
    return
  }
  await api.deleteKnowledgePoint(point.id)
  ElMessage.success('已删除')
  await load()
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
  await api.updateCourse(courseUuid.value, { status: next })
  ElMessage.success(next === 'published' ? '已发布' : '已转为草稿')
  await load()
}

function go(path: string): void {
  router.push({ name: path, params: { courseUuid: courseUuid.value } })
}

/** 知识点标题里如果已经带「第 N 章」，显示时去掉，避免和章号重复。 */
function chapterLabel(point: { chapter_no: number; title: string }): string {
  const title = point.title.replace(/^第\s*\d+\s*章[\s·、:：-]*/, '').trim()
  return `第 ${point.chapter_no} 章 · ${title || point.title}`
}

/** 内容块：只展示 visible 的；markdown 走 MarkdownView，其他类型给明确占位。 */
const visibleBlocks = computed<ContentBlock[]>(() =>
  (detail.value?.content_blocks ?? []).filter((block) => block.visible),
)

const pointName = computed(() => {
  const map = new Map<number, string>()
  for (const point of detail.value?.knowledge_points ?? []) {
    map.set(point.id, point.title)
  }
  return (kpId: number | null): string =>
    kpId === null ? '课程公共内容' : (map.get(kpId) ?? '其他内容')
})

function blockText(block: ContentBlock): string {
  return typeof block.payload?.text === 'string' ? block.payload.text : ''
}
</script>

<template>
  <div class="mm-page">
    <el-skeleton v-if="loading && !detail" :rows="5" animated />

    <template v-else-if="detail">
      <div class="mm-page-title">
        <div>
          <h2>{{ detail.course.name }}</h2>
          <div class="mm-muted sub">{{ detail.course.description || '暂无简介' }}</div>
        </div>
        <div class="actions">
          <el-tag :type="courseStatusTone" effect="plain">{{ courseStatusLabel }}</el-tag>
          <el-button v-if="canEdit" size="small" :disabled="loading" @click="togglePublish">
            {{ detail.course.status === 'published' ? '转为草稿' : detail.course.status === 'archived' ? '重新发布' : '发布课程' }}
          </el-button>
        </div>
      </div>

      <div class="entry-grid">
        <div v-for="entry in visibleEntries" :key="entry.path" class="entry" @click="go(entry.path)">
          <el-icon class="entry-icon"><component :is="entry.icon" /></el-icon>
          <div>
            <div class="entry-title">{{ entry.title }}</div>
            <div class="mm-muted entry-desc">{{ entry.desc }}</div>
          </div>
        </div>
      </div>

      <div v-if="visibleBlocks.length" class="section-head">
        <h3>课程内容</h3>
        <span class="mm-muted">{{ visibleBlocks.length }} 篇内容</span>
      </div>

      <div v-if="visibleBlocks.length" class="blocks">
        <div v-for="block in visibleBlocks" :key="block.id" class="content-block">
          <div class="block-head">
            <span class="block-title">{{ block.title || '未命名内容' }}</span>
            <span class="mm-muted block-chapter">{{ pointName(block.kp_id) }}</span>
          </div>
          <MarkdownView v-if="block.block_type === 'markdown'" :content="blockText(block)" />
          <el-alert
            v-else
            type="info"
            :closable="false"
            show-icon
            title="暂不支持的内容类型"
          />
        </div>
      </div>

      <div class="section-head">
        <h3>知识点</h3>
        <div v-if="canEdit" class="actions">
          <el-button size="small" type="primary" @click="openCreatePoint">新建知识点</el-button>
        </div>
      </div>

      <el-empty
        v-if="!detail.knowledge_points.length"
        description="还没有知识点，先新建章级知识点再导入知识内容"
      />

      <div v-else class="chapter">
        <div
          v-for="point in detail.knowledge_points"
          :key="point.id"
          class="point"
        >
          <div class="point-main">
            <el-tag size="small" effect="plain" class="code">{{ point.code }}</el-tag>
            <span class="point-title">{{ chapterLabel(point) }}</span>
            <el-tag v-if="point.chunk_count !== undefined" size="small" type="info" effect="plain">
              {{ point.chunk_count }} 条内容
            </el-tag>
          </div>
          <div v-if="point.description" class="mm-muted objectives">
            {{ point.description }}
          </div>
          <div v-if="canEdit" class="point-actions">
            <el-button text size="small" @click="openEditPoint(point)">编辑</el-button>
            <el-button text size="small" @click="removePoint(point)">删除</el-button>
          </div>
        </div>
      </div>
    </template>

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
        <el-form-item label="内容说明（可选）">
          <el-input v-model="pointForm.description" type="textarea" :rows="3" />
        </el-form-item>
        <el-form-item label="排序（越小越靠前）">
          <el-input-number v-model="pointForm.sort_order" :min="0" :max="9999" style="width: 100%" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="pointDialog = false">取消</el-button>
        <el-button type="primary" @click="savePoint">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.sub {
  font-size: 13px;
  margin-top: 4px;
}

.actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.entry-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(240px, 1fr));
  gap: 12px;
  margin-bottom: 24px;
}

.entry {
  display: flex;
  gap: 12px;
  align-items: flex-start;
  background: #fff;
  border: 1px solid var(--mm-border);
  border-radius: var(--mm-radius);
  padding: 14px;
  cursor: pointer;
  transition: 0.15s;
}

.entry:hover {
  border-color: var(--mm-primary);
  box-shadow: 0 6px 18px rgba(31, 111, 235, 0.08);
}

.entry-icon {
  font-size: 22px;
  color: var(--mm-primary);
  margin-top: 2px;
}

.entry-title {
  font-weight: 600;
  font-size: 14px;
}

.entry-desc {
  font-size: 12px;
  margin-top: 2px;
}

.section-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin: 8px 0 12px;
}

.section-head h3 {
  margin: 0;
  font-size: 16px;
}

.chapter {
  background: #fff;
  border: 1px solid var(--mm-border);
  border-radius: var(--mm-radius);
  margin-bottom: 12px;
  overflow: hidden;
  padding: 0 14px;
}

.blocks {
  margin-bottom: 8px;
}

.content-block {
  background: #fff;
  border: 1px solid var(--mm-border);
  border-radius: var(--mm-radius);
  padding: 14px 16px;
  margin-bottom: 12px;
}

.block-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 10px;
  padding-bottom: 8px;
  border-bottom: 1px dashed var(--mm-border);
}

.block-title {
  font-weight: 600;
  font-size: 14px;
}

.block-chapter {
  font-size: 12px;
  margin-left: auto;
}


.point {
  padding: 10px 0;
  border-bottom: 1px dashed var(--mm-border);
}

.point:last-child {
  border-bottom: none;
}

.point-main {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.point-title {
  font-weight: 500;
}

.code {
  font-family: 'JetBrains Mono', monospace;
}

.objectives {
  font-size: 12px;
  margin-top: 4px;
}

.point-actions {
  margin-top: 4px;
}

.empty {
  font-size: 12px;
  padding: 8px 0;
}

.row2 {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
}
</style>
