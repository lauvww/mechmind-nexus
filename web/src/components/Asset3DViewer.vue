<script setup lang="ts">
/**
 * 通用三维装配查看器。
 *
 * 能力（任何 GLB 都可用，不针对齿轮写死）：
 * - 零件清单：从 scene graph 自动抽取顶层零件（只列顶层，不展开内部网格）；点节点 emissive 高亮
 * - 爆炸视图：radial / axis / custom，滑块 0..1，归零精确还原 position
 * - 运动播放：manifest motions（rotate / fixed + 公转补偿）
 * - 装配演示：按 assembly_steps 逐件回位
 * - 视角预设（恒按归一化显示）
 *
 * 性能：Three.js 由调用方动态 import 本组件；内核只有一个 rAF 循环；
 * 切换模型时 geometry/material/texture 全部 dispose。
 */
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { ElMessage } from 'element-plus'
import type { Hotspot, TeachingViewConfig } from '@/api/types'
import {
  parseManifest,
  ManifestError,
  type AssemblyManifest,
} from '@/three/assemblyModel'
import type { AssemblyViewer, ViewPreset } from '@/three/assemblyViewer'
const props = defineProps<{
  /** GLB 地址；留空显示占位几何体 */
  glbPath: string
  /** manifest：对象、JSON 字符串或 null（字段可选，容错解析） */
  manifest?: Record<string, unknown> | string | null
  hotspots?: Hotspot[]
  /** 组件高度（px） */
  height?: number
  /** 标题（资产名）。留空则不渲染标题栏——标题栏与工具区共用一个卡片，
   *  避免"查看器 + 下面一条名称栏"两个块叠在一起。 */
  title?: string
  /** 实验工作区：由外部实验运行时控制运动，隐藏内置的播放/装配运动条 */
  externalMotion?: boolean
  /** 教学观察模式配置（可选）；不传即普通查看模式。不写回 Manifest。 */
  teaching?: TeachingViewConfig | null
  /** 工程工作区模式：隐藏内置左右浮层，由外部停靠区承载模型目录/零件与教学信息。 */
  hidePanels?: boolean
  /** 小尺寸预览：隐藏顶部工具栏，只保留画布与视图快捷按钮。 */
  hideToolbar?: boolean
}>()

const emit = defineEmits<{
  (e: 'loaded', parts: string[]): void
  (e: 'selection-change', name: string | null): void
  (e: 'parts-change', rows: PartRow[]): void
}>()

const container = ref<HTMLDivElement | null>(null)
const partsOpen = ref(false)
const rootEl = ref<HTMLDivElement | null>(null)
const viewer = shallowRef<AssemblyViewer | null>(null)

const status = ref<'loading' | 'ready' | 'placeholder' | 'error'>('loading')
const message = ref('')
const messageKind = ref<'info' | 'warn' | 'error'>('info')
const manifestError = ref('')

const parts = ref<string[]>([])
type PartRow = { name: string; label: string; isGroup?: boolean; children?: PartRow[] }
/** 零件树：manifest.groups 里的零件挂在同一父级下，其余保持平铺 */
const partRows = computed<PartRow[]>(() => {
  const groups = parsedManifest.value?.groups ?? {}
  const existing = new Set(parts.value)
  const grouped = new Set<string>()
  const rows: PartRow[] = []
  for (const [groupName, members] of Object.entries(groups)) {
    const children = members
      .filter((name) => existing.has(name))
      .map((name) => {
        grouped.add(name)
        return { name, label: nodeIndex.value.get(name) || name }
      })
    if (children.length) {
      rows.push({ name: `group:${groupName}`, label: groupName, isGroup: true, children })
    }
  }
  for (const name of parts.value) {
    if (!grouped.has(name)) rows.push({ name, label: nodeIndex.value.get(name) || name })
  }
  return rows
})
const activeNode = ref('')
watch(activeNode, (name) => emit('selection-change', name || null))
/** 画布上点中零件时的小气泡（相对画布左上角） */
const pickBubble = ref<{ name: string; label: string; x: number; y: number } | null>(null)
let pickTimer: number | undefined

function showPick(payload: { name: string; label: string; x: number; y: number } | null): void {
  if (pickTimer) window.clearTimeout(pickTimer)
  if (!payload) {
    pickBubble.value = null
    activeNode.value = ''
    return
  }
  pickBubble.value = payload
  activeNode.value = payload.name
  // 4 秒后自动收起：气泡是"点一下看看这是什么"，不该常驻挡住模型
  pickTimer = window.setTimeout(() => {
    pickBubble.value = null
  }, 4000)
}

const explode = ref(0)
const playing = ref(false)
const assemblyDone = ref(0)
const assemblyTotal = ref(0)

/** 剖切：'' = 关闭；x/y/z = 用哪个基准面切 */
const sectionAxis = ref<'' | 'x' | 'y' | 'z'>('')
const sectionOffset = ref(0.5)
const sectionFlip = ref(false)
/** 三个基准面常显（默认隐藏，剖切时当前那张总会显示） */
const showDatum = ref(false)

const parsedManifest = ref<AssemblyManifest | null>(null)
/** 运动速度倍率（教学观察演示用） */
const motionSpeed = ref(1)
const hasMotion = computed(() => {
  const manifest = parsedManifest.value
  return Boolean(manifest && ((manifest.motions?.length ?? 0) > 0 || manifest.kinematics))
})

