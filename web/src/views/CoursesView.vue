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

/**
 * 书封配色：按课程标识生成，不用固定色表。
 *
 * 为什么用哈希而不是 `Math.random()`：书架每次渲染都会重新计算颜色，
 * 真随机会让同一门课刷新一次换一个颜色，看着像坏了。这里用课程 uuid 的
 * FNV-1a 哈希取色相，同一门课永远同色，新课程自动得到新颜色。
 *
 * 色相只落在「布面书」的区间里：深色布面在 40–120° 的黄绿带会发土、发橄榄，
 * 所以整段跳过；其余区间按家族分布（酒红 / 砖红 / 墨绿 / 深青 / 钢蓝 /
 * 靛蓝 / 紫罗兰 / 紫红）。两本书色相至少差 22°，相邻不会撞色。
 */
const HUE_BANDS: Array<[number, number]> = [
  [0, 14], // 酒红
  [16, 30], // 砖红
  [128, 158], // 墨绿
  [168, 196], // 深青
  [202, 230], // 钢蓝
  [234, 264], // 靛蓝
  [268, 298], // 紫罗兰
  [304, 334], // 紫红
]

function hashValue(key: string): number {
  let hash = 2166136261
  for (let index = 0; index < key.length; index += 1) {
    hash ^= key.charCodeAt(index)
    hash = Math.imul(hash, 16777619)
  }
  return Math.abs(hash)
}

/** 把任意色相吸到最近的可用区间（区间外就往最近的区间边界靠）。 */
function snapHue(hue: number): number {
  let best = HUE_BANDS[0][0]
  let bestDistance = Number.POSITIVE_INFINITY
  for (const [start, end] of HUE_BANDS) {
    const clamped = Math.min(Math.max(hue, start), end)
    const distance = Math.abs(clamped - hue)
    if (distance < bestDistance) {
      bestDistance = distance
      best = clamped
    }
  }
  return best
}

function hueDistance(a: number, b: number): number {
  const diff = Math.abs(a - b)
  return Math.min(diff, 360 - diff)
}

const coverThemes = computed(() => {
  const used: number[] = []
  const themes = new Map<string, { from: string; to: string }>()
  for (const course of store.courses) {
    const seed = course.course_uuid
    let hue = snapHue(hashValue(seed) % 360)
    // 撞色时换到下一个家族的起点，而不是在区间里微调（微调会落回土色带）
    let guard = 0
    while (guard < HUE_BANDS.length && used.some((other) => hueDistance(other, hue) < 22)) {
      const index = HUE_BANDS.findIndex(([start, end]) => hue >= start && hue <= end)
      const next = HUE_BANDS[(index + 1 + guard) % HUE_BANDS.length]
      hue = next[0] + (hashValue(`${seed}:${guard}`) % (next[1] - next[0] + 1))
      guard += 1
    }
    used.push(hue)
    const saturation = 28 + (hashValue(`${seed}:s`) % 11)
    const lightness = 19 + (hashValue(`${seed}:l`) % 7)
    // 第二档限亮：渐变最亮处若超过 30% 明度，11.5px 的简介文字对比度会掉到 3.5 以下
    const toLightness = Math.min(lightness + 13, 30)
    themes.set(seed, {
      from: `hsl(${hue} ${saturation}% ${lightness}%)`,
      to: `hsl(${(hue + 10) % 360} ${saturation - 5}% ${toLightness}%)`,
    })
  }
  return themes
})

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
        v-for="course in store.courses"
        :key="course.course_uuid"
        class="book"
        :style="{
          '--cover-from': coverThemes.get(course.course_uuid)?.from,
          '--cover-to': coverThemes.get(course.course_uuid)?.to,
        }"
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

/* 书架：网格排布，从左到右、逐行填满。
   早期用 flex + justify-content:center，最后一行书少的时候会被居中，
   第二行的左边缘与第一行错开半本书——加新课程时同样错位。
   改成 grid 后每列宽度由同一套列轨道决定，任何行数都严格对齐；
   auto-fill（不是 auto-fit）保证书少时不会被拉大。 */
.shelf {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(196px, 1fr));
  justify-content: start;
  align-items: start;
  gap: 26px 20px;
  padding: 12px 6px 34px;
}

.book {
  position: relative;
  width: 100%;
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
  /* 配色由课程标识哈希生成（见 script 里的 coverThemes），
     这里只消费两个 CSS 变量，不再维护固定色表。 */
  background: linear-gradient(145deg, var(--cover-from, #1b2f4a) 0%, var(--cover-to, #2f557b) 100%);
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
  /* 书封是深色布面，正文用 0.8 白：0.75 在浅一档的封面上会掉到 4:1 以下 */
  color: rgba(255, 255, 255, 0.8);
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
  color: rgba(255, 255, 255, 0.66);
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

@media (max-width: 900px) {
  .shelf {
    grid-template-columns: repeat(auto-fill, minmax(160px, 1fr));
    gap: 18px 14px;
  }
  .book {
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
