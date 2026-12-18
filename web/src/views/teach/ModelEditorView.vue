<script setup lang="ts">
/** 独立模型编辑页：基本信息、文件、显示配置、高级 JSON 与实时预览。 */
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import * as mech from '@/api/mechmind'
import * as coursesApi from '@/api/courses'
import { useAuthStore } from '@/stores/auth'
import Asset3DViewer from '@/components/Asset3DViewer.vue'
import AssemblyManifestEditor from '@/components/AssemblyManifestEditor.vue'
import PageHeader from '@/components/ui/PageHeader.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import { mediaUrl } from '@/utils/media'
import type { Asset3D, AssetCategory, Course, Hotspot } from '@/api/types'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()

const assetId = computed<number | null>(() => {
  const raw = route.params.assetId
  if (raw === undefined) return null
  const value = Number(raw)
  return Number.isInteger(value) && value > 0 ? value : null
})
const isEdit = computed(() => assetId.value !== null)

const loading = ref(true)
const loadError = ref('')
const saving = ref(false)
const uploadingGlb = ref(false)
const formError = ref('')
const manifestError = ref('')

const categories = ref<AssetCategory[]>([])
const courses = ref<Course[]>([])
const modelFiles = ref<string[]>([])
const glbNodeNames = ref<string[]>([])

const form = reactive({
  name: '',
  category_id: null as number | null,
  course_uuid: '',
  glb_path: '',
  status: 'draft',
  manifest: {} as Record<string, unknown>,
})
const manifestText = ref('{}')
const hotspotsText = ref('[]')
const editingOriginalGlb = ref('')
const originalAsset = ref<Asset3D | null>(null)

const courseOptions = computed(() => courses.value.filter((course) => auth.canEditCourse(course)))

const categoryTree = computed(() => {
  const byParent = new Map<number | null, AssetCategory[]>()
  for (const row of categories.value) {
    byParent.set(row.parent_id, [...(byParent.get(row.parent_id) ?? []), row])
  }
  const build = (parent: number | null): Array<{ id: string; name: string; children: Array<any> }> =>
    (byParent.get(parent) ?? [])
      .slice()
      .sort((a, b) => a.sort - b.sort || a.id - b.id)
      .map((row) => ({
        id: `c${row.id}`,
        name: row.name,
        children: build(row.id),
      }))
  return build(null)
})

const categoryKey = computed<string>({
  get: () => (form.category_id == null ? '' : `c${form.category_id}`),
  set: (key) => {
    const raw = String(key ?? '')
    form.category_id = raw.startsWith('c') ? Number(raw.slice(1)) : null
  },
})

watch(
  () => form.manifest,
  (value) => {
    manifestText.value = JSON.stringify(value ?? {}, null, 2)
  },
  { deep: true },
)

function isObject(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value)
}

function applyManifestText(): boolean {
  manifestError.value = ''
  try {
    const parsed = JSON.parse(manifestText.value || '{}') as unknown
    if (!isObject(parsed)) throw new Error('manifest 必须是 JSON 对象')
    form.manifest = parsed
    return true
  } catch (error) {
    manifestError.value = (error as Error).message || 'JSON 解析失败'
    return false
  }
}

function parseHotspots(): Hotspot[] | null {
  try {
    const parsed = JSON.parse(hotspotsText.value.trim() || '[]') as unknown
    if (!Array.isArray(parsed)) throw new Error('必须是 JSON 数组')
    return parsed as Hotspot[]
  } catch (error) {
    formError.value = `标注点格式有误：${(error as Error).message}`
    return null
  }
}

async function readGlbNodeNames(file: File): Promise<string[]> {
  try {
    const buffer = await file.arrayBuffer()
    if (buffer.byteLength < 20) return []
    const view = new DataView(buffer)
    if (view.getUint32(0, true) !== 0x46546c67) return []
    const jsonLength = view.getUint32(12, true)
    const jsonText = new TextDecoder().decode(new Uint8Array(buffer, 20, jsonLength))
    const json = JSON.parse(jsonText) as { nodes?: Array<{ name?: string }> }
    return (json.nodes ?? []).map((node) => node.name ?? '').filter(Boolean)
  } catch {
    return []
  }
}

