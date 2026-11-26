<script setup lang="ts">
/**
 * 知识库管理：资料上传（文本 / txt / md / PDF）、索引重建、检索预览。
 *
 * 两个产品化细节：
 * - license 为选填：后端允许为空（知识库按「纯知识点」口径上线），这里只做来源提示；
 * - 检索预览显示 `has_evidence`，让教师直观看到"哪些问题会被拒答"。
 */
import { computed, onMounted, reactive, ref } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import * as mech from '@/api/mechmind'
import { useAuthStore } from '@/stores/auth'
import { useCourseStore } from '@/stores/course'
import MarkdownView from '@/components/MarkdownView.vue'
import type { IndexStatus, KnowledgeDocument, KnowledgePoint, SearchHit } from '@/api/types'

const route = useRoute()
const auth = useAuthStore()
const store = useCourseStore()
const courseUuid = computed(() => String(route.params.courseUuid))
/** 课程资料维护与后端 ensure_can_edit 对齐：仅课程负责人或管理员。 */
const canEdit = computed(() => auth.canEditCourse(store.current?.course ?? null))

const status = ref<IndexStatus | null>(null)
const documents = ref<KnowledgeDocument[]>([])
const loading = ref(false)
/** 加载失败与"确实没有数据"必须区分：失败时不能显示"还没有资料，先上传一段试试"。 */
const loadError = ref('')
const reindexing = ref(false)

const dialog = ref(false)
const form = reactive({
  title: '',
  license: '',
  kp_id: null as number | null,
  raw_text: '',
})
const uploadMode = ref<'text' | 'file'>('text')
const fileList = ref<File[]>([])
const submitting = ref(false)

const chunkDialog = ref(false)
const chunkDoc = ref<KnowledgeDocument | null>(null)
const chunkRows = ref<Array<{ id: number; chunk_index: number; tokens: number; text: string }>>([])
const chunkLoading = ref(false)

const query = ref('')
const searching = ref(false)
const hits = ref<SearchHit[]>([])
const hasEvidence = ref<boolean | null>(null)
/** 检索请求序号：快速连续搜索时，先发的慢请求不能覆盖后发的结果。 */
let searchSeq = 0

const points = computed<KnowledgePoint[]>(() => store.current?.knowledge_points ?? [])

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
    const [state, docs] = await Promise.all([
      mech.indexStatus(courseUuid.value),
      mech.listDocuments(courseUuid.value),
    ])
    status.value = state
    documents.value = docs
  } catch (error) {
    loadError.value = error instanceof Error ? error.message : '加载失败'
    status.value = null
    documents.value = []
  } finally {
    loading.value = false
  }
}

async function reindex(): Promise<void> {
  reindexing.value = true
  try {
    const result = await mech.rebuildIndex(courseUuid.value)
    ElMessage.success(`资料整理完成：${result.chunks ?? 0} 个段落`)
    await refresh()
  } finally {
    reindexing.value = false
  }
}

function openDialog(): void {
  form.title = ''
  form.license = ''
  form.kp_id = null
  form.raw_text = ''
  fileList.value = []
  uploadMode.value = 'text'
  dialog.value = true
}

