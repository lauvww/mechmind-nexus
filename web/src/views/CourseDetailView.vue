<script setup lang="ts">
/**
 * 课程详情：课程信息 + 章节/知识点编辑（教师）+ 各功能入口。
 * 学生看到的是只读的知识点树和功能入口卡片。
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

const chapterDialog = ref(false)
const chapterForm = reactive({ title: '', description: '' })

const pointDialog = ref(false)
const pointForm = reactive({
  id: 0,
  chapter_id: null as number | null,
  code: '',
  parent_code: '',
  title: '',
  objectivesText: '',
  keywordsText: '',
  difficulty: 'medium',
  content: '',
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
  { title: '智能辅导', desc: '围绕课程内容随时提问', path: 'tutor', icon: 'ChatDotRound', teacherOnly: false },
  { title: '练习测评', desc: '随堂练习、批改与薄弱点分析', path: 'assess', icon: 'EditPen', teacherOnly: false },
])

const visibleEntries = computed(() =>
  entries.value.filter((item) => !item.teacherOnly || canEdit.value),
)

async function addChapter(): Promise<void> {
  if (!chapterForm.title.trim()) {
    ElMessage.warning('请填写章节标题')
    return
  }
  await api.createChapter(courseUuid.value, { ...chapterForm })
  ElMessage.success('章节已创建')
  chapterDialog.value = false
  chapterForm.title = ''
  chapterForm.description = ''
  await load()
}

async function removeChapter(chapterId: number): Promise<void> {
  try {
    await ElMessageBox.confirm(
      '删除章节？该章节下的知识点会移出章节并保留，本章内容块会一并删除。',
      '确认删除',
      {
      type: 'warning',
    })
  } catch {
    return
  }
  await api.deleteChapter(chapterId)
  ElMessage.success('已删除')
  await load()
}

function openCreatePoint(): void {
  editing.value = false
  Object.assign(pointForm, {
    id: 0,
    chapter_id: detail.value?.chapters[0]?.id ?? null,
    code: '',
    parent_code: '',
    title: '',
    objectivesText: '',
    keywordsText: '',
    difficulty: 'medium',
    content: '',
  })
  pointDialog.value = true
}

function openEditPoint(point: KnowledgePoint): void {
  editing.value = true
  Object.assign(pointForm, {
    id: point.id,
    chapter_id: point.chapter_id,
    code: point.code,
    parent_code: point.parent_code ?? '',
    title: point.title,
    objectivesText: (point.objectives ?? []).join('\n'),
    keywordsText: (point.keywords ?? []).join('、'),
    difficulty: point.difficulty,
    content: point.content,
  })
  pointDialog.value = true
}

async function savePoint(): Promise<void> {
  if (!pointForm.code.trim() || !pointForm.title.trim()) {
    ElMessage.warning('编码与标题必填')
    return
  }
  const payload = {
    chapter_id: pointForm.chapter_id,
    code: pointForm.code,
    parent_code: pointForm.parent_code || null,
    title: pointForm.title,
    objectives: pointForm.objectivesText
      .split('\n')
      .map((line) => line.trim())
      .filter(Boolean),
    keywords: pointForm.keywordsText
      .split(/[、,，\s]+/)
      .map((word) => word.trim())
      .filter(Boolean),
    difficulty: pointForm.difficulty,
    content: pointForm.content,
  }
  if (editing.value) {
    await api.updateKnowledgePoint(pointForm.id, payload as Partial<KnowledgePoint>)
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

const DIFFICULTY: Record<string, string> = { easy: '入门', medium: '进阶', hard: '挑战' }

/** 章节标题里如果已经带「第 N 章」，显示时去掉，避免和序号重复。 */
function chapterLabel(chapter: { order_index: number; title: string }): string {
  const title = chapter.title.replace(/^第\s*\d+\s*章[\s·、:：-]*/, '').trim()
  return `第 ${chapter.order_index} 章 · ${title || chapter.title}`
}

/** 内容块：只展示 visible 的；markdown 走 MarkdownView，其他类型给明确占位。 */
const visibleBlocks = computed<ContentBlock[]>(() =>
  (detail.value?.content_blocks ?? []).filter((block) => block.visible),
)

