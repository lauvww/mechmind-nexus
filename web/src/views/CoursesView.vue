<script setup lang="ts">
/** 课程列表：学生看已发布课程，教师/管理员额外看到自己的草稿并可以新建。 */
import { computed, onMounted, reactive, ref } from 'vue'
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
const form = reactive({ name: '', description: '', category: '', status: 'draft' })

onMounted(async () => {
  await store.loadCourses()
})

async function create(): Promise<void> {
  if (!form.name.trim()) {
    ElMessage.warning('请填写课程名称')
    return
  }
  submitting.value = true
  try {
    const course = await api.createCourse({ ...form })
    ElMessage.success('课程已创建')
    dialogVisible.value = false
    form.name = ''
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

const courseCount = computed(() => store.courses.length)

/** 书脊配色按课程顺序轮换，避免每本书都一个颜色。 */
const TONES = ['navy', 'brick', 'forest', 'ochre', 'slate', 'teal', 'wine']
function tone(index: number): string {
  return TONES[index % TONES.length]
}
</script>

<template>
  <div class="mm-page">
    <div class="mm-page-title">
      <div>
        <h2>课程</h2>
        <div class="mm-muted sub">
          {{ courseCount ? `共 ${courseCount} 门课程，选择一本开始学习` : '选择一本课程开始学习' }}
        </div>
      </div>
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

    <div v-else class="shelf">
      <article
        v-for="(course, index) in store.courses"
        :key="course.course_uuid"
        class="book"
        :class="`tone-${tone(index)}`"
        role="button"
        tabindex="0"
        :aria-label="`打开课程：${course.name}`"
        @click="open(course)"
        @keydown.enter="open(course)"
        @keydown.space.prevent="open(course)"
      >
        <div class="book-cover">
          <div class="book-top">
            <span class="book-series">机械类专业课程</span>
            <span
              v-if="course.status !== 'published'"
              class="book-state"
            >{{ STATUS_TEXT[course.status] ?? course.status }}</span>
          </div>

          <h3 class="book-title" :class="{ 'is-long': course.name.length >= 8 }">
            {{ course.name }}
          </h3>
          <span class="book-rule" />
          <p class="book-desc">{{ course.description || '课程内容正在整理中。' }}</p>

          <div class="book-footer">
            <span class="book-mark">机理智枢</span>
            <span class="book-open">翻开课程 <span aria-hidden="true">→</span></span>
          </div>
        </div>
      </article>
    </div>

    <el-dialog v-model="dialogVisible" title="新建课程" width="520px">
      <el-form label-position="top">
        <el-form-item label="课程名称" required>
          <el-input v-model="form.name" placeholder="例如：机械原理与机器人技术" maxlength="200" />
        </el-form-item>
        <el-form-item label="专业方向">
          <el-select v-model="form.category" clearable placeholder="可选" style="width: 100%">
            <el-option label="机械基础与设计" value="机械基础与设计" />
            <el-option label="机械制造与材料成型" value="机械制造与材料成型" />
            <el-option label="汽车工程" value="汽车工程" />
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
      </el-form>
      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="submitting" @click="create">创建</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.sub {
  font-size: 13px;
  margin-top: 4px;
}

.shelf {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  align-items: flex-start;
  gap: 26px 20px;
  padding: 12px 6px 34px;
}

.book {
  position: relative;
  flex: 0 0 196px;
  width: 196px;
  aspect-ratio: 0.69;
  min-height: 268px;
  border-radius: 3px 10px 10px 3px;
  cursor: pointer;
  overflow: hidden;
  box-shadow:
    7px 10px 20px rgba(15, 23, 42, 0.18),
    1px 0 0 rgba(255, 255, 255, 0.28) inset;
  transition: transform 0.22s ease, box-shadow 0.22s ease;
  outline: none;
}

.book:hover,
.book:focus-visible {
  transform: translateY(-6px) rotate(-0.8deg);
  box-shadow:
    10px 16px 30px rgba(15, 23, 42, 0.24),
    1px 0 0 rgba(255, 255, 255, 0.28) inset;
}

/* 书脊 */
.book::before {
  content: '';
  position: absolute;
  inset: 0 auto 0 0;
  width: 15px;
  z-index: 2;
  background: linear-gradient(
    90deg,
    rgba(0, 0, 0, 0.28),
    rgba(255, 255, 255, 0.13) 55%,
    rgba(0, 0, 0, 0.18)
  );
  border-right: 1px solid rgba(255, 255, 255, 0.18);
}

/* 书口（纸张边缘） */
.book::after {
  content: '';
  position: absolute;
  inset: 3px 0 3px auto;
  width: 7px;
  z-index: 2;
  border-radius: 0 7px 7px 0;
  background: repeating-linear-gradient(
    180deg,
    #f4efe4 0 2px,
    #fffdf8 2px 3px
  );
  box-shadow: -2px 0 4px rgba(0, 0, 0, 0.16) inset;
}

.book-cover {
  position: relative;
  height: 100%;
  padding: 20px 20px 16px 31px;
  display: flex;
  flex-direction: column;
  color: #f8fafc;
}

.book-cover::before {
  content: '';
  position: absolute;
  inset: 0;
  pointer-events: none;
  background:
    linear-gradient(120deg, rgba(255, 255, 255, 0.13), transparent 38%),
    linear-gradient(0deg, rgba(0, 0, 0, 0.16), transparent 42%);
}

.book-top {
  position: relative;
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
}

.book-series {
  font-size: 9px;
  letter-spacing: 2px;
  text-transform: uppercase;
  color: rgba(255, 255, 255, 0.68);
}

.book-state {
  font-size: 10px;
  letter-spacing: 1px;
  padding: 2px 6px;
  border: 1px solid rgba(255, 255, 255, 0.38);
  border-radius: 3px;
  color: rgba(255, 255, 255, 0.82);
  white-space: nowrap;
}

.book-title {
  position: relative;
  margin: 24px 0 0;
  font-family: 'Noto Serif SC', 'Songti SC', SimSun, serif;
  font-size: 19px;
  font-weight: 700;
  line-height: 1.4;
  letter-spacing: 0.5px;
  overflow-wrap: anywhere;
  /* 课程名最长 200 字：不截断会把简介和页脚挤出封面。 */
  display: -webkit-box;
  -webkit-line-clamp: 3;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.book-title.is-long {
  font-size: 16.5px;
  letter-spacing: 0;
}

.book-rule {
  position: relative;
  display: block;
  width: 30px;
  height: 2px;
  margin: 12px 0;
  background: rgba(255, 255, 255, 0.5);
}

.book-desc {
  position: relative;
  margin: 0;
  font-size: 11.5px;
  line-height: 1.75;
  color: rgba(255, 255, 255, 0.75);
  display: -webkit-box;
  -webkit-line-clamp: 4;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.book-footer {
  position: relative;
  margin-top: auto;
  padding-top: 14px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 10px;
  color: rgba(255, 255, 255, 0.58);
}

.book-mark {
  letter-spacing: 1px;
}

.book-open {
  opacity: 0;
  transform: translateX(-3px);
  transition: 0.2s ease;
  color: rgba(255, 255, 255, 0.92);
}

.book:hover .book-open,
.book:focus-visible .book-open {
  opacity: 1;
  transform: translateX(0);
}

/* 书封配色 */
.tone-navy .book-cover {
  background: linear-gradient(145deg, #1b2f4a 0%, #2f557b 100%);
}
.tone-brick .book-cover {
  background: linear-gradient(145deg, #5b2a23 0%, #8b4a37 100%);
}
.tone-forest .book-cover {
  background: linear-gradient(145deg, #1f3b32 0%, #3d6554 100%);
}
.tone-ochre .book-cover {
  background: linear-gradient(145deg, #5a431c 0%, #8f6b2d 100%);
}
.tone-slate .book-cover {
  background: linear-gradient(145deg, #2b3440 0%, #4b5b6e 100%);
}
.tone-teal .book-cover {
  background: linear-gradient(145deg, #173f45 0%, #2b6f72 100%);
}
.tone-wine .book-cover {
  background: linear-gradient(145deg, #4a1f35 0%, #7a3a52 100%);
}

@media (max-width: 900px) {
  .shelf {
    gap: 18px 14px;
  }
  .book {
    flex-basis: 160px;
    width: 160px;
    min-height: 230px;
  }
  .book-title {
    font-size: 17px;
    margin-top: 18px;
  }
  .book-desc {
    -webkit-line-clamp: 4;
  }
}
</style>
