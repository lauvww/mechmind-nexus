<script setup lang="ts">
/**
 * 3D 资源：列表、查看（通用装配查看器）、教师维护 manifest / hotspots。
 *
 * 编辑器形态：
 * - 可视化：零件清单补 label、设爆炸方向、配运动与装配顺序（AssemblyManifestEditor）
 * - 高级：JSON 直接编辑（折叠在编辑器末尾）
 * - 模型预览：选一个本地 GLB 先看效果，不需要先入库
 */
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import * as mech from '@/api/mechmind'
import { useAuthStore } from '@/stores/auth'
import { useCourseStore } from '@/stores/course'
import Asset3DViewer from '@/components/Asset3DViewer.vue'
import AssemblyManifestEditor from '@/components/AssemblyManifestEditor.vue'
import type { Asset3D, AssetCategory, Hotspot } from '@/api/types'

const auth = useAuthStore()
const store = useCourseStore()

/**
 * 只有侧边栏全局入口（``/assets``），没有课程上下文：
 * - 列表用 ``listAssets()`` 不传 course_uuid，后端返回全部已发布资产（管理员另见草稿）；
 * - 新建资产需要课程（kp 归属课程），所以 openCreate 时按需加载课程列表。
 */

const assets = ref<Asset3D[]>([])
const categories = ref<AssetCategory[]>([])
const uploadRef = ref<{ clearFiles: () => void } | null>(null)
const saving = ref(false)
/** null = 全部资产 */
const selectedCategoryId = ref<number | null>(null)
const catalogOpen = ref(false)

/** 树节点：目录（可展开）或模型（叶子）。模型叶子点一下就切换右侧查看器。 */
interface AssetTreeNode {
  id: string
  name: string
  count: number
  kind: 'category' | 'asset'
  assetId?: number
  children: AssetTreeNode[]
}

/**
 * 「目录 + 模型」的单一树。
 *
 * ``count`` 本地统计而不用后端返回值：后端统计全库（含草稿），列表对非管理员只给
 * 已发布，混用会出现"树上 8 个、展开只有 7 个"。
 */
const assetTree = computed<AssetTreeNode[]>(() => {
  const byParent = new Map<number | null, AssetCategory[]>()
  for (const row of categories.value) {
    byParent.set(row.parent_id, [...(byParent.get(row.parent_id) ?? []), row])
  }
  const byCategory = new Map<number | null, Asset3D[]>()
  for (const asset of assets.value) {
    byCategory.set(asset.category_id ?? null, [...(byCategory.get(asset.category_id ?? null) ?? []), asset])
  }

  const assetLeaves = (categoryId: number | null): AssetTreeNode[] =>
    (byCategory.get(categoryId) ?? [])
      .slice()
      .sort((a, b) => a.id - b.id)
      .map((asset) => ({
        id: `a${asset.id}`,
        name: asset.name,
        count: 0,
        kind: 'asset' as const,
        assetId: asset.id,
        children: [],
      }))

  const build = (parent: number | null): AssetTreeNode[] =>
    (byParent.get(parent) ?? [])
      .slice()
      .sort((a, b) => a.sort - b.sort || a.id - b.id)
      .map((row) => {
        const subCategories = build(row.id)
        const leaves = assetLeaves(row.id)
        const count = leaves.length + subCategories.reduce((sum, node) => sum + node.count, 0)
        return {
          id: `c${row.id}`,
          name: row.name,
          count,
          kind: 'category' as const,
          children: [...subCategories, ...leaves],
        }
      })

  const tree = build(null)
  const unclassified = assetLeaves(null)
  if (unclassified.length) {
    tree.push({
      id: 'c-未分类',
      name: '未分类',
      count: unclassified.length,
      kind: 'category',
      children: unclassified,
    })
  }
  return tree
})

/** 表单里存数值 category_id，树节点 key 是字符串 c<id>：这一层做映射。 */
const categoryKey = computed<string>({
  get: () => (form.category_id == null ? '' : `c${form.category_id}`),
  set: (key: string) => {
    const raw = String(key ?? '')
    form.category_id = raw.startsWith('c') ? Number(raw.slice(1)) : null
  },
})