const chapterName = computed(() => {
  const map = new Map<number, string>()
  for (const chapter of detail.value?.chapters ?? []) {
    map.set(chapter.id, chapter.title)
  }
  return (chapterId: number | null): string =>
    chapterId === null ? '课程公共内容' : (map.get(chapterId) ?? '其他内容')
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
          <h2>{{ detail.course.title }}</h2>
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
            <span class="mm-muted block-chapter">{{ chapterName(block.chapter_id) }}</span>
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
        <h3>章节与知识点</h3>
        <div v-if="canEdit" class="actions">
          <el-button size="small" @click="chapterDialog = true">新建章节</el-button>
          <el-button size="small" type="primary" @click="openCreatePoint">新建知识点</el-button>
        </div>
      </div>

      <el-empty
        v-if="!detail.chapters.length && !detail.knowledge_points.length"
        description="还没有章节与知识点"
      />

      <div v-for="chapter in detail.chapters" :key="chapter.id" class="chapter">
        <div class="chapter-head">
          <span class="chapter-title">{{ chapterLabel(chapter) }}</span>
          <el-button v-if="canEdit" text size="small" @click="removeChapter(chapter.id)">
            删除
          </el-button>
        </div>
        <div class="points">
          <div
            v-for="point in detail.knowledge_points.filter((item) => item.chapter_id === chapter.id)"
            :key="point.id"
            class="point"
          >
            <div class="point-main">
              <el-tag size="small" effect="plain" class="code">{{ point.code }}</el-tag>
              <span class="point-title">{{ point.title }}</span>
              <el-tag v-if="point.difficulty" size="small" type="info" effect="plain">
                {{ DIFFICULTY[point.difficulty] ?? point.difficulty }}
              </el-tag>
            </div>
            <div v-if="point.objectives.length" class="mm-muted objectives">
              目标：{{ point.objectives.join('；') }}
            </div>
            <div v-if="canEdit" class="point-actions">
              <el-button text size="small" @click="openEditPoint(point)">编辑</el-button>
              <el-button text size="small" @click="removePoint(point)">删除</el-button>
            </div>
          </div>
          <div v-if="!detail.knowledge_points.some((item) => item.chapter_id === chapter.id)" class="mm-muted empty">
            本章还没有知识点
          </div>
        </div>
      </div>

      <div v-if="detail.knowledge_points.some((item) => !item.chapter_id)" class="chapter">
        <div class="chapter-head"><span class="chapter-title">其他知识点</span></div>
        <div class="points">
          <div v-for="point in detail.knowledge_points.filter((item) => !item.chapter_id)" :key="point.id" class="point">
            <div class="point-main">
              <el-tag size="small" effect="plain" class="code">{{ point.code }}</el-tag>
              <span class="point-title">{{ point.title }}</span>
            </div>
            <div v-if="canEdit" class="point-actions">
              <el-button text size="small" @click="openEditPoint(point)">编辑</el-button>
              <el-button text size="small" @click="removePoint(point)">删除</el-button>
            </div>
          </div>
        </div>
      </div>
    </template>

    <el-dialog v-model="chapterDialog" title="新建章节" width="480px">
      <el-form label-position="top">
        <el-form-item label="标题" required>
          <el-input v-model="chapterForm.title" maxlength="200" />
        </el-form-item>
        <el-form-item label="说明">
          <el-input v-model="chapterForm.description" type="textarea" :rows="2" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="chapterDialog = false">取消</el-button>
        <el-button type="primary" @click="addChapter">创建</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="pointDialog" :title="editing ? '编辑知识点' : '新建知识点'" width="620px">
      <el-form label-position="top">
        <div class="row2">
          <el-form-item label="编码" required>
            <el-input v-model="pointForm.code" placeholder="1.1" maxlength="64" />
          </el-form-item>
          <el-form-item label="父知识点编码">
            <el-input v-model="pointForm.parent_code" placeholder="留空表示根节点" maxlength="64" />
          </el-form-item>
        </div>
        <el-form-item label="标题" required>
          <el-input v-model="pointForm.title" maxlength="200" />
        </el-form-item>
        <div class="row2">
          <el-form-item label="所属章节">
            <el-select v-model="pointForm.chapter_id" clearable placeholder="不归章" style="width: 100%">
              <el-option
                v-for="chapter in detail?.chapters ?? []"
                :key="chapter.id"
                :label="chapter.title"
                :value="chapter.id"
              />
            </el-select>
          </el-form-item>
          <el-form-item label="难度">
            <el-select v-model="pointForm.difficulty" style="width: 100%">
              <el-option label="入门" value="easy" />
              <el-option label="进阶" value="medium" />
              <el-option label="挑战" value="hard" />
            </el-select>
          </el-form-item>
        </div>
        <el-form-item label="学习目标（每行一条）">
          <el-input v-model="pointForm.objectivesText" type="textarea" :rows="2" />
        </el-form-item>
        <el-form-item label="关键词（顿号/逗号分隔）">
          <el-input v-model="pointForm.keywordsText" />
        </el-form-item>
        <el-form-item label="正文（可选，供生成资源时参考）">
          <el-input v-model="pointForm.content" type="textarea" :rows="3" />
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


.chapter-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 10px 14px;
  background: #fafbfc;
  border-bottom: 1px solid var(--mm-border);
}

.chapter-title {
  font-weight: 600;
  font-size: 14px;
}

.points {
  padding: 6px 14px 12px;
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