async function uploadGlb(uploadFile: { raw?: File }): Promise<void> {
  const file = uploadFile.raw
  if (!file) return
  uploadingGlb.value = true
  formError.value = ''
  try {
    const uploaded = await mech.uploadAssetModel(file)
    form.glb_path = uploaded.glb_path
    const names = await readGlbNodeNames(file)
    if (names.length) glbNodeNames.value = names
    modelFiles.value = await mech.listAssetModels().catch(() => modelFiles.value)
  } catch (error) {
    formError.value = `模型文件上传失败：${(error as Error).message || '请稍后重试'}`
  } finally {
    uploadingGlb.value = false
  }
}

onMounted(load)

async function load(): Promise<void> {
  loading.value = true
  loadError.value = ''
  try {
    const [categoryRows, courseRows, files] = await Promise.all([
      mech.listAssetCategories(),
      coursesApi.listCourses().catch(() => []),
      mech.listAssetModels().catch(() => []),
    ])
    categories.value = categoryRows
    courses.value = courseRows
    modelFiles.value = files

    if (assetId.value) {
      const asset = await mech.getAsset(assetId.value)
      if (!asset.can_edit) {
        loadError.value = '当前账号无权编辑这个模型。'
        return
      }
      originalAsset.value = asset
      editingOriginalGlb.value = asset.glb_path
      form.name = asset.name
      form.category_id = asset.category_id
      form.course_uuid = asset.course_uuid ?? ''
      form.glb_path = asset.glb_path
      form.status = asset.status
      form.manifest = JSON.parse(JSON.stringify(asset.manifest ?? {})) as Record<string, unknown>
      hotspotsText.value = JSON.stringify(asset.hotspots ?? [], null, 2)
      glbNodeNames.value = Object.keys((asset.manifest?.nodes as Record<string, unknown>) ?? {})
    } else {
      form.course_uuid = courseOptions.value[0]?.course_uuid ?? ''
      form.manifest = {
        nodes: {},
        motions: [],
        explode: { mode: 'radial', distance: 0.55 },
        assembly_steps: [],
      }
    }
    manifestText.value = JSON.stringify(form.manifest, null, 2)
  } catch (error) {
    loadError.value = (error as Error).message || '模型编辑内容暂时无法加载。'
  } finally {
    loading.value = false
  }
}

function goBack(): void {
  void router.push({ name: 'teach-models' })
}

function onViewerLoaded(parts: string[]): void {
  if (parts.length) glbNodeNames.value = Array.from(new Set([...glbNodeNames.value, ...parts]))
}

