<script setup lang="ts">
/**
 * 知识库管理：导入知识文本 / 文件、按知识点查看内容、检索预览。
 *
 * 结构（2026-11-27 重构后）：
 * - 知识库只存**规范知识内容**，不存书名/作者/出版社/文件名/授权；
 * - 一段内容可关联多个知识点（多选），完全重复的正文按内容哈希自动合并；
 * - 检索预览显示 `has_evidence`，让教师直观看到"哪些问题会被拒答"。
 */
import { computed, onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import PageHeader from '@/components/ui/PageHeader.vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import * as mech from '@/api/mechmind'
import { useAuthStore } from '@/stores/auth'
import { useCourseStore } from '@/stores/course'
import MarkdownView from '@/components/MarkdownView.vue'
import type { IndexStatus, KnowledgeChunk, KnowledgePoint, SearchHit } from '@/api/types'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()
const store = useCourseStore()
const courseUuid = computed(() => String(route.params.courseUuid))

function backToCourse(): void {
  router.push({ name: 'teach-course', params: { courseUuid: courseUuid.value } })
}
/** 课程资料维护与后端 ensure_can_edit 对齐：仅课程负责人或管理员。 */
const canEdit = computed(() => auth.canEditCourse(store.current?.course ?? null))

const status = ref<IndexStatus | null>(null)
const chunks = ref<KnowledgeChunk[]>([])
const loading = ref(false)
/** 加载失败与"确实没有数据"必须区分：失败时不能显示"还没有资料，先上传一段试试"。 */
const loadError = ref('')
const reindexing = ref(false)

const dialog = ref(false)
const form = reactive({
  title: '',
  kp_ids: [] as number[],
  text: '',
  content_type: 'text' as 'text' | 'formula' | 'example' | 'reference',
})
const uploadMode = ref<'text' | 'file'>('text')
const fileList = ref<File[]>([])
const submitting = ref(false)

const chunkDialog = ref(false)
const chunkDoc = ref<KnowledgeChunk | null>(null)

const query = ref('')
const filterKpId = ref<number | null>(null)
const searching = ref(false)
const hits = ref<SearchHit[]>([])
const hasEvidence = ref<boolean | null>(null)
const usableEvidence = ref(false)
const evidenceStatus = ref('')
/** 检索请求序号：快速连续搜索时，先发的慢请求不能覆盖后发的结果。 */
let searchSeq = 0

const points = computed<KnowledgePoint[]>(() => store.current?.knowledge_points ?? [])

const CONTENT_TYPE: Record<string, string> = {
  text: '正文',
  formula: '公式',
  example: '例题',
  reference: '参考资料',
}

onMounted(async () => {
  await store.loadCourse(courseUuid.value)
  if (!canEdit.value) {
    loadError.value = '你不是这门课程的负责人，不能维护课程资料。'
    return
  }
  await refresh()
})

async function refresh(): Promise<void> {
  loading.value = true
  loadError.value = ''
  try {
    const [state, rows] = await Promise.all([
      mech.indexStatus(courseUuid.value),
      mech.listChunks(courseUuid.value, filterKpId.value ?? undefined),
    ])
    status.value = state
    chunks.value = rows
  } catch (error) {
    loadError.value = error instanceof Error ? error.message : '加载失败'
    status.value = null
    chunks.value = []
  } finally {
    loading.value = false
  }
}

async function reindex(): Promise<void> {
  reindexing.value = true
  try {
    await mech.rebuildIndex(courseUuid.value)
    ElMessage.success('索引已更新')
    await refresh()
  } finally {
    reindexing.value = false
  }
}

function openDialog(): void {
  form.title = ''
  form.kp_ids = filterKpId.value ? [filterKpId.value] : []
  form.text = ''
  form.content_type = 'text'
  fileList.value = []
  uploadMode.value = 'text'
  dialog.value = true
}

async function submit(): Promise<void> {
  if (!form.kp_ids.length) {
    ElMessage.warning('请选择至少一个知识点')
    return
  }
  submitting.value = true
  try {
    if (uploadMode.value === 'text') {
      if (!form.text.trim()) {
        ElMessage.warning('请粘贴知识正文')
        return
      }
      const result = await mech.createChunks({
        course_uuid: courseUuid.value,
        kp_ids: form.kp_ids,
        title: form.title,
        text: form.text,
        content_type: form.content_type,
      })
      ElMessage.success(
        `已导入 ${result.chunks} 段内容（新增 ${result.created}，合并重复 ${result.reused}）`,
      )
    } else {
      const file = fileList.value[0]
      if (!file) {
        ElMessage.warning('请选择文件')
        return
      }
      const data = new FormData()
      data.append('course_uuid', courseUuid.value)
      data.append('kp_ids', form.kp_ids.join(','))
      data.append('title', form.title)
      data.append('file', file)
      const result = await mech.uploadChunks(data)
      ElMessage.success(
        `已导入 ${result.chunks} 段内容（新增 ${result.created}，合并重复 ${result.reused}）`,
      )
    }
    dialog.value = false
    await refresh()
  } finally {
    submitting.value = false
  }
}

function onFileChange(uploadFile: { raw?: File }): void {
  const file = uploadFile.raw
  if (!file) {
    fileList.value = []
    return
  }
  const extension = file.name.split('.').pop()?.toLowerCase() ?? ''
  if (!['txt', 'md'].includes(extension)) {
    ElMessage.warning('只支持 .txt / .md 文件')
    fileList.value = []
    return
  }
  if (file.size > 20 * 1024 * 1024) {
    ElMessage.warning('单个文件不能超过 20MB')
    fileList.value = []
    return
  }
  fileList.value = [file]
}

function openChunk(chunk: KnowledgeChunk): void {
  chunkDoc.value = chunk
  chunkDialog.value = true
}

async function removeChunk(chunk: KnowledgeChunk): Promise<void> {
  try {
    await ElMessageBox.confirm(`删除知识内容「${chunk.title}」？`, '确认删除', {
      type: 'warning',
    })
  } catch {
    return
  }
  await mech.deleteChunk(chunk.id)
  ElMessage.success('已删除')
  await refresh()
}

function pointLabel(kpId: number): string {
  const point = points.value.find((item) => item.id === kpId)
  return point ? `${point.code} ${point.title}` : `#${kpId}`
}

async function search(): Promise<void> {
  if (!query.value.trim()) return
  const request = ++searchSeq
  searching.value = true
  try {
    const result = await mech.searchKnowledge(courseUuid.value, query.value, filterKpId.value)
    if (request !== searchSeq) return
    hits.value = result.candidates
    hasEvidence.value = result.has_evidence
    usableEvidence.value = Boolean(result.usable)
    evidenceStatus.value = result.evidence_status ?? ''
  } finally {
    if (request === searchSeq) searching.value = false
  }
}
</script>

<template>
  <div class="mm-page">
    <PageHeader
      eyebrow="教学管理 · 课程资料"
      title="知识内容"
      subtitle="维护规范知识内容；一段内容可关联多个知识点，章节与知识点索引由「更新索引」同步。"
    >
      <template #actions>
        <el-button text @click="backToCourse">← 返回课程</el-button>
        <el-button :loading="reindexing" :disabled="!canEdit" @click="reindex">更新索引</el-button>
        <el-button type="primary" :disabled="!canEdit" @click="openDialog">导入内容</el-button>
      </template>
    </PageHeader>

    <div class="stat-row">
      <div class="stat">
        <div class="stat-value">{{ status?.chunk_count ?? 0 }}</div>
        <div class="mm-muted">知识内容</div>
      </div>
      <div class="stat">
        <div class="stat-value">{{ status?.token_estimate ?? 0 }}</div>
        <div class="mm-muted">估算 Token</div>
      </div>
    </div>

    <el-card shadow="never" class="block">
      <template #header>
        <div class="card-head">
          <span>按知识点查看</span>
          <div class="head-actions">
            <el-select
              v-model="filterKpId"
              clearable
              placeholder="全部知识点"
              style="width: 240px"
              @change="refresh"
            >
              <el-option
                v-for="point in points"
                :key="point.id"
                :label="`${point.code} ${point.title}`"
                :value="point.id"
              />
            </el-select>
            <el-button text size="small" @click="refresh">刷新</el-button>
          </div>
        </div>
      </template>
      <el-table v-loading="loading" :data="chunks" size="small">
        <el-table-column prop="id" label="#" width="70" />
        <el-table-column prop="title" label="内容标题" min-width="200" show-overflow-tooltip />
        <el-table-column label="知识点" min-width="200">
          <template #default="{ row }">
            <el-tag
              v-for="kpId in row.kp_ids"
              :key="kpId"
              size="small"
              effect="plain"
              class="kp-tag"
            >
              {{ pointLabel(kpId) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="类型" width="80">
          <template #default="{ row }">
            <el-tag size="small" :type="row.content_type === 'text' ? 'info' : 'success'" effect="plain">
              {{ CONTENT_TYPE[row.content_type] ?? row.content_type }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="字数" width="80">
          <template #default="{ row }">{{ row.char_count }}</template>
        </el-table-column>
        <el-table-column v-if="canEdit" label="操作" width="130">
          <template #default="{ row }">
            <el-button text size="small" @click="openChunk(row)">查看</el-button>
            <el-button text size="small" type="danger" @click="removeChunk(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>
      <el-alert
        v-if="loadError"
        type="error"
        show-icon
        :closable="false"
        title="知识内容加载失败"
        :description="loadError"
        class="mb8"
      >
        <template #default>
          <el-button size="small" @click="refresh">重试</el-button>
        </template>
      </el-alert>
      <el-empty :image-size="48"
        v-else-if="!loading && !chunks.length"
        description="还没有知识内容，先导入一段试试"
      />
    </el-card>

    <el-card shadow="never" class="block">
      <template #header>
        <div class="card-head">
          <span>内容查找</span>
          <span class="mm-muted">查找课程内容，确认知识点是否覆盖到位</span>
        </div>
      </template>
      <div class="search-row">
        <el-input
          v-model="query"
          placeholder="例如：齿轮的失效形式有哪些"
          clearable
          @keyup.enter="search"
        />
        <el-button type="primary" :loading="searching" :disabled="!canEdit" @click="search">查找</el-button>
      </div>

      <el-alert
        v-if="hasEvidence !== null"
        :type="hasEvidence ? 'success' : usableEvidence ? 'info' : 'warning'"
        :closable="false"
        show-icon
        class="evidence"
        :title="
          hasEvidence
            ? '已找到相关内容，证据评估状态：' + (evidenceStatus || 'SUFFICIENT')
            : usableEvidence
              ? '已检索到相关内容，证据状态：' + (evidenceStatus || 'UNCERTAIN') + '（未经完整语义证据审核）'
              : '暂未找到相关内容，建议补充课程内容'
        "
      />

      <div v-for="hit in hits" :key="hit.chunk_id" class="hit">
        <div class="hit-head">
          <span class="hit-title">{{ hit.title }}</span>
          <span class="mm-muted">{{ hit.content_type === 'text' ? '内容片段' : CONTENT_TYPE[hit.content_type] }}</span>
          <el-tag
            v-for="kpId in hit.kp_ids"
            :key="kpId"
            size="small"
            effect="plain"
            class="kp-tag"
          >
            {{ pointLabel(kpId) }}
          </el-tag>
        </div>
        <div class="hit-body">
          <MarkdownView :content="hit.text" compact />
        </div>
      </div>
    </el-card>

    <el-dialog
      v-model="chunkDialog"
      :title="`内容详情 · ${chunkDoc?.title ?? ''}`"
      width="760px"
    >
      <div v-if="chunkDoc" class="chunk">
        <div class="chunk-head">
          <el-tag
            v-for="kpId in chunkDoc.kp_ids"
            :key="kpId"
            size="small"
            effect="plain"
            class="kp-tag"
          >
            {{ pointLabel(kpId) }}
          </el-tag>
          <span class="mm-muted">{{ chunkDoc.token_count }} tokens</span>
        </div>
        <div class="chunk-body">
          <MarkdownView :content="chunkDoc.content" compact />
        </div>
      </div>
    </el-dialog>

    <el-dialog v-model="dialog" title="导入知识内容" width="680px">
      <el-form label-position="top">
        <div class="row2">
          <el-form-item label="标题（可选）">
            <el-input v-model="form.title" maxlength="500" placeholder="留空则取正文首行" />
          </el-form-item>
          <el-form-item label="内容类型">
            <el-select v-model="form.content_type" style="width: 100%">
              <el-option label="正文" value="text" />
              <el-option label="公式" value="formula" />
              <el-option label="例题" value="example" />
              <el-option label="参考资料" value="reference" />
            </el-select>
          </el-form-item>
        </div>
        <el-form-item label="关联知识点（可多选）" required>
          <el-select
            v-model="form.kp_ids"
            multiple
            filterable
            placeholder="选择知识点"
            style="width: 100%"
          >
            <el-option
              v-for="point in points"
              :key="point.id"
              :label="`${point.code} ${point.title}`"
              :value="point.id"
            />
          </el-select>
        </el-form-item>

        <el-radio-group v-model="uploadMode" class="mode">
          <el-radio-button value="text">粘贴文本</el-radio-button>
          <el-radio-button value="file">上传文件（txt/md）</el-radio-button>
        </el-radio-group>

        <el-form-item v-if="uploadMode === 'text'" label="正文" required>
          <el-input v-model="form.text" type="textarea" :rows="10" placeholder="粘贴知识点正文" />
        </el-form-item>
        <el-form-item v-else label="文件" required>
          <el-upload :auto-upload="false" :limit="1" accept=".txt,.md" :on-change="onFileChange">
            <el-button>选择文件</el-button>
            <template #tip>
              <div class="mm-muted tip">支持 .txt / .md，单份不超过 20MB；PDF 请先转成 Markdown</div>
            </template>
          </el-upload>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialog = false">取消</el-button>
        <el-button type="primary" :loading="submitting" @click="submit">导入</el-button>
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
  gap: 8px;
}

.stat-row {
  display: grid;
  grid-template-columns: repeat(2, 1fr);
  gap: 12px;
  margin-bottom: 16px;
}

.stat {
  background: var(--mm-surface);
  border: 1px solid var(--mm-border);
  border-radius: var(--mm-radius);
  padding: 14px 16px;
}

.stat-value {
  font-size: 24px;
  font-weight: 600;
  color: var(--mm-primary);
}

.card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.head-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.kp-tag {
  margin-right: 4px;
}

.block {
  margin-bottom: 16px;
  border-radius: var(--mm-radius);
}

.search-row {
  display: flex;
  gap: 8px;
}

.evidence {
  margin: 12px 0;
}

.hit {
  border: 1px solid var(--mm-border);
  border-radius: 8px;
  padding: 10px 12px;
  margin-bottom: 10px;
}

.hit-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  font-size: 13px;
}

.hit-title {
  font-weight: 600;
}

.hit-body {
  margin-top: 6px;
  border-left: 3px solid var(--mm-info-border);
  padding-left: 10px;
  max-height: 260px;
  overflow: auto;
}

.chunk-body {
  margin-top: 4px;
  border: 1px solid var(--mm-border);
  border-radius: 6px;
  background: var(--mm-surface);
  padding: 8px 10px;
  max-height: 320px;
  overflow: auto;
}

.row2 {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
}

.mode {
  margin-bottom: 14px;
}

.tip {
  font-size: 12px;
}

.chunk {
  margin-bottom: 12px;
}

.chunk-head {
  display: flex;
  gap: 10px;
  align-items: center;
  font-size: 12px;
}
</style>