/** 弹窗里的「所属目录」下拉：只有目录，不含模型。 */
const categoryOptions = computed<AssetTreeNode[]>(() => {
  const byParent = new Map<number | null, AssetCategory[]>()
  for (const row of categories.value) {
    byParent.set(row.parent_id, [...(byParent.get(row.parent_id) ?? []), row])
  }
  const build = (parent: number | null): AssetTreeNode[] =>
    (byParent.get(parent) ?? [])
      .slice()
      .sort((a, b) => a.sort - b.sort || a.id - b.id)
      .map((row) => ({
        id: `c${row.id}`,
        name: row.name,
        count: 0,
        kind: 'category' as const,
        children: build(row.id),
      }))
  return build(null)
})


/** 点目录只记录归属（新建时默认放这里）；点模型才切换查看器。 */
function onTreeNodeClick(node: AssetTreeNode): void {
  if (node.kind === 'asset' && node.assetId != null) {
    active.value = assets.value.find((item) => item.id === node.assetId) ?? null
    return
  }
  const matched = categories.value.find((row) => `c${row.id}` === node.id)
  selectedCategoryId.value = matched ? matched.id : null
}

const active = ref<Asset3D | null>(null)
const glbNodeNames = ref<string[]>([])

/**
 * glb_path 支持两种形态：本系统上传得到的 media UUID，或外部 URL。
 * 早期一律拼成 /api/media/<值>，外部地址会变成 /api/media/https://... 必然 404。
 */
function glbUrl(value: string | null | undefined): string {
  if (!value) return ''
  if (/^https?:\/\//i.test(value)) return value
  if (/^(blob:|data:)/i.test(value)) return value
  if (value.startsWith('/')) return value
  return `/api/media/${value}`
}

const dialog = ref(false)
const editingId = ref<number | null>(null)
/** hotspots 的编辑草稿：输入过程中不解析，保存时校验；非法 JSON 直接拦下 */
const hotspotsText = ref('[]')
const form = reactive({
  name: '',
  category_id: null as number | null,
  course_uuid: '',
  glb_path: '',
  kp_id: null as number | null,
  status: 'draft',
  manifest: {} as Record<string, unknown>,
  hotspots: [] as Hotspot[],
})

const points = computed(() => store.current?.knowledge_points ?? [])
// 只列当前教师能编辑的课程；全局资源（不选课程）也是合法归属。
const courseOptions = computed(() => store.courses.filter((course) => auth.canEditCourse(course)))

// ---------------------------------------------------------------------------
// 模型预览（不入库）
// ---------------------------------------------------------------------------
const previewUrl = ref('')
const previewManifest = ref<Record<string, unknown>>({})
const previewName = ref('')
const previewDialog = ref(false)
/** el-upload 的 limit=1 会缓存上次选择的文件，关闭预览后必须清空才能选下一个 */
const previewUpload = ref<{ clearFiles: () => void } | null>(null)

function onPreviewFile(uploadFile: { raw?: File }): void {
  const file = uploadFile.raw
  if (!file) return
  if (previewUrl.value.startsWith('blob:')) URL.revokeObjectURL(previewUrl.value)
  previewUrl.value = URL.createObjectURL(file)
  previewName.value = file.name
  previewManifest.value = {}
  previewDialog.value = true
}

function onPreviewManifest(uploadFile: { raw?: File }): void {
  const file = uploadFile.raw
  if (!file) return
  const reader = new FileReader()
  reader.onload = () => {
    try {
      const parsed = JSON.parse(String(reader.result)) as unknown
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
        ElMessage.error('manifest 必须是 JSON 对象')
        return
      }
      previewManifest.value = parsed as Record<string, unknown>
      ElMessage.success('已加载 manifest')
    } catch (error) {
      ElMessage.error(`manifest 解析失败：${(error as Error).message}`)
    }
  }
  reader.readAsText(file)
}

