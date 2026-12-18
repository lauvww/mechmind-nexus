<script setup lang="ts">
/** 课程目录：专业方向与课程名筛选，真实课程列表；教师可新建课程。 */
import { computed, onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import * as api from '@/api/courses'
import { useAuthStore } from '@/stores/auth'
import { useCourseStore } from '@/stores/course'
import PageHeader from '@/components/ui/PageHeader.vue'
import Toolbar from '@/components/ui/Toolbar.vue'
import EmptyState from '@/components/ui/EmptyState.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import StatusBadge from '@/components/ui/StatusBadge.vue'
import type { Course } from '@/api/types'

const auth = useAuthStore()
const store = useCourseStore()
const router = useRouter()

const dialogVisible = ref(false)
const submitting = ref(false)
const loadError = ref('')
const keyword = ref('')
const category = ref('')
const form = reactive({ name: '', description: '', category: '', status: 'draft' })
const formError = ref('')

onMounted(load)

async function load(): Promise<void> {
  loadError.value = ''
  try {
    await store.loadCourses()
  } catch (error) {
    loadError.value = (error as Error).message || '课程目录暂时无法加载。'
  }
}

const categories = computed(() => {
  const set = new Set<string>()
  for (const row of store.courses) if (row.category) set.add(row.category)
  for (const label of ['机械基础与设计', '机械制造与材料成型', '汽车工程']) set.add(label)
  return Array.from(set)
})

const visibleCourses = computed(() => {
  const text = keyword.value.trim().toLowerCase()
  return store.courses.filter((course) => {
    if (category.value && course.category !== category.value) return false
    if (!text) return true
    return (
      course.name.toLowerCase().includes(text) ||
      (course.description ?? '').toLowerCase().includes(text)
    )
  })
})

function clearFilters(): void {
  keyword.value = ''
  category.value = ''
}

function openCourse(course: Course): void {
  void router.push({ name: 'learn-course', params: { courseUuid: course.course_uuid } })
}

function openManage(course: Course): void {
  void router.push({ name: 'teach-course', params: { courseUuid: course.course_uuid } })
}

function statusLabel(course: Course): string {
  return course.status === 'published' ? '已发布' : course.status === 'archived' ? '已归档' : '草稿'
}

function openCreate(): void {
  form.name = ''
  form.description = ''
  form.category = ''
  form.status = 'draft'
  formError.value = ''
  dialogVisible.value = true
}

async function create(): Promise<void> {
  formError.value = ''
  if (!form.name.trim()) {
    formError.value = '请填写课程名称。'
    return
  }
  submitting.value = true
  try {
    const course = await api.createCourse({
      name: form.name.trim(),
      description: form.description.trim(),
      category: form.category,
      status: form.status,
    })
    dialogVisible.value = false
    await store.loadCourses()
    await router.push({ name: 'learn-course', params: { courseUuid: course.course_uuid } })
  } catch (error) {
    const candidate = error as { response?: { data?: { message?: string } } }
    formError.value = candidate?.response?.data?.message || '课程创建失败，请稍后重试。'
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <div class="mm-page courses-page">
    <PageHeader
      eyebrow="学习"
      title="课程目录"
      :subtitle="store.courses.length ? `共 ${store.courses.length} 门课程，按专业方向查找并进入学习。` : '按专业方向查找课程并进入学习。'"
    >
      <template #actions>
        <el-button v-if="auth.isTeacher" type="primary" @click="openCreate">
          <el-icon><Plus /></el-icon> 新建课程
        </el-button>
      </template>
    </PageHeader>

    <Toolbar :count="visibleCourses.length" count-label="门课程">
      <el-input
        v-model="keyword"
        placeholder="搜索课程名称或简介"
        clearable
        style="width: 260px"
      >
        <template #prefix><el-icon><Search /></el-icon></template>
      </el-input>
      <el-select v-model="category" placeholder="全部专业方向" clearable style="width: 190px">
        <el-option v-for="item in categories" :key="item" :label="item" :value="item" />
      </el-select>
      <el-button v-if="keyword || category" text @click="clearFilters">清空筛选</el-button>
    </Toolbar>

    <ErrorState
      v-if="loadError"
      title="课程目录暂时无法加载"
      :message="loadError"
      @retry="load"
    />

    <div v-else-if="store.loading && !store.courses.length" class="course-grid" aria-label="正在加载课程">
      <div v-for="index in 6" :key="index" class="course-skeleton">
        <el-skeleton :rows="3" animated />
      </div>
    </div>

    <EmptyState
      v-else-if="!store.courses.length"
      title="还没有课程"
      :description="auth.isTeacher ? '创建第一门课程后，学生就能在课程目录中看到已发布内容。' : '课程内容尚未发布，请稍后再来。'"
      tone="empty"
    >
      <el-button v-if="auth.isTeacher" type="primary" @click="openCreate">新建课程</el-button>
    </EmptyState>

    <EmptyState
      v-else-if="!visibleCourses.length"
      title="没有符合条件的课程"
      description="尝试更换关键词或清除专业方向筛选。"
      tone="filter"
    >
      <el-button @click="clearFilters">清空筛选</el-button>
    </EmptyState>

    <div v-else class="course-grid">
      <article v-for="course in visibleCourses" :key="course.course_uuid" class="course-card">
        <div class="course-visual" aria-hidden="true">
          <svg viewBox="0 0 320 96" preserveAspectRatio="xMidYMid slice" class="course-art">
            <path d="M0 76h320M0 20h320" stroke="currentColor" stroke-opacity="0.16" />
            <path d="M28 76V38l28-16 28 16v38" stroke="currentColor" stroke-opacity="0.55" fill="none" />
            <circle cx="56" cy="50" r="10" stroke="currentColor" stroke-opacity="0.6" fill="none" />
            <path d="M108 76V30h52v46M108 48h52M108 60h52" stroke="currentColor" stroke-opacity="0.45" fill="none" />
            <path d="M190 76l38-48 38 48h-76Z" stroke="currentColor" stroke-opacity="0.4" fill="none" />
            <circle cx="228" cy="54" r="8" stroke="currentColor" stroke-opacity="0.55" fill="none" />
            <path d="M284 76V42m0 0l-10 12m10-12l10 12" stroke="currentColor" stroke-opacity="0.38" fill="none" />
          </svg>
          <span class="course-direction">{{ course.category || '机械类专业' }}</span>
        </div>

        <div class="course-body">
          <el-tooltip :content="course.name" placement="top" :show-after="500">
            <RouterLink
              :to="{ name: 'learn-course', params: { courseUuid: course.course_uuid } }"
              class="course-title"
            >
              {{ course.name }}
            </RouterLink>
          </el-tooltip>
          <p class="course-desc">{{ course.description || '课程简介正在整理中。' }}</p>
        </div>

        <footer class="course-foot">
          <StatusBadge
            :label="statusLabel(course)"
            :tone="course.status === 'published' ? 'success' : course.status === 'archived' ? 'warning' : 'neutral'"
            size="small"
          />
          <div class="course-actions">
            <el-button v-if="auth.isTeacher && auth.canEditCourse(course)" link type="primary" size="small" @click="openManage(course)">
              维护
            </el-button>
            <el-button link type="primary" @click="openCourse(course)">进入课程 →</el-button>
          </div>
        </footer>
      </article>
    </div>

    <el-dialog v-model="dialogVisible" title="新建课程" width="520px" destroy-on-close>
      <el-form label-position="top" @submit.prevent="create">
        <el-form-item label="课程名称" required>
          <el-input v-model="form.name" maxlength="200" placeholder="例如：机械原理与机器人技术" />
        </el-form-item>
        <el-form-item label="专业方向">
          <el-select v-model="form.category" clearable placeholder="可选" style="width: 100%">
            <el-option v-for="item in categories" :key="item" :label="item" :value="item" />
          </el-select>
        </el-form-item>
        <el-form-item label="课程简介">
          <el-input v-model="form.description" type="textarea" :rows="3" maxlength="1000" />
        </el-form-item>
        <el-form-item label="发布状态">
          <el-radio-group v-model="form.status">
            <el-radio value="draft">草稿</el-radio>
            <el-radio value="published">创建后发布</el-radio>
          </el-radio-group>
        </el-form-item>
        <div v-if="formError" class="dialog-error" role="alert">{{ formError }}</div>
      </el-form>
      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="submitting" @click="create">创建</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.course-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(260px, 1fr));
  gap: 16px;
  align-items: stretch;
}

.course-card {
  display: flex;
  flex-direction: column;
  min-height: 220px;
  background: var(--mm-surface);
  border: 1px solid var(--mm-border);
  border-radius: var(--mm-radius-panel);
  overflow: hidden;
  transition:
    border-color var(--mm-duration-base) var(--mm-ease-standard),
    transform var(--mm-duration-base) var(--mm-ease-standard);
}

.course-card:hover {
  border-color: var(--mm-selected-border);
  transform: translateY(-1px);
}

.course-visual {
  position: relative;
  height: 92px;
  flex: none;
  background: var(--mm-surface-subtle);
  color: var(--mm-text-muted);
  border-bottom: 1px solid var(--mm-border);
  overflow: hidden;
}

.course-art {
  width: 100%;
  height: 100%;
  display: block;
}

.course-direction {
  position: absolute;
  left: 12px;
  top: 10px;
  font-size: 11px;
  font-weight: 600;
  color: var(--mm-text-secondary);
  background: rgba(255, 255, 255, 0.82);
  border: 1px solid var(--mm-border);
  border-radius: 4px;
  padding: 1px 6px;
}

.course-body {
  padding: 12px 14px 4px;
  flex: 1;
  min-width: 0;
}

.course-title {
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  font-size: 15px;
  font-weight: 600;
  line-height: 1.45;
  color: var(--mm-text);
  min-height: 42px;
}

.course-title:hover {
  color: var(--mm-primary);
}

.course-desc {
  margin: 5px 0 0;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  font-size: 12.5px;
  line-height: 1.55;
  color: var(--mm-text-secondary);
  min-height: 39px;
}

.course-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 14px 10px;
  margin-top: 6px;
  border-top: 1px solid var(--el-border-color-lighter);
}

.course-actions {
  display: flex;
  align-items: center;
  gap: 4px;
}

.course-skeleton {
  background: var(--mm-surface);
  border: 1px solid var(--mm-border);
  border-radius: var(--mm-radius-panel);
  padding: 16px;
  min-height: 220px;
}

.dialog-error {
  margin-top: 4px;
  padding: 8px 10px;
  border-radius: 6px;
  background: var(--mm-danger-bg);
  border: 1px solid var(--mm-danger-border);
  color: var(--mm-danger);
  font-size: 12.5px;
}

@media (max-width: 600px) {
  .course-grid {
    grid-template-columns: 1fr;
  }
}
</style>