/** 教学面板中的重点零件列表（含显示名与说明） */
const teachingFocusList = computed<Array<{ name: string; label: string; note: string }>>(() => {
  if (!props.teaching) return []
  const labels = nodeIndex.value
  return (props.teaching.focusNodes ?? [])
    .filter((name) => typeof name === 'string' && name)
    .map((name) => ({
      name,
      label: labels.get(name) || name,
      note: props.teaching?.nodeNotes?.[name] ?? '',
    }))
})
const activeNodeLabel = computed(() => {
  const name = activeNode.value
  if (!name) return ''
  return nodeIndex.value.get(name) || name
})
const teachingActiveNote = computed(() => {
  const name = activeNode.value
  if (!name || !props.teaching) return ''
  return props.teaching.nodeNotes?.[name] ?? ''
})
function isFocusNode(name: string): boolean {
  if (!name) return false
  return (props.teaching?.focusNodes ?? []).includes(name)
}

/** 传了 height 就用固定像素（预览弹窗）；否则填满父容器（列表页让画布尽量大）。 */
const viewerHeight = computed(() => (props.height ? `${props.height}px` : '100%'))
const hasAssembly = computed(() => assemblyTotal.value > 0)
/** 装配演示走完（零件已全部回位）后「下一步」不再响应，避免空点 */
const assemblyFinished = computed(() => assemblyTotal.value > 0 && assemblyDone.value >= assemblyTotal.value)
/**
 * 参数化机构的当前驱动角（度）；非参数化资产为空串。
 *
 * 用 ref + 轮询而不是 computed：驱动角来自 three.js 内部的 motionTime，
 * 不是响应式状态，computed 不会因为它变化而重算。
 */
const driverAngleDeg = ref<number | null>(null)
const driverAngleText = computed(() =>
  driverAngleDeg.value == null ? '' : `${driverAngleDeg.value.toFixed(1)}°`,
)
let driverAngleTimer = 0
const nodeIndex = computed(() => {
  const map = new Map<string, string>()
  for (const [name, info] of Object.entries(parsedManifest.value?.nodes ?? {})) {
    if (info.label) map.set(name, info.label)
  }
  return map
})

watch(
  partRows,
  (rows) => emit('parts-change', rows),
  { immediate: true, deep: true },
)

let loadSeq = 0

function setStatus(text: string, kind: 'info' | 'warn' | 'error' = 'info'): void {
  if (!text) {
    message.value = ''
    return
  }
  message.value = text
  messageKind.value = kind
  if (kind === 'warn') ElMessage.warning(text)
}

let viewerPromise: Promise<AssemblyViewer | null> | null = null
let componentDisposed = false

async function ensureViewer(): Promise<AssemblyViewer | null> {
  if (viewer.value) return viewer.value
  if (!container.value) return null
  // 并发 load（glbPath watcher + manifest watcher / 快速切资产）只能创建一个 Viewer；
  // 否则会建出两个 canvas 和两个 WebGL context，前一个永远不释放。
  if (!viewerPromise) {
    viewerPromise = (async () => {
      try {
        const module = await import('@/three/assemblyViewer')
        if (componentDisposed || !container.value) return null
        const instance = new module.AssemblyViewer(container.value, {
          background: 0x192630,
          onStatus: (text, kind) => setStatus(text, kind),
          onSelection: (name) => {
            activeNode.value = name
          },
          onPick: showPick,
        })
        viewer.value = instance
        return instance
      } catch (error) {
        console.error('创建模型查看器失败', error)
        status.value = 'error'
        message.value = '当前设备暂时无法显示三维内容；模型目录、教学说明与相关章节仍可查看。'
        messageKind.value = 'error'
        return null
      } finally {
        viewerPromise = null
      }
    })()
  }
  return viewerPromise
}

function readManifest(): AssemblyManifest | null {
  manifestError.value = ''
  try {
    return parseManifest(props.manifest ?? null)
  } catch (error) {
    const reason = error instanceof ManifestError ? error.message : String(error)
    manifestError.value = reason
    return null
  }
}