function closePreview(): void {
  previewDialog.value = false
  if (previewUrl.value.startsWith('blob:')) URL.revokeObjectURL(previewUrl.value)
  previewUrl.value = ''
  previewManifest.value = {}
  previewUpload.value?.clearFiles()
}

// ---------------------------------------------------------------------------
// 资源列表
// ---------------------------------------------------------------------------

onMounted(refresh)

const uploadingGlb = ref(false)
const convertRef = ref<{ clearFiles: () => void } | null>(null)

const convertingCad = ref(false)

/** 上传 STEP/IGES/STL，由服务端转成 GLB，并回填模型地址与显示配置。 */
async function convertCad(uploadFile: { raw?: File }): Promise<void> {
  const file = uploadFile.raw
  if (!file) return
  convertingCad.value = true
  try {
    const result = await mech.convertCad(file, form.name || file.name.replace(/\.[^.]+$/, ''))
    form.glb_path = result.media.media_uuid
    if (!form.name) form.name = result.suggested_name
    form.manifest = result.manifest as Record<string, unknown>
    const { parts, triangles, elapsed } = result.stats
    ElMessage.success(
      `已转换：${parts} 个零件 / ${triangles.toLocaleString()} 三角面 / ${elapsed.toFixed(1)}s`,
    )
    for (const warning of result.stats.warnings) ElMessage.warning(warning)
  } catch (error) {
    ElMessage.error(`转换失败：${(error as Error).message}`)
  } finally {
    convertingCad.value = false
  }
  convertRef.value?.clearFiles()
}

async function uploadGlb(uploadFile: { raw?: File }): Promise<void> {
  const file = uploadFile.raw
  if (!file) return
  uploadingGlb.value = true
  try {
    const media = await mech.uploadMedia(file)
    form.glb_path = media.media_uuid
    ElMessage.success('模型已上传')
  } catch (error) {
    ElMessage.error(`上传失败：${(error as Error).message}`)
  } finally {
    uploadingGlb.value = false
  }
  uploadRef.value?.clearFiles()
}

async function refresh(): Promise<void> {
  const currentId = active.value?.id
  // 教师/管理员带上草稿：新建的资产默认是 draft，不带草稿会"建完就消失"
  const [assetRows, categoryRows] = await Promise.all([
    mech.listAssets(undefined, auth.isTeacher),
    mech.listAssetCategories(),
  ])
  if (auth.isTeacher && !store.courses.length) await store.loadCourses()
  assets.value = assetRows
  categories.value = categoryRows
  // 保存后要用新对象替换 active：否则页面还渲染旧 manifest，看不到刚改的 label
  if (currentId != null) {
    active.value = assets.value.find((item) => item.id === currentId) ?? assets.value[0] ?? null
  } else if (assets.value.length) {
    active.value = assets.value[0]
  } else {
    active.value = null
  }
}

async function openCreate(): Promise<void> {
  // 全局页没有课程上下文，知识点下拉需要 store.current；
  // 取第一门课程作为默认归属，避免下拉空着让用户没法选 kp。
  if (!store.current) {
    try {
      await store.loadCourses()
      const first = store.courses[0]
      if (first) await store.loadCourse(first.course_uuid)
    } catch {
      // 拉不到课程就让它空着：kp_id 非必填，保存时后端允许 course_uuid 为空
    }
  }
  editingId.value = null
  form.name = ''
  form.category_id = selectedCategoryId.value
  form.course_uuid = auth.canEditCourse(store.current?.course ?? null)
    ? store.current!.course.course_uuid
    : (courseOptions.value[0]?.course_uuid ?? '')
  if (form.course_uuid) await store.loadCourse(form.course_uuid)
  form.glb_path = ''
  form.kp_id = null
  form.status = 'draft'
  form.manifest = {
    model_id: '',
    nodes: {},
    motions: [],
    explode: { mode: 'radial', distance: 0.55 },
    assembly_steps: [],
  }
  form.hotspots = []
  hotspotsText.value = '[]'
  glbNodeNames.value = []
  dialog.value = true
}