async function submit(): Promise<void> {
  if (!form.title.trim()) {
    ElMessage.warning('请填写资料标题')
    return
  }
  submitting.value = true
  try {
    if (uploadMode.value === 'text') {
      if (!form.raw_text.trim()) {
        ElMessage.warning('请粘贴资料正文')
        return
      }
      await mech.createDocument({
        course_uuid: courseUuid.value,
        kp_id: form.kp_id,
        title: form.title,
        license: form.license,
        raw_text: form.raw_text,
      })
    } else {
      const file = fileList.value[0]
      if (!file) {
        ElMessage.warning('请选择文件')
        return
      }
      const data = new FormData()
      data.append('course_uuid', courseUuid.value)
      data.append('title', form.title)
      data.append('license', form.license)
      if (form.kp_id) data.append('kp_id', String(form.kp_id))
      data.append('auto_index', 'true')
      data.append('file', file)
      await mech.uploadDocument(data)
    }
    ElMessage.success('资料已上传')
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
  if (!['txt', 'md', 'pdf'].includes(extension)) {
    ElMessage.warning('只支持 .txt / .md / .pdf 文件')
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

async function openChunks(doc: KnowledgeDocument): Promise<void> {
  chunkDoc.value = doc
  chunkDialog.value = true
  chunkLoading.value = true
  try {
    chunkRows.value = await mech.listChunks(courseUuid.value, doc.id)
  } finally {
    chunkLoading.value = false
  }
}

async function removeDoc(doc: KnowledgeDocument): Promise<void> {
  try {
    await ElMessageBox.confirm(`删除资料「${doc.title}」及已整理内容？`, '确认删除', {
      type: 'warning',
    })
  } catch {
    return
  }
  await mech.deleteDocument(doc.id)
  ElMessage.success('已删除')
  await refresh()
}

async function search(): Promise<void> {
  if (!query.value.trim()) return
  const request = ++searchSeq
  searching.value = true
  try {
    const result = await mech.searchKnowledge(courseUuid.value, query.value)
    if (request !== searchSeq) return
    hits.value = result.candidates
    hasEvidence.value = result.has_evidence
  } finally {
    if (request === searchSeq) searching.value = false
  }
}
</script>

<template>
  <div class="mm-page">
    <div class="mm-page-title">
      <div>
        <h2>课程资料</h2>
        <div class="mm-muted sub">上传与管理课程讲义、资料，供学习与练习使用</div>
      </div>
      <div class="actions">
        <el-button :loading="reindexing" :disabled="!canEdit" @click="reindex">重新整理</el-button>
        <el-button type="primary" :disabled="!canEdit" @click="openDialog">上传资料</el-button>
      </div>
    </div>

    <div class="stat-row">
      <div class="stat">
        <div class="stat-value">{{ status?.document_count ?? 0 }}</div>
        <div class="mm-muted">资料数</div>
      </div>
      <div class="stat">
        <div class="stat-value">{{ status?.chunk_count ?? 0 }}</div>
        <div class="mm-muted">段落数</div>
      </div>
    </div>

    <el-card shadow="never" class="block">
      <template #header>
        <div class="card-head">
          <span>资料列表</span>
          <el-button text size="small" @click="refresh">刷新</el-button>
        </div>
      </template>
      <el-table v-loading="loading" :data="documents" size="small">
        <el-table-column prop="id" label="#" width="60" />
        <el-table-column prop="title" label="标题" min-width="180" />
        <el-table-column label="知识点" min-width="170" show-overflow-tooltip>
          <template #default="{ row }">
            <template v-if="row.kp_code">
              <span class="mm-mono">{{ row.kp_code }}</span>
              <span v-if="row.kp_title" class="mm-muted">· {{ row.kp_title }}</span>
            </template>
            <span v-else class="mm-muted">—</span>
          </template>
        </el-table-column>
        <el-table-column label="字数" width="80">
          <template #default="{ row }">{{ row.char_count }}</template>
        </el-table-column>
        <el-table-column label="段落" width="70">
          <template #default="{ row }">
            <el-tag size="small" :type="row.chunk_count ? 'success' : 'info'" effect="plain">
              {{ row.chunk_count }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column v-if="canEdit" label="操作" width="130">
          <template #default="{ row }">
            <el-button text size="small" @click="openChunks(row)">段落</el-button>
            <el-button text size="small" type="danger" @click="removeDoc(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>
      <el-alert
        v-if="loadError"
        type="error"
        show-icon
        :closable="false"
        title="资料状态加载失败"
        :description="loadError"
        class="mb8"
      >
        <template #default>
          <el-button size="small" @click="refresh">重试</el-button>
        </template>
      </el-alert>
      <el-empty
        v-else-if="!loading && !documents.length"
        description="还没有资料，先上传一段试试"
      />
    </el-card>

    <el-card shadow="never" class="block">
      <template #header>
        <div class="card-head">
          <span>内容查找</span>
          <span class="mm-muted">查找课程内容，确认资料是否覆盖相关知识点</span>
        </div>
      </template>
      <div class="search-row">
        <el-input
          v-model="query"
          placeholder="例如：机械臂由哪些部分组成"
          clearable
          @keyup.enter="search"
        />
        <el-button type="primary" :loading="searching" :disabled="!canEdit" @click="search">查找</el-button>
      </div>

      <el-alert
        v-if="hasEvidence !== null"
        :type="hasEvidence ? 'success' : 'warning'"
        :closable="false"
        show-icon
        class="evidence"
        :title="
          hasEvidence
            ? '已找到相关内容，可用于学习与练习'
            : '暂未找到相关内容，建议补充课程资料'
        "
      />

      <div v-for="hit in hits" :key="hit.chunk_id" class="hit">
        <div class="hit-head">
          <span class="hit-title">{{ hit.title }}</span>
          <span class="mm-muted">内容片段</span>
        </div>
        <div class="hit-body">
          <MarkdownView :content="hit.text" compact />
        </div>
      </div>
    </el-card>

    <el-dialog
      v-model="chunkDialog"
      :title="`段落预览 · ${chunkDoc?.title ?? ''}（前 ${chunkRows.length} 段，共 ${chunkDoc?.chunk_count ?? chunkRows.length} 段）`"
      width="760px"
    >
      <el-skeleton v-if="chunkLoading" :rows="4" animated />
      <div v-for="chunk in chunkRows" :key="chunk.id" class="chunk">
        <div class="chunk-head">
          <span class="mm-muted">第 {{ chunk.chunk_index + 1 }} 段</span>
        </div>
        <div class="chunk-body">
          <MarkdownView :content="chunk.text" compact />
        </div>
      </div>
      <el-empty v-if="!chunkLoading && !chunkRows.length" description="该资料还没有整理内容" />
    </el-dialog>

    <el-dialog v-model="dialog" title="上传资料" width="680px">
      <el-form label-position="top">
        <div class="row2">
          <el-form-item label="标题" required>
            <el-input v-model="form.title" maxlength="500" />
          </el-form-item>
          <el-form-item label="关联知识点">
            <el-select v-model="form.kp_id" clearable placeholder="可选" style="width: 100%">
              <el-option
                v-for="point in points"
                :key="point.id"
                :label="`${point.code} ${point.title}`"
                :value="point.id"
              />
            </el-select>
          </el-form-item>
        </div>
        <el-form-item label="授权协议 / 来源">
          <el-input v-model="form.license" placeholder="例如：CC BY 4.0 / 课程组自编" maxlength="255" />
        </el-form-item>

        <el-radio-group v-model="uploadMode" class="mode">
          <el-radio-button value="text">粘贴文本</el-radio-button>
          <el-radio-button value="file">上传文件（txt/md/pdf）</el-radio-button>
        </el-radio-group>

        <el-form-item v-if="uploadMode === 'text'" label="正文" required>
          <el-input v-model="form.raw_text" type="textarea" :rows="8" placeholder="粘贴讲义/教材片段" />
        </el-form-item>
        <el-form-item v-else label="文件" required>
          <el-upload :auto-upload="false" :limit="1" accept=".txt,.md,.pdf" :on-change="onFileChange">
            <el-button>选择文件</el-button>
            <template #tip>
              <div class="mm-muted tip">支持 .txt / .md / .pdf，单份不超过 20MB</div>
            </template>
          </el-upload>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialog = false">取消</el-button>
        <el-button type="primary" :loading="submitting" @click="submit">上传</el-button>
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
  grid-template-columns: repeat(3, 1fr);
  gap: 12px;
  margin-bottom: 16px;
}

.stat {
  background: #fff;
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
  border-left: 3px solid #dbeafe;
  padding-left: 10px;
  max-height: 260px;
  overflow: auto;
}

.chunk-body {
  margin-top: 4px;
  border: 1px solid var(--mm-border);
  border-radius: 6px;
  background: #fcfcfd;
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