async function load(): Promise<void> {
  // 换模型不收起零件面板：用户要连续对比多个模型，清单跟随当前资产即可。
  const request = ++loadSeq
  const manifest = readManifest()
  parsedManifest.value = manifest
  explode.value = 0
  playing.value = false
  motionSpeed.value = 1
  activeNode.value = ''
  pickBubble.value = null
  assemblyDone.value = 0
  assemblyTotal.value = 0

  // 没有 GLB 时：若 manifest 带 primitive（参数化图元）则程序化生成几何，
  // 否则才退化成占位示意——后者省一次 canvas/context 初始化
  if (!props.glbPath) {
    if (!manifest?.primitive) {
      viewer.value?.dispose()
      viewer.value = null
      status.value = 'placeholder'
      loadedGlbPath = ''
      message.value = '该模型暂未上传，当前显示示意几何体'
      parts.value = []
      emit('loaded', [])
      return
    }
    const instance = await ensureViewer()
    if (request !== loadSeq) return
    if (!instance) {
      status.value = 'error'
      return
    }
    status.value = 'loading'
    message.value = '正在加载模型…'
    try {
      instance.loadPrimitive(manifest)
      if (request !== loadSeq) return
      loadedGlbPath = props.glbPath
      parts.value = instance.partList()
      assemblyTotal.value = instance.assemblyProgress().total
      syncSection()
      status.value = 'ready'
      message.value = manifestError.value
      emit('loaded', instance.allNodeNames())
      applyTeaching()
    } catch (error) {
      if (request !== loadSeq) return
      console.error('参数化模型加载失败', error)
      status.value = 'error'
      message.value = `模型加载失败：${(error as Error).message || '请稍后重试'}`
      messageKind.value = 'error'
      loadedGlbPath = ''
      parts.value = []
      assemblyTotal.value = 0
      activeNode.value = ''
      emit('loaded', [])
    }
    return
  }

  const instance = await ensureViewer()
  if (request !== loadSeq) return
  if (!instance) {
    status.value = 'error'
    return
  }
  status.value = 'loading'
  message.value = '正在加载模型…'
  try {
    await instance.load(props.glbPath, manifest)
    if (request !== loadSeq) return
    loadedGlbPath = props.glbPath
    parts.value = instance.partList()
    assemblyTotal.value = instance.assemblyProgress().total
    status.value = 'ready'
    message.value = manifestError.value
    if (manifestError.value) {
      messageKind.value = 'warn'
      ElMessage.warning(manifestError.value)
    }
    emit('loaded', instance.allNodeNames())
    applyTeaching()
  } catch (error) {
    if (request !== loadSeq) return
    console.error('模型加载失败', error)
    status.value = 'error'
    loadedGlbPath = ''
    message.value = `模型加载失败：${(error as Error).message || '请稍后重试'}`
    messageKind.value = 'error'
    parts.value = []
    assemblyTotal.value = 0
    activeNode.value = ''
    pickBubble.value = null
    emit('loaded', [])
  }
}

function onRowClick(row: { name: string; isGroup?: boolean }): void {
  if (row.isGroup) return
  selectNode(row.name)
}

function selectNode(name: string): void {
  const instance = viewer.value
  if (!instance) return
  instance.highlight(name)
  activeNode.value = name
}

/** 教学观察：应用重点节点多高亮与默认视角；普通模式不触碰原始材质/Transform。 */
function applyTeaching(): void {
  const config = props.teaching
  const instance = viewer.value
  if (!config || !instance || status.value !== 'ready') return
  pickBubble.value = null
  if (config.defaultView) instance.setView(config.defaultView, false)
  const focus = (config.focusNodes ?? []).filter((name) => typeof name === 'string' && name)
  if (focus.length) {
    const lit = instance.highlightMany(focus)
    activeNode.value = lit[0] ?? ''
  } else {
    instance.highlightMany([])
    activeNode.value = ''
  }
}

function clearTeachingHighlight(): void {
  if (pickTimer) window.clearTimeout(pickTimer)
  pickBubble.value = null
  viewer.value?.highlightMany([])
  activeNode.value = ''
}

function restoreTeachingFocus(): void {
  if (!props.teaching) return
  const instance = viewer.value
  if (!instance) return
  const focus = (props.teaching.focusNodes ?? []).filter((name) => typeof name === 'string' && name)
  if (!focus.length) return
  pickBubble.value = null
  const lit = instance.highlightMany(focus)
  activeNode.value = lit[0] ?? ''
}

function selectTeachingNode(name: string): void {
  const instance = viewer.value
  if (!instance) return
  if (pickTimer) window.clearTimeout(pickTimer)
  pickBubble.value = null
  instance.highlight(name)
  activeNode.value = name
}

function onMotionSpeed(value: string | number | boolean | undefined): void {
  const speed = Number(value)
  if (!Number.isFinite(speed) || speed <= 0) return
  motionSpeed.value = speed
  viewer.value?.setMotionSpeed(speed)
}

function resetMotion(): void {
  playing.value = false
  viewer.value?.resetMotions()
  driverAngleDeg.value = 0
}

function onHotspot(spot: Hotspot): void {
  if (!spot.node) return
  // GLB 里是否存在该节点由内核判定；不存在时它自己会 emit「未找到节点」
  viewer.value?.highlight(spot.node)
}

function setExplode(value: number | number[]): void {
  const next = Array.isArray(value) ? value[0] : value
  explode.value = next
  viewer.value?.setExplode(next)
}

function togglePlay(): void {
  const instance = viewer.value
  if (!instance) return
  // 运动来源有两种：manifest.motions（GLB 资产的固定转速）与
  // manifest.kinematics（参数化图元资产的几何约束求解）。两者有其一即可播放。
  if (!parsedManifest.value?.motions?.length && !parsedManifest.value?.kinematics) {
    ElMessage.info('该模型暂未配置运动演示')
    return
  }
  playing.value = !playing.value
  instance.setPlaying(playing.value)
}

function setView(preset: ViewPreset): void {
  viewer.value?.setView(preset)
}

/** 视角下拉是"即时动作"：选完立刻执行，不保留选中态。 */
function onViewSelect(value: string): void {
  if (value === 'reset') {
    resetView()
    return
  }
  setView(value as 'front' | 'side' | 'top' | 'iso')
}