function openEdit(asset: Asset3D): void {
  editingId.value = asset.id
  form.name = asset.name
  form.category_id = asset.category_id
  form.course_uuid = asset.course_uuid ?? ''
  form.glb_path = asset.glb_path
  form.kp_id = asset.kp_id
  form.status = asset.status
  form.manifest = JSON.parse(JSON.stringify(asset.manifest ?? {})) as Record<string, unknown>
  form.hotspots = JSON.parse(JSON.stringify(asset.hotspots ?? [])) as Array<Record<string, unknown>>
  hotspotsText.value = JSON.stringify(form.hotspots, null, 2)
  // 不清 glbNodeNames：编辑的就是当前已加载的模型，节点名要留给编辑器的下拉
  dialog.value = true
}

/** 从刚加载的模型里拿到真实节点名（顶层零件），供编辑器下拉使用 */
function onViewerLoaded(parts: string[]): void {
  glbNodeNames.value = parts
}

function startEditActive(): void {
  if (!active.value) return
  openEdit(active.value)
}

async function save(): Promise<void> {
  if (!form.name.trim()) {
    ElMessage.warning('请填写名称')
    return
  }
  if (!form.manifest || typeof form.manifest !== 'object' || Array.isArray(form.manifest)) {
    ElMessage.error('manifest 必须是 JSON 对象')
    return
  }
  let hotspots: Array<Record<string, unknown>>
  try {
    const parsed: unknown = JSON.parse(hotspotsText.value.trim() || '[]')
    if (!Array.isArray(parsed)) throw new Error('不是数组')
    hotspots = parsed as Array<Record<string, unknown>>
  } catch {
    ElMessage.error('hotspots 不是合法的 JSON 数组，请修正后再保存')
    return
  }
  form.hotspots = hotspots

  saving.value = true
  try {
    if (editingId.value) {
      await mech.updateAsset(editingId.value, {
        name: form.name,
        category_id: form.category_id,
        glb_path: form.glb_path,
        kp_id: form.kp_id,
        status: form.status,
        manifest: form.manifest,
        hotspots: form.hotspots,
      })
    } else {
      await mech.createAsset({
        course_uuid: form.course_uuid,
        name: form.name,
        category_id: form.category_id,
        glb_path: form.glb_path,
        kp_id: form.kp_id,
        status: form.status,
        manifest: form.manifest,
        hotspots: form.hotspots,
      })
    }
    ElMessage.success('已保存')
    dialog.value = false
    await refresh()
  } catch {
    // 失败原因由 http 拦截器统一提示；这里只结束按钮 loading。
  } finally {
    saving.value = false
  }
}

async function remove(asset: Asset3D): Promise<void> {
  try {
    await ElMessageBox.confirm(`删除 3D 资源「${asset.name}」？`, '确认删除', { type: 'warning' })
  } catch {
    return
  }
  try {
    await mech.deleteAsset(asset.id)
    if (active.value?.id === asset.id) active.value = null
    ElMessage.success('已删除')
    await refresh()
  } catch {
    // 失败原因由 http 拦截器统一提示。
  }
}

// 切换资源时清空热点名与节点缓存，避免上一个模型的节点名挂到新模型下
watch(
  () => active.value?.id,
  () => {
    glbNodeNames.value = []
  },
)
</script>