async function save(): Promise<void> {
  formError.value = ''
  if (!form.name.trim()) {
    formError.value = '请填写模型名称。'
    return
  }
  if (!applyManifestText()) {
    formError.value = '显示配置 JSON 格式有误，请修正后再保存。'
    return
  }
  const hotspots = parseHotspots()
  if (!hotspots) return
  saving.value = true
  try {
    if (assetId.value) {
      const updated = await mech.updateAsset(assetId.value, {
        name: form.name.trim(),
        category_id: form.category_id,
        glb_path: form.glb_path,
        status: form.status,
        manifest: form.manifest,
        hotspots: hotspots as unknown as Array<Record<string, unknown>>,
      })
      const warnings = updated.teaching_warnings ?? []
      if (warnings.length) {
        const removed = warnings.reduce(
          (sum, row) => sum + row.removed_focus_nodes.length + row.removed_node_notes.length,
          0,
        )
        ElMessage.warning(`模型已保存；已清理 ${warnings.length} 个教学关联中失效的节点引用（${removed} 处）。`)
      } else {
        ElMessage.success('模型已保存')
      }
    } else {
      await mech.createAsset({
        course_uuid: form.course_uuid,
        name: form.name.trim(),
        category_id: form.category_id,
        glb_path: form.glb_path,
        status: form.status,
        manifest: form.manifest,
        hotspots: hotspots as unknown as Array<Record<string, unknown>>,
      })
      ElMessage.success('模型已创建')
    }
    goBack()
  } catch (error) {
    formError.value = (error as Error).message || '保存失败，请稍后重试。填写内容仍在当前页面。'
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <div class="mm-page model-editor-page">
    <PageHeader
      eyebrow="教学管理 · 模型"
      :title="isEdit ? `编辑模型：${originalAsset?.name ?? ''}` : '新增三维模型'"
      subtitle="填写基本信息、选择或上传 GLB，并在可视化编辑器中配置零件、运动、爆炸与装配顺序。"
    >
      <template #actions>
        <el-button @click="goBack">返回模型管理</el-button>
        <el-button type="primary" :loading="saving" :disabled="loading || Boolean(loadError)" @click="save">
          保存模型
        </el-button>
      </template>
    </PageHeader>

    <div v-if="loading" class="editor-skeleton"><el-skeleton :rows="8" animated /></div>

    <ErrorState v-else-if="loadError" title="模型编辑页无法打开" :message="loadError" @retry="load" />

    <div v-else class="editor-layout">
      <div class="editor-main">
        <section class="panel-section form-section">
          <header class="section-head"><h2>基本信息</h2></header>
          <div class="form-grid">
            <label class="field">
              <span class="field-label">名称 <em>*</em></span>
              <el-input v-model="form.name" maxlength="255" placeholder="例如：曲柄滑块机构" />
            </label>
            <label class="field">
              <span class="field-label">所属目录</span>
              <el-tree-select
                v-model="categoryKey"
                :data="categoryTree"
                node-key="id"
                :props="{ label: 'name', children: 'children' }"
                check-strictly
                clearable
                default-expand-all
                placeholder="未分类"
                style="width: 100%"
              />
            </label>
            <label class="field">
              <span class="field-label">所属课程</span>
              <el-select
                v-model="form.course_uuid"
                clearable
                placeholder="不关联课程（全局资源）"
                style="width: 100%"
                :disabled="isEdit"
              >
                <el-option v-for="course in courseOptions" :key="course.course_uuid" :label="course.name" :value="course.course_uuid" />
              </el-select>
            </label>
            <label class="field">
              <span class="field-label">状态</span>
              <el-select v-model="form.status" style="width: 100%">
                <el-option label="草稿" value="draft" />
                <el-option label="已发布" value="published" />
                <el-option label="已归档" value="archived" />
              </el-select>
            </label>
          </div>
          <p class="field-hint">知识点关联在「课程维护 → 知识点 → 三维资源」中配置；同一模型可关联多个课程与知识点。</p>
        </section>

        <section class="panel-section form-section">
          <header class="section-head"><h2>模型文件</h2></header>
          <div class="file-row">
            <el-select
              v-model="form.glb_path"
              filterable
              allow-create
              clearable
              placeholder="选择已有 GLB，或上传新的 GLB"
              style="flex: 1"
            >
              <el-option v-for="item in modelFiles" :key="item" :label="item" :value="item" />
            </el-select>
            <el-upload
              :auto-upload="false"
              :limit="1"
              accept=".glb"
              :show-file-list="false"
              :on-change="uploadGlb"
            >
              <el-button :loading="uploadingGlb">上传 GLB</el-button>
            </el-upload>
          </div>
          <p class="field-hint">
            上传的 GLB 保存到 <code>assets3d/models</code> 并自动填入相对路径；三维资产只接受 GLB，不做 CAD 转换。
          </p>
        </section>

        <section class="panel-section form-section">
          <header class="section-head">
            <h2>零件与装配显示配置</h2>
            <span class="mm-muted section-sub">可视化编辑优先；节点名来自当前 GLB</span>
          </header>
          <AssemblyManifestEditor v-model="form.manifest" :node-names="glbNodeNames" />
        </section>

        <section class="panel-section form-section">
          <header class="section-head"><h2>高级配置</h2></header>
          <el-collapse>
            <el-collapse-item title="标注点 JSON（高级）" name="hotspots">
              <p class="field-hint">数组格式，每项包含可选的 node / label / position；保存前校验 JSON。</p>
              <el-input v-model="hotspotsText" type="textarea" :rows="5" class="mono-input" spellcheck="false" />
            </el-collapse-item>
            <el-collapse-item title="Manifest JSON（高级）" name="manifest">
              <p class="field-hint">直接编辑完整显示配置；修改后可点击「应用到可视化表单」同步。</p>
              <el-input v-model="manifestText" type="textarea" :rows="14" class="mono-input" spellcheck="false" />
              <div v-if="manifestError" class="inline-error" role="alert">{{ manifestError }}</div>
              <el-button size="small" style="margin-top: 8px" @click="applyManifestText">应用到可视化表单</el-button>
            </el-collapse-item>
          </el-collapse>
          <div v-if="formError" class="inline-error" role="alert" style="margin-top: 10px">{{ formError }}</div>
        </section>
      </div>

      <aside class="editor-preview">
        <div class="preview-card">
          <div class="preview-head">
            <span>模型预览</span>
            <span class="mm-muted">{{ form.name || '未命名模型' }}</span>
          </div>
          <div class="preview-stage">
            <Asset3DViewer
              v-if="form.glb_path"
              :key="`${form.glb_path}-${form.manifest ? 'm' : 'e'}`"
              :glb-path="mediaUrl(form.glb_path)"
              :manifest="form.manifest"
              hide-toolbar
              @loaded="onViewerLoaded"
            />
            <div v-else class="preview-empty">选择或上传 GLB 后在这里预览模型。</div>
          </div>
        </div>
      </aside>
    </div>
  </div>
</template>

<style scoped>
.editor-skeleton {
  padding: 20px;
  background: var(--mm-surface);
  border: 1px solid var(--mm-border);
  border-radius: var(--mm-radius-panel);
}

.editor-layout {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 380px;
  gap: 20px;
  align-items: start;
}

.editor-main {
  display: flex;
  flex-direction: column;
  gap: 16px;
  min-width: 0;
}

.form-section {
  padding: 16px 18px;
}

.section-head {
  display: flex;
  align-items: baseline;
  gap: 10px;
  margin-bottom: 12px;
}

.section-head h2 {
  margin: 0;
  font-size: 16px;
  font-weight: 600;
}

.section-sub {
  font-size: 12px;
}

.form-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px 14px;
}

.field {
  display: flex;
  flex-direction: column;
  gap: 5px;
  min-width: 0;
}

.field-label {
  font-size: 12.5px;
  font-weight: 500;
  color: var(--mm-text-secondary);
}

.field-label em {
  color: var(--mm-danger);
  font-style: normal;
}

.field-hint {
  margin: 8px 0 0;
  font-size: 12px;
  line-height: 1.6;
  color: var(--mm-text-muted);
}

.field-hint code {
  background: var(--mm-surface-subtle);
  border-radius: 3px;
  padding: 1px 4px;
  font-family: var(--mm-font-mono);
  font-size: 11px;
}

.file-row {
  display: flex;
  gap: 8px;
  align-items: center;
  flex-wrap: wrap;
}

.mono-input :deep(textarea) {
  font-family: var(--mm-font-mono);
  font-size: 12px;
  line-height: 1.5;
}

.inline-error {
  margin-top: 8px;
  padding: 8px 10px;
  border-radius: 6px;
  border: 1px solid var(--mm-danger-border);
  background: var(--mm-danger-bg);
  color: var(--mm-danger);
  font-size: 12.5px;
  line-height: 1.55;
}

.editor-preview {
  position: sticky;
  top: 12px;
}

.preview-card {
  background: var(--mm-surface);
  border: 1px solid var(--mm-border);
  border-radius: var(--mm-radius-panel);
  overflow: hidden;
}

.preview-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  padding: 10px 12px;
  border-bottom: 1px solid var(--mm-border);
  font-size: 13px;
  font-weight: 600;
}

.preview-stage {
  height: 360px;
  background: var(--mm-canvas-bg);
  display: flex;
  flex-direction: column;
}

.preview-stage > :deep(.viewer) {
  flex: 1;
  min-height: 0;
}

.preview-empty {
  height: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
  color: var(--mm-canvas-muted);
  font-size: 13px;
  padding: 20px;
  text-align: center;
}

@media (max-width: 1180px) {
  .editor-layout {
    grid-template-columns: 1fr;
  }
  .editor-preview {
    position: static;
  }
}

@media (max-width: 760px) {
  .form-grid {
    grid-template-columns: 1fr;
  }
}
</style>