function resetView(): void {
  viewer.value?.resetView()
}

function onSectionAxis(value: string | number | boolean | undefined): void {
  sectionAxis.value = String(value ?? '') as '' | 'x' | 'y' | 'z'
  viewer.value?.setSectionAxis(sectionAxis.value || null)
}

function onSectionOffset(value: number | number[]): void {
  sectionOffset.value = Array.isArray(value) ? value[0] : value
  viewer.value?.setSectionOffset(sectionOffset.value)
}

function toggleSectionFlip(): void {
  sectionFlip.value = !sectionFlip.value
  viewer.value?.setSectionFlip(sectionFlip.value)
}

function onShowDatum(value: boolean | string | number): void {
  showDatum.value = Boolean(value)
  viewer.value?.setDatumPlanesVisible(showDatum.value)
}

/** 换模型后剖切由 Viewer 复位，界面跟着同步，避免滑块停在上一件的数值上 */
function syncSection(): void {
  const state = viewer.value?.sectionState()
  sectionAxis.value = state?.axis ?? ''
  sectionOffset.value = state?.offset ?? 0.5
  sectionFlip.value = state?.flip ?? false
}

function startAssembly(): void {
  const instance = viewer.value
  if (!instance) return
  if (!instance.assemblyProgress().total) {
    ElMessage.info('该模型暂未配置装配演示')
    return
  }
  instance.startAssembly()
  explode.value = 1
  assemblyDone.value = 0
  assemblyTotal.value = instance.assemblyProgress().total
}

function nextAssembly(): void {
  const instance = viewer.value
  if (!instance) return
  const result = instance.nextAssemblyStep()
  if (!result) {
    const progress = instance.assemblyProgress()
    assemblyDone.value = progress.done
    if (progress.done >= progress.total) ElMessage.success('装配演示完成')
    return
  }
  assemblyDone.value = instance.assemblyProgress().done
  activeNode.value = result.node
}

/** 供外部（如 Assets3DView 的"预览"按钮）调用：返回当前快照，验收也用。 */
function snapshot() {
  return viewer.value?.snapshot() ?? null
}

function homeSnapshot() {
  return viewer.value?.homeSnapshot() ?? []
}

function highlightNode(name: string | null): void {
  viewer.value?.highlight(name)
}

/** GPU 资源计数（验收用）：切换模型后应回落，不随次数线性增长。 */
function memoryInfo() {
  return viewer.value?.memoryInfo() ?? null
}

/** 参数化机构各关节的当前世界坐标（验收运动学用）。 */
function joints() {
  return viewer.value?.jointWorldPositions() ?? {}
}

/** 实验运行时：按新 manifest 热更新几何（primitive 原地重建或 GLB 四杆顶点重映射）。 */
function rebuildModelManifest(nextManifest: Record<string, unknown>): boolean {
  const instance = viewer.value
  if (!instance) return false
  try {
    const parsed = parseManifest(nextManifest)
    if (status.value !== 'ready') return false
    if (parsed.primitive) {
      manifestError.value = ''
      parsedManifest.value = parsed
      instance.updatePrimitive(parsed)
      parts.value = instance.partList()
      assemblyTotal.value = instance.assemblyProgress().total
      assemblyDone.value = 0
      explode.value = 0
      playing.value = false
      activeNode.value = ''
      pickBubble.value = null
      status.value = 'ready'
      message.value = ''
      syncSection()
      emit('loaded', instance.allNodeNames())
      return true
    }
    if (parsed.geometry) {
      manifestError.value = ''
      parsedManifest.value = parsed
      instance.updateManifest(parsed)
      parts.value = instance.partList()
      assemblyTotal.value = instance.assemblyProgress().total
      assemblyDone.value = 0
      explode.value = 0
      playing.value = false
      activeNode.value = ''
      pickBubble.value = null
      syncSection()
      emit('loaded', instance.allNodeNames())
      return true
    }
    throw new Error('manifest 既没有 primitive 也没有 geometry，无法热更新几何')
  } catch (error) {
    console.error('模型几何重建失败', error)
    message.value = `模型几何重建失败：${(error as Error).message}`
    messageKind.value = 'error'
    return false
  }
}

/** 兼容旧调用名：参数化图元重建。 */
function rebuildPrimitiveManifest(nextManifest: Record<string, unknown>): boolean {
  return rebuildModelManifest(nextManifest)
}

function getViewer() {
  return viewer.value
}

function getParsedManifest() {
  return parsedManifest.value
}

// 零件面板收起后不再保留高亮：面板都关了还亮着一个零件，看不出是"选中"还是"残留"
watch(partsOpen, (open) => {
  if (open) return
  if (props.teaching) return
  viewer.value?.highlight(null)
  activeNode.value = ''
})

/** 适配模型：只重新取景当前方向，不改爆炸/剖切参数。 */
function fitModel(): void {
  viewer.value?.resetView()
}