<template>
  <div class="mm-page">
    <div class="layout">
      <div class="viewer-wrap">
        <template v-if="active">
          <Asset3DViewer
            :glb-path="glbUrl(active.glb_path)"
            :manifest="active.manifest"
            :hotspots="active.hotspots"
            :title="active.name"
            @loaded="onViewerLoaded"
          >
            <template #actions>
              <el-button size="small" :type="catalogOpen ? 'primary' : ''" @click="catalogOpen = !catalogOpen">
                模型目录
              </el-button>
              <el-upload
                v-if="auth.isTeacher"
                ref="previewUpload"
                :auto-upload="false"
                :limit="1"
                accept=".glb"
                :show-file-list="false"
                :on-change="onPreviewFile"
              >
                <el-button size="small" title="预览本机模型文件，不写入资源库">预览本地模型</el-button>
              </el-upload>
              <el-button v-if="auth.isTeacher" size="small" type="primary" @click="openCreate()">
                新增三维模型
              </el-button>
              <el-button v-if="active.can_edit" size="small" @click="startEditActive">编辑配置</el-button>
              <el-button v-if="active.can_edit" size="small" type="danger" plain @click="remove(active)">
                删除
              </el-button>
            </template>
            <template #panel-left>
              <aside v-if="catalogOpen" class="side-panel left">
                <div class="side-head">
                  <span>模型目录</span>
                  <el-button text size="small" @click="catalogOpen = false">收起</el-button>
                </div>
                <div class="side-body">
                  <el-tree
                    :data="assetTree"
                    node-key="id"
                    :props="{ label: 'name', children: 'children' }"
                    default-expand-all
                    highlight-current
                    :expand-on-click-node="false"
                    :current-node-key="active ? `a${active.id}` : undefined"
                    @node-click="onTreeNodeClick"
                  >
                    <template #default="{ data }">
                      <span
                        class="tree-row"
                        :class="{
                          'tree-leaf': data.kind === 'asset',
                          'tree-leaf-active': data.kind === 'asset' && active?.id === data.assetId,
                        }"
                      >
                        <span class="tree-label">{{ data.name }}</span>
                        <span v-if="data.kind === 'category'" class="mm-muted cat-count">{{ data.count }}</span>
                      </span>
                    </template>
                  </el-tree>
                </div>
              </aside>
            </template>
          </Asset3DViewer>
        </template>
        <div v-else class="empty-actions">
          <el-empty description="选择一个三维模型查看" :image-size="80" />
          <div class="empty-buttons">
            <el-button size="small" :type="catalogOpen ? 'primary' : ''" @click="catalogOpen = !catalogOpen">
                模型目录
              </el-button>
            <el-upload
              v-if="auth.isTeacher"
              :auto-upload="false"
              :limit="1"
              accept=".glb"
              :show-file-list="false"
              :on-change="onPreviewFile"
            >
              <el-button size="small">预览本地模型</el-button>
            </el-upload>
            <el-button v-if="auth.isTeacher" size="small" type="primary" @click="openCreate()">
              新增三维模型
            </el-button>
          </div>
        </div>
      </div>
    </div>

    <el-dialog
      v-model="dialog"
      class="asset-editor-dialog"
      :title="editingId ? '编辑三维模型' : '新增三维模型'"
      width="760px"
      top="6vh"
    >
      <el-form label-position="top" class="editor-form">
        <div class="row2">
          <el-form-item label="名称" required>
            <el-input v-model="form.name" maxlength="255" />
          </el-form-item>
          <el-form-item label="所属目录">
            <el-tree-select
              v-model="categoryKey"
              :data="categoryOptions"
              node-key="id"
              :props="{ label: 'name', children: 'children' }"
              check-strictly
              clearable
              default-expand-all
              placeholder="未分类"
              style="width: 100%"
            />
          </el-form-item>
          <el-form-item label="所属课程">
            <el-select
              v-model="form.course_uuid"
              clearable
              placeholder="不关联课程（全局资源）"
              style="width: 100%"
              :disabled="Boolean(editingId)"
              @change="async (value: string) => { form.kp_id = null; if (value) await store.loadCourse(value) }"
            >
              <el-option
                v-for="course in courseOptions"
                :key="course.course_uuid"
                :label="course.name"
                :value="course.course_uuid"
              />
            </el-select>
          </el-form-item>
          <el-form-item label="关联知识点">
            <el-select v-model="form.kp_id" clearable placeholder="可选" style="width: 100%">
              <el-option
                v-for="point in points"
                :key="point.id"
                :label="point.code === 'ROOT' ? '课程总览' : `${point.code} ${point.title}`"
                :value="point.id"
              />
            </el-select>
          </el-form-item>
          <el-form-item label="状态">
            <el-select v-model="form.status" style="width: 100%">
              <el-option label="草稿" value="draft" />
              <el-option label="已发布" value="published" />
              <el-option label="已归档" value="archived" />
            </el-select>
          </el-form-item>
        </div>
        <el-form-item label="模型文件">
          <div class="glb-row">
            <el-input
              v-model="form.glb_path"
              placeholder="填写外部模型地址，或直接上传文件"
            />
            <el-upload
              :auto-upload="false"
              :limit="1"
              accept=".glb"
              :show-file-list="false"
              ref="uploadRef"
              :on-change="uploadGlb"
            >
              <el-button :loading="uploadingGlb">上传 GLB</el-button>
            </el-upload>
            <el-upload
              :auto-upload="false"
              :limit="1"
              accept=".step,.stp,.iges,.igs,.stl"
              :show-file-list="false"
              ref="convertRef"
              :on-change="convertCad"
            >
              <el-button :loading="convertingCad" title="上传 STEP/IGES/STL，服务端转成 GLB">
                上传 CAD 转换
              </el-button>
            </el-upload>
          </div>
          <div class="mm-muted tip">
            可直接上传 GLB，或上传 STEP/STP/IGES/STL 由服务器转换（自动生成显示配置，转换后可继续调整）。
          </div>
        </el-form-item>
        <el-form-item label="显示配置">
          <AssemblyManifestEditor v-model="form.manifest" :node-names="glbNodeNames" />
        </el-form-item>
        <el-form-item label="标注点（高级）">
          <el-input v-model="hotspotsText" type="textarea" :rows="3" class="mono-input" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialog = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="save">保存</el-button>
      </template>
    </el-dialog>

    <el-dialog
      v-model="previewDialog"
      :title="`模型预览：${previewName || '本地模型'}`"
      width="1080px"
      @closed="closePreview"
    >
      <div class="preview-head">
        <el-upload
          :auto-upload="false"
          :limit="1"
          accept=".json"
          :show-file-list="false"
          :on-change="onPreviewManifest"
        >
          <el-button size="small">载入显示配置</el-button>
        </el-upload>
        <span class="mm-muted small">本地预览不会保存；显示配置可选。</span>
      </div>
      <Asset3DViewer
        v-if="previewUrl"
        :glb-path="previewUrl"
        :manifest="previewManifest"
        :height="520"
      />
    </el-dialog>
  
  </div>

