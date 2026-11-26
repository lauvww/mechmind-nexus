<script setup lang="ts">
/** 课程列表：学生看已发布课程，教师/管理员额外看到自己的草稿并可以新建。 */
import { onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import * as api from '@/api/courses'
import { useAuthStore } from '@/stores/auth'
import { useCourseStore } from '@/stores/course'
import type { Course } from '@/api/types'

const auth = useAuthStore()
const store = useCourseStore()
const router = useRouter()

const dialogVisible = ref(false)
const submitting = ref(false)
const form = reactive({ title: '', description: '', status: 'published' })

onMounted(async () => {
  await store.loadCourses()
})

async function create(): Promise<void> {
  if (!form.title.trim()) {
    ElMessage.warning('请填写课程名称')
    return
  }
  submitting.value = true
  try {
    const course = await api.createCourse({ ...form })
    ElMessage.success('课程已创建')
    dialogVisible.value = false
    form.title = ''
    form.description = ''
    await store.loadCourses()
    router.push({ name: 'course-detail', params: { courseUuid: course.course_uuid } })
  } finally {
    submitting.value = false
  }
}

function open(course: Course): void {
  router.push({ name: 'course-detail', params: { courseUuid: course.course_uuid } })
}

const STATUS_TEXT: Record<string, string> = {
  draft: '草稿',
  published: '已发布',
  archived: '已归档',
}
</script>

<template>
  <div class="mm-page">
    <div class="mm-page-title">
      <h2>课程</h2>
      <el-button v-if="auth.isTeacher" type="primary" @click="dialogVisible = true">
        <el-icon><Plus /></el-icon>新建课程
      </el-button>
    </div>

    <el-skeleton v-if="store.loading" :rows="4" animated />

    <el-empty v-else-if="!store.courses.length" description="暂无课程">
      <el-button v-if="auth.isTeacher" type="primary" @click="dialogVisible = true">
        创建第一门课程
      </el-button>
    </el-empty>

    <div v-else class="grid">
      <div v-for="course in store.courses" :key="course.course_uuid" class="course-card" @click="open(course)">
        <div class="course-head">
          <span class="course-title">{{ course.title }}</span>
          <el-tag
            size="small"
            :type="course.status === 'published' ? 'success' : course.status === 'draft' ? 'info' : 'warning'"
            effect="plain"
          >
            {{ STATUS_TEXT[course.status] ?? course.status }}
          </el-tag>
        </div>
        <p class="mm-muted desc">{{ course.description || '暂无简介' }}</p>
        <div class="mm-muted meta mm-mono">{{ course.course_uuid }}</div>
      </div>
    </div>

    <el-dialog v-model="dialogVisible" title="新建课程" width="520px">
      <el-form label-position="top">
        <el-form-item label="课程名称" required>
          <el-input v-model="form.title" placeholder="例如：机械原理与机器人技术" maxlength="200" />
        </el-form-item>
        <el-form-item label="课程简介">
          <el-input v-model="form.description" type="textarea" :rows="3" maxlength="1000" />
        </el-form-item>
        <el-form-item label="发布状态">
          <el-radio-group v-model="form.status">
            <el-radio value="draft">草稿</el-radio>
            <el-radio value="published">直接发布</el-radio>
          </el-radio-group>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="submitting" @click="create">创建</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(300px, 1fr));
  gap: 14px;
}

.course-card {
  background: #fff;
  border: 1px solid var(--mm-border);
  border-radius: var(--mm-radius);
  padding: 16px;
  cursor: pointer;
  transition: 0.15s;
}

.course-card:hover {
  border-color: var(--mm-primary);
  box-shadow: 0 6px 20px rgba(31, 111, 235, 0.1);
  transform: translateY(-1px);
}

.course-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.course-title {
  font-weight: 600;
  font-size: 15px;
}

.desc {
  margin: 8px 0;
  font-size: 13px;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.meta {
  font-size: 11px;
}
</style>