/** 恢复全部设置：视角、爆炸、剖切、基准面、播放与选中一起复位。 */
function resetAllSettings(): void {
  playing.value = false
  viewer.value?.setPlaying(false)
  viewer.value?.resetMotions()
  setExplode(0)
  onSectionAxis('')
  sectionAxis.value = ''
  sectionOffset.value = 0.5
  sectionFlip.value = false
  sectionAxis.value = ''
  viewer.value?.setSectionOffset(0.5)
  viewer.value?.setSectionFlip(false)
  showDatum.value = false
  viewer.value?.setDatumPlanesVisible(false)
  pickBubble.value = null
  activeNode.value = ''
  viewer.value?.highlightMany([])
  viewer.value?.resetView()
}

defineExpose({
  parts,
  partRows,
  activeNode,
  selectNode,
  clearTeachingHighlight,
  restoreTeachingFocus,
  partsOpen,
  playing,
  hasMotion,
  hasAssembly,
  assemblyDone,
  assemblyTotal,
  driverAngleText,
  explode,
  sectionAxis,
  sectionOffset,
  sectionFlip,
  showDatum,
  status,
  message,
  load,
  fitModel,
  resetAllSettings,
  getViewer,
  getParsedManifest,
  rebuildPrimitiveManifest,
  rebuildModelManifest,
  snapshot,
  joints,
  memoryInfo,
})

onMounted(() => {
  load()
  // 播放期间每 100 ms 读一次驱动角（停止后停在最后角度，不清零）
  driverAngleTimer = window.setInterval(() => {
    driverAngleDeg.value = viewer.value?.driverAngleDeg() ?? null
  }, 100)
  // 只读诊断接口挂在本组件根节点上（不进 window、不参与渲染），
  // 供自动化测试读取真实 position/quaternion，核对"归零精确还原"。
  const root = rootEl.value as (HTMLDivElement & { mmViewer?: unknown }) | null
  if (root) {
    root.mmViewer = {
      snapshot,
      homeSnapshot,
      highlightNode,
      memoryInfo,
      joints,
      driverAngle: () => viewer.value?.driverAngleDeg() ?? null,
      materialInfo: () => viewer.value?.materialInfo() ?? null,
      sectionState: () => viewer.value?.sectionState() ?? null,
      highlightStats: () => viewer.value?.highlightStats()
        ?? { litMeshes: 0, totalMeshes: 0, litParts: [] },
      highlightedNodes: () => viewer.value?.highlightedNodes() ?? [],
      activeNode: () => activeNode.value,
    }
  }
})

// 记录"已加载完成"的 glbPath：切资产时它用于判断 Viewer 里当前是哪一件的几何
let loadedGlbPath = ''

watch(
  () => props.glbPath,
  () => {
    load()
  },
)

// manifest 改动（可视化编辑器边改边看）只热更新配置，不重新下载 GLB
watch(
  () => props.manifest,
  () => {
    const previous = parsedManifest.value
    const next = readManifest()
    parsedManifest.value = next
    if (manifestError.value) {
      ElMessage.warning(manifestError.value)
      return
    }
    const instance = viewer.value
    if (!instance || status.value !== 'ready') {
      if (!props.glbPath) return
      load()
      return
    }
    // 参数化资产的几何由 manifest.primitive 生成：换了资产就是换了几何，
    // 必须整体重建。只调 updateManifest 会沿用上一件的几何（两个参数化资产的
    // glb_path 都是空串，watch(glbPath) 也不会触发，实测切资产后零件不动）。
    // 只有 primitive 几何本身变了才重建；只改 label / 爆炸配置时走下面的热更新，
    // 否则每改一个字都会重置播放、爆炸和相机。
    if (next?.primitive && JSON.stringify(next.primitive) !== JSON.stringify(previous?.primitive)) {
      load()
      return
    }
    // 切 GLB 资产时 glbPath 也会变，watch(glbPath) 先触发并开始异步 load()。
    // 但 load() 要等下载完，此刻 Viewer 里还是**上一件**的 root；此时拿新 manifest
    // 去 updateManifest，collectUnits 会对着上一版 root 找新节点，21 个全判"不存在"，
    // 刷出几十条假警告（实测切资产时必现，零件清单却是对的，极易误判成模型坏了）。
    // 所以只要检测到"该加载的还没加载完"，就直接让给 load()。
    if (props.glbPath !== loadedGlbPath) return
    instance.updateManifest(next)
    activeNode.value = ''
    pickBubble.value = null
    explode.value = 0
    playing.value = false
    motionSpeed.value = 1
    assemblyDone.value = 0
    assemblyTotal.value = instance.assemblyProgress().total
    parts.value = instance.partList()
    applyTeaching()
  },
  { deep: false },
)

// 教学配置切换（同一模型切换知识点说明 / 退出教学观察）：重建高亮，不影响普通模式
watch(
  () => props.teaching,
  () => {
    if (status.value !== 'ready') return
    if (props.teaching) {
      applyTeaching()
    } else {
      viewer.value?.highlightMany([])
      activeNode.value = ''
      pickBubble.value = null
    }
  },
  { deep: true },
)

onBeforeUnmount(() => {
  componentDisposed = true
  loadSeq += 1
  if (driverAngleTimer) window.clearInterval(driverAngleTimer)
  if (pickTimer) window.clearTimeout(pickTimer)
  viewer.value?.dispose()
  viewer.value = null
})

</script>