</template>

<style scoped>
.editor-form :deep(.el-form-item) {
  margin-bottom: 10px;
}

.editor-form :deep(.el-form-item__label) {
  padding-bottom: 2px;
  line-height: 18px;
  font-size: 12px;
}

.editor-form .tip {
  margin-top: 2px;
  font-size: 11px;
  line-height: 16px;
}

.layout {
  display: block;
}

.viewer-wrap {
  display: flex;
  flex-direction: column;
  gap: 12px;
  /* 填满可视区：顶栏 56 + 页面上下 padding 20/40 + 卡片边框 */
  height: calc(100vh - 120px);
  min-height: 420px;
}

.empty-actions {
  display: flex;
  flex-direction: column;
  align-items: center;
}

.empty-buttons {
  display: flex;
  gap: 8px;
  align-items: center;
}

/* 模型目录浮层里的节点行 */
.tree-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  width: 100%;
  padding-right: 6px;
  font-size: 13px;
}

.tree-leaf .tree-label {
  color: #303133;
}

.tree-leaf-active .tree-label {
  color: var(--mm-primary);
  font-weight: 500;
}

.cat-count {
  font-size: 11px;
}

.row2 {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px 14px;
}

.glb-row {
  display: flex;
  gap: 8px;
  width: 100%;
}

.preview-head {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 10px;
}

.tip {
  font-size: 12px;
  margin-top: 4px;
}

.mono-input :deep(input) {
  font-family: var(--mm-mono, monospace);
  font-size: 12px;
}
</style>