<template>
  <div ref="rootEl" class="viewer" :class="{ 'teaching-mode': Boolean(props.teaching) }">
    <div v-if="!props.hideToolbar" class="viewer-head">
      <span v-if="props.title" class="viewer-title">{{ props.title }}</span>

      <section class="ctl">
        <el-popover placement="bottom-start" :width="250" trigger="click">
          <template #reference>
            <el-button size="small">爆炸{{ explode > 0 ? ` ${Math.round(explode * 100)}%` : '' }}</el-button>
          </template>
          <div class="control-panel">
            <div class="control-row">
              <span class="control-label">爆炸程度</span>
              <el-slider
                class="control-slider"
                :model-value="explode"
                :min="0"
                :max="1"
                :step="0.01"
                :format-tooltip="(v: number) => v.toFixed(2)"
                @update:model-value="setExplode"
              />
            </div>
            <div class="control-row">
              <el-button size="small" @click="setExplode(0)">归零</el-button>
              <el-button size="small" @click="setExplode(1)">全部散开</el-button>
            </div>
          </div>
        </el-popover>

        <el-popover placement="bottom-start" :width="300" trigger="click">
          <template #reference>
            <el-button size="small" :type="sectionAxis ? 'primary' : ''">
              剖切{{ sectionAxis ? ` · ${sectionAxis.toUpperCase()}` : '' }}
            </el-button>
          </template>
          <div class="section-panel">
            <div class="section-row">
              <span class="section-label">基准面</span>
              <el-radio-group :model-value="sectionAxis" size="small" @update:model-value="onSectionAxis">
                <el-radio-button value="">关</el-radio-button>
                <el-radio-button value="x">X</el-radio-button>
                <el-radio-button value="y">Y</el-radio-button>
                <el-radio-button value="z">Z</el-radio-button>
              </el-radio-group>
            </div>
            <div v-if="sectionAxis" class="section-row">
              <span class="section-label">位置</span>
              <el-slider
                class="section-slider"
                :model-value="sectionOffset"
                :min="0"
                :max="1"
                :step="0.01"
                :format-tooltip="(v: number) => `${Math.round(v * 100)}%`"
                @update:model-value="onSectionOffset"
              />
            </div>
            <div class="section-row">
              <el-button size="small" :disabled="!sectionAxis" @click="toggleSectionFlip">反向</el-button>
              <el-checkbox :model-value="showDatum" size="small" @change="onShowDatum">
                显示三个基准面
              </el-checkbox>
            </div>
          </div>
        </el-popover>
      </section>

      <section v-if="(hasMotion || hasAssembly) && !props.externalMotion" class="ctl">
        <span class="ctl-label">运动</span>
        <template v-if="hasMotion">
          <el-button size="small" :type="playing ? 'danger' : 'primary'" @click="togglePlay">
            {{ playing ? '暂停' : '播放' }}
          </el-button>
          <el-button size="small" @click="resetMotion">复位</el-button>
          <el-select
            class="speed-select"
            :model-value="motionSpeed"
            size="small"
            aria-label="运动速度"
            @change="onMotionSpeed"
          >
            <el-option label="0.5×" :value="0.5" />
            <el-option label="1×" :value="1" />
            <el-option label="2×" :value="2" />
          </el-select>
        </template>
        <template v-if="hasAssembly">
          <el-button size="small" @click="startAssembly">开始装配</el-button>
          <el-button size="small" :disabled="assemblyFinished" @click="nextAssembly">下一步</el-button>
          <span class="ctl-note">{{ assemblyDone }} / {{ assemblyTotal }}</span>
        </template>
        <span v-if="driverAngleText" class="ctl-note">驱动角 {{ driverAngleText }}</span>
      </section>

      <section v-if="props.hotspots?.length" class="ctl">
        <span class="ctl-label">热点</span>
        <el-button v-for="(spot, index) in props.hotspots" :key="index" size="small" @click="onHotspot(spot)">
          {{ spot.label ?? spot.node ?? `热点 ${index + 1}` }}
        </el-button>
      </section>

      <div class="head-actions">
        <el-popover placement="bottom-end" :width="220" trigger="click">
          <template #reference>
            <el-button size="small">操作</el-button>
          </template>
          <div class="help-panel">
            <div><b>左键拖动</b>：旋转视角</div>
            <div><b>滚轮</b>：缩放</div>
            <div><b>右键拖动</b>：平移</div>
            <div class="mm-muted">点击零件可高亮查看；拖动结束不会触发误选。</div>
          </div>
        </el-popover>
        <el-button v-if="!props.hidePanels" size="small" :type="partsOpen ? 'primary' : ''" @click="partsOpen = !partsOpen">
          零件清单
        </el-button>
        <el-button size="small" @click="fitModel" title="按当前观察方向适配模型">适配</el-button>
        <el-button size="small" @click="resetAllSettings" title="恢复视角、爆炸、剖切与运动设置">恢复设置</el-button>
        <slot name="actions" />
      </div>
    </div>

    <div class="canvas-wrap" :class="{ 'has-teaching': Boolean(props.teaching) && !props.hidePanels, 'is-embedded': props.hidePanels }">
      <template v-if="!props.hidePanels">
        <slot name="panel-left" />
        <aside v-if="props.teaching" class="side-panel left teaching-panel">
          <div class="side-head">
            <span>教学观察</span>
            <el-button text size="small" @click="clearTeachingHighlight">清除高亮</el-button>
          </div>
          <div class="side-body teaching-body">
            <div v-if="props.teaching.learningNote" class="teaching-learning-note">
              {{ props.teaching.learningNote }}
            </div>
            <div class="teaching-sub">重点观察零件</div>
            <div v-if="teachingFocusList.length" class="focus-list">
              <button
                v-for="node in teachingFocusList"
                :key="node.name"
                type="button"
                class="focus-item"
                :class="{ active: activeNode === node.name }"
                :title="node.label"
                @click="selectTeachingNode(node.name)"
              >
                <span class="focus-label">{{ node.label }}</span>
              </button>
            </div>
            <div v-else class="muted small">未指定重点零件</div>
            <div class="teaching-selected">
              <template v-if="activeNode">
                <div class="selected-name">{{ activeNodeLabel }}</div>
                <div v-if="teachingActiveNote" class="selected-note">{{ teachingActiveNote }}</div>
                <div v-else class="muted small">该零件暂无单独教学说明</div>
              </template>
              <div v-else class="muted small">点击模型中的零件或上方重点零件查看说明</div>
            </div>
            <div v-if="teachingFocusList.length" class="teaching-actions">
              <el-button size="small" @click="restoreTeachingFocus">恢复重点高亮</el-button>
            </div>
          </div>
        </aside>
      </template>
      <div ref="container" class="canvas" :style="{ height: viewerHeight }"></div>
      <aside v-if="partsOpen && !props.hidePanels" class="side-panel right">
        <div class="side-head">
          <span>零件清单</span>
          <el-button text size="small" @click="partsOpen = false">收起</el-button>
        </div>
        <div class="side-body">
          <el-tree
            v-if="partRows.length"
            :data="partRows"
            node-key="name"
            :props="{ label: 'name' }"
            :expand-on-click-node="false"
            default-expand-all
            @node-click="onRowClick"
          >
            <template #default="{ data }">
              <span
                class="tree-node"
                :class="{ active: data.name === activeNode, 'teaching-focus': !data.isGroup && isFocusNode(data.name) }"
              >
                <span class="tree-label">{{ data.label }}</span>
              </span>
            </template>
          </el-tree>
          <div v-else class="muted small">暂未识别到零件</div>
        </div>
      </aside>

      <div v-if="(props.hidePanels || !partsOpen) && !props.hideToolbar" class="view-dock" role="group" aria-label="观察视图">
        <button type="button" title="正视" @click="setView('front')">正</button>
        <button type="button" title="侧视" @click="setView('side')">侧</button>
        <button type="button" title="俯视" @click="setView('top')">俯</button>
        <button type="button" title="等轴视图" @click="setView('iso')">轴</button>
        <button type="button" title="复位视角" @click="resetView">复位</button>
      </div>

      <transition name="pick-fade">
        <div
          v-if="pickBubble"
          class="pick-bubble"
          :style="{ left: `${pickBubble.x}px`, top: `${pickBubble.y}px` }"
        >
          {{ pickBubble.label }}
        </div>
      </transition>

      <div v-if="status === 'loading'" class="center-hint">
        <el-icon class="is-loading"><Loading /></el-icon>
        <span>正在加载模型…</span>
      </div>
      <div v-else-if="status === 'placeholder'" class="center-hint muted">
        <span>{{ message }}</span>
      </div>

      <div v-if="message && status !== 'placeholder'" class="overlay" :class="messageKind">
        <el-tag v-if="status === 'error'" type="danger" effect="plain" size="small">加载失败</el-tag>
        <el-tag v-else-if="messageKind === 'warn'" type="warning" effect="plain" size="small">提示</el-tag>
        <span class="overlay-text">{{ message }}</span>
        <el-button v-if="status === 'error'" text size="small" @click="load">重试</el-button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.viewer {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  border: none;
  border-radius: 0;
  overflow: hidden;
  background: var(--mm-canvas-bg);
}

.canvas-wrap {
  position: relative;
  flex: 1;
  min-height: 0;
  overflow: hidden;
  background: var(--mm-canvas-bg);
}

.canvas {
  width: 100%;
  min-height: 260px;
  height: 100%;
}

.canvas-wrap :deep(canvas) {
  display: block;
}

.pick-bubble {
  position: absolute;
  z-index: 6;
  transform: translate(-50%, calc(-100% - 12px));
  max-width: 260px;
  padding: 6px 10px;
  border-radius: 6px;
  background: var(--mm-canvas-panel);
  border: 1px solid var(--mm-canvas-panel-border);
  color: var(--mm-canvas-text);
  font-size: 12.5px;
  line-height: 1.5;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  pointer-events: none;
  box-shadow: var(--mm-shadow-popover);
}

.pick-fade-enter-active,
.pick-fade-leave-active {
  transition: opacity 0.14s ease, transform 0.14s ease;
}

.pick-fade-enter-from,
.pick-fade-leave-to {
  opacity: 0;
  transform: translate(-50%, calc(-100% - 6px));
}

.center-hint {
  position: absolute;
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  font-size: 13px;
  pointer-events: none;
  background: rgba(25, 38, 48, 0.78);
  color: var(--mm-canvas-text);
}

.center-hint.muted {
  color: var(--mm-canvas-muted);
}

.overlay {
  position: absolute;
  left: 12px;
  bottom: 12px;
  display: flex;
  align-items: center;
  gap: 8px;
  background: var(--mm-canvas-panel);
  border: 1px solid var(--mm-canvas-panel-border);
  border-radius: 6px;
  padding: 6px 10px;
  font-size: 12px;
  max-width: calc(100% - 24px);
  color: var(--mm-canvas-text);
}

.overlay.error {
  border-color: var(--mm-danger);
}

.overlay.warn {
  border-color: var(--mm-warning);
}

.overlay-text {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.viewer-head {
  display: flex;
  flex-wrap: nowrap;
  align-items: center;
  gap: 6px;
  padding: 5px 8px;
  background: var(--mm-surface);
  border-bottom: 1px solid var(--mm-border);
  font-size: 13px;
  overflow-x: auto;
  scrollbar-width: thin;
  min-height: 42px;
}

.ctl {
  display: flex;
  align-items: center;
  gap: 4px;
  flex: none;
  white-space: nowrap;
}

.ctl-label {
  font-size: 12px;
  color: var(--mm-text-muted);
}

.ctl-note {
  font-size: 12px;
  color: var(--mm-text-secondary);
  font-variant-numeric: tabular-nums;
}

.control-panel,
.help-panel {
  display: flex;
  flex-direction: column;
  gap: 8px;
  font-size: 12.5px;
  color: var(--mm-text-secondary);
  line-height: 1.65;
}

.control-row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.control-label {
  flex: none;
  width: 56px;
  font-size: 12px;
  color: var(--mm-text-muted);
}

.control-slider {
  flex: 1;
  margin: 0 6px 0 0;
}

.section-panel {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.section-row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.section-label {
  flex: none;
  width: 40px;
  font-size: 12px;
  color: var(--mm-text-muted);
}

.section-slider {
  flex: 1;
  margin: 0 6px 0 0;
}

.head-actions {
  display: flex;
  align-items: center;
  gap: 4px;
  margin-left: auto;
}

.viewer-head :deep(.el-button) {
  padding: 4px 8px;
  font-size: 12px;
}

.viewer-head :deep(.el-button span) {
  font-size: 12px;
}

.viewer-title {
  flex: none;
  max-width: 132px;
  padding-right: 10px;
  margin-right: 2px;
  border-right: 1px solid var(--mm-border);
  font-weight: 600;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.speed-select {
  width: 68px;
}

/* 画布右上角方向控件：只包含真实实现的观察视图。 */
.view-dock {
  position: absolute;
  top: 10px;
  right: 10px;
  z-index: 5;
  display: flex;
  gap: 2px;
  padding: 3px;
  border-radius: 6px;
  background: var(--mm-canvas-panel);
  border: 1px solid var(--mm-canvas-panel-border);
}

.view-dock button {
  width: 28px;
  height: 28px;
  border: none;
  border-radius: 4px;
  background: transparent;
  color: var(--mm-canvas-text);
  font-size: 12px;
  cursor: pointer;
}

.view-dock button:hover,
.view-dock button:focus-visible {
  background: var(--mm-canvas-control-hover);
  color: var(--mm-canvas-selected);
}

.tree-node {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  width: 100%;
  font-size: 13px;
}

.tree-node.active .tree-label {
  color: var(--mm-primary);
  font-weight: 600;
}

.tree-label {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.muted {
  color: var(--mm-muted);
}

.small {
  font-size: 12px;
}

.tree-node.teaching-focus .tree-label {
  color: var(--mm-primary);
}

.tree-node.teaching-focus::after {
  content: '重点';
  flex: none;
  font-size: 10px;
  padding: 0 4px;
  border-radius: 4px;
  color: var(--mm-primary);
  border: 1px solid var(--mm-primary);
  line-height: 15px;
}

.teaching-body {
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.teaching-learning-note {
  padding: 8px 10px;
  border-radius: 6px;
  background: rgba(90, 211, 208, 0.12);
  border: 1px solid rgba(90, 211, 208, 0.3);
  color: var(--mm-canvas-text);
  font-size: 12.5px;
  line-height: 1.6;
  white-space: pre-wrap;
}

.teaching-sub {
  font-size: 12px;
  font-weight: 600;
  color: var(--mm-canvas-muted);
}

.focus-list {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.focus-item {
  display: block;
  width: 100%;
  text-align: left;
  padding: 5px 8px;
  border: 1px solid var(--mm-canvas-panel-border);
  border-radius: 6px;
  background: var(--mm-canvas-control);
  color: var(--mm-canvas-text);
  font-size: 12.5px;
  cursor: pointer;
}

.focus-item:hover,
.focus-item.active {
  border-color: var(--mm-canvas-selected);
  color: var(--mm-canvas-selected);
}

.focus-label {
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.teaching-selected {
  border-top: 1px dashed var(--mm-canvas-panel-border);
  padding-top: 8px;
  min-height: 54px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.selected-name {
  font-size: 13px;
  font-weight: 600;
  color: var(--mm-canvas-text);
}

.selected-note {
  font-size: 12.5px;
  line-height: 1.6;
  color: var(--mm-canvas-muted);
  white-space: pre-wrap;
}

.teaching-actions {
  margin-top: auto;
}
</style>
