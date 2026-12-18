<script setup lang="ts">
/**
 * 虚拟实验工作区：左侧参数，中央三维画布 + 播放控制 + 曲线停靠区，右侧实验记录。
 * 实时运动与曲线全部在浏览器端由 ExperimentRuntime 驱动；kinematics 与 motions 分开适配。
 */
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { onBeforeRouteLeave, useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import Asset3DViewer from '@/components/Asset3DViewer.vue'
import ExperimentCurve from '@/components/ExperimentCurve.vue'
import EngineeringLayout from '@/layouts/EngineeringLayout.vue'
import SaveStatus from '@/components/ui/SaveStatus.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import EmptyState from '@/components/ui/EmptyState.vue'
import StatusBadge from '@/components/ui/StatusBadge.vue'
import * as api from '@/api/experiments'
import type {
  ExperimentAttempt,
  ExperimentConfig,
  ExperimentPayload,
  ExperimentParameterConfig,
  ExperimentQuestion,
} from '@/api/experiments'
import { mediaUrl } from '@/utils/media'
import { RevisionSaveQueue } from '@/utils/revisionSave'
import { ExperimentRuntime, type RuntimeLive, type RuntimeState } from '@/experiments/runtime'
import {
  contextBackLabel,
  contextBackRoute,
  readContext,
} from '@/utils/navigationContext'

const route = useRoute()
const router = useRouter()
const ctx = computed(() => readContext(route.query))
const experimentId = computed(() => Number(route.params.experimentId))
const taskId = computed(() => ctx.value.taskId ?? null)
const resumeAttemptId = computed(() => ctx.value.attemptId ?? null)
const previewMode = computed(() => Boolean(ctx.value.preview))

const meta = ref<ExperimentPayload | null>(null)
const loading = ref(true)
const loadError = ref('')
const viewerRef = ref<any>(null)

const runtime = ref<ExperimentRuntime | null>(null)
const runtimeState = ref<RuntimeState | null>(null)
const live = ref<RuntimeLive | null>(null)
const paramValues = reactive<Record<string, number>>({})
const geometryInputs = reactive<Record<string, number>>({})
const appliedGeometry = ref<Record<string, number>>({})

const attempt = ref<ExperimentAttempt | null>(null)
const attemptError = ref('')
const creatingAttempt = ref(false)
const saveStatus = ref<'idle' | 'pending' | 'saving' | 'saved' | 'error'>('idle')
const submitting = ref(false)
const submitResult = ref<ExperimentAttempt | null>(null)

const predictionAnswers = reactive<Record<string, any>>({})
const analysisAnswers = reactive<Record<string, any>>({})
const observationNote = ref('')
const observationLabel = ref('')
const addingObservation = ref(false)
const activeStep = ref(0)

const curveOpen = ref(typeof window === 'undefined' ? true : window.innerHeight >= 880)
const curveHeight = ref(236)
const curveTab = ref<'curve' | 'trajectory' | 'data'>('curve')
const geometryMessage = ref('')
let curveTabChosen = false

let autosaveTimer: number | undefined
let geometryTimer: number | undefined
let uiReady = false
let resumeAttempt: ExperimentAttempt | null = null
let resumeFailed = false
let setupStarted = false
let curveResizingCleanup: (() => void) | null = null
const resumeConfig = ref<ExperimentConfig | null>(null)

// 保存队列：只有最新修订被确认落库才显示“已保存”，旧请求完成不能覆盖新状态。
const saveQueue = new RevisionSaveQueue()

const config = computed(() => resumeConfig.value ?? meta.value?.config ?? null)
const parameters = computed<ExperimentParameterConfig[]>(() => config.value?.parameters ?? [])
const predictionQuestions = computed<ExperimentQuestion[]>(
  () => config.value?.questions?.prediction ?? [],
)
const analysisQuestions = computed<ExperimentQuestion[]>(
  () => config.value?.questions?.analysis ?? [],
)
const kps = computed(() => meta.value?.knowledge_points ?? [])
const guide = computed(() => config.value?.guide ?? {})
const submitted = computed(() => attempt.value?.status === 'submitted')
const isLocked = computed(() => submitted.value || submitting.value)
const previewMedia = computed(() => mediaUrl(meta.value?.asset_glb_path ?? ''))
const viewerManifest = computed(() => meta.value?.asset?.manifest ?? null)
const curve = computed(() => runtimeState.value?.curve ?? null)
const trajectories = computed(() => runtimeState.value?.trajectories ?? [])
const observations = computed(
  () => (attempt.value?.observation_data?.entries ?? []) as Array<Record<string, any>>,
)
const scoreDetail = computed(
  () => attempt.value?.score_detail ?? submitResult.value?.score_detail ?? null,
)
const driveLabel = computed(() => {
  if (config.value?.model_binding?.motion_system === 'motions') {
    const driver = config.value?.model_binding?.driver_node
    const labels = (meta.value?.asset?.manifest as Record<string, any>)?.nodes ?? {}
    return labels[driver ?? '']?.label || driver || '输入构件'
  }
  return '输入转角'
})
const primaryOutputs = computed(() => live.value?.outputLabels ?? [])
const speedParam = computed(
  () => parameters.value.find((p) => p.binding === 'playback.speed') ?? null,
)
const directionParam = computed(
  () => parameters.value.find((p) => p.binding === 'driver.direction') ?? null,
)
const liveParams = computed(() =>
  parameters.value.filter((p) => !p.binding.startsWith('geometry.')),
)
const geometryParams = computed(() =>
  parameters.value.filter((p) => p.binding.startsWith('geometry.')),
)
const geometryDirty = computed(() =>
  geometryParams.value.some((param) => {
    const rawKey = param.binding.slice('geometry.'.length)
    const applied = appliedGeometry.value[rawKey] ?? param.default
    return Math.abs(Number(geometryInputs[param.key] ?? param.default) - applied) > 1e-9
  }),
)
const geometryError = computed(() => runtimeState.value?.geometryError || '')
const backLabel = computed(() =>
  ctx.value.from ? contextBackLabel(ctx.value) : '返回虚拟实验目录',
)

const isAngleCurve = computed(() => ['°', 'deg', '度'].includes(curve.value?.xUnit ?? ''))
const curveClickable = computed(
  () =>
    runtimeState.value?.motionSystem === 'kinematics' &&
    isAngleCurve.value &&
    runtimeState.value?.playable === true,
)

interface CurveTab {
  key: 'curve' | 'trajectory' | 'data'
  label: string
}

const curveTabs = computed<CurveTab[]>(() => {
  const tabs: CurveTab[] = []
  if (curve.value) tabs.push({ key: 'curve', label: isAngleCurve.value ? '输入转角曲线' : '实验曲线' })
  if (trajectories.value.length) tabs.push({ key: 'trajectory', label: '运动轨迹' })
  tabs.push({ key: 'data', label: '当前数据' })
  return tabs
})

watch(
  curveTabs,
  (tabs) => {
    if (!tabs.some((tab) => tab.key === curveTab.value)) curveTab.value = tabs[0].key
    else if (!curveTabChosen && curve.value) curveTab.value = 'curve'
  },
  { immediate: true },
)

function selectCurveTab(key: 'curve' | 'trajectory' | 'data'): void {
  curveTabChosen = true
  curveTab.value = key
  curveOpen.value = true
}

// ---------------------------------------------------------------------------
// 加载与实验记录
// ---------------------------------------------------------------------------

onMounted(async () => {
  loading.value = true
  try {
    const loaded = await api.getExperiment(experimentId.value)
    if (resumeAttemptId.value) {
      try {
        resumeAttempt = await api.getAttempt(resumeAttemptId.value)
        if (resumeAttempt.experiment_id !== experimentId.value) {
          throw new Error('该记录不属于当前实验')
        }
        resumeConfig.value = resumeAttempt.config_snapshot ?? null
      } catch (error) {
        resumeFailed = true
        resumeAttempt = null
        attemptError.value = `无法读取已有实验记录：${(error as Error).message || '记录不存在或无权访问'}。已停止创建新记录，请返回或刷新重试。`
      }
    }
    meta.value = loaded
    const initCfg = resumeConfig.value ?? loaded.config
    for (const q of initCfg?.parameters ?? []) {
      paramValues[q.key] = q.default
      if (q.binding.startsWith('geometry.')) geometryInputs[q.key] = q.default
    }
    if (resumeAttempt?.parameter_values) {
      for (const param of initCfg?.parameters ?? []) {
        if (!param.binding.startsWith('geometry.')) continue
        const saved = Number(resumeAttempt.parameter_values[param.key])
        if (Number.isFinite(saved)) geometryInputs[param.key] = saved
      }
    }
  } catch (error) {
    loadError.value = (error as Error).message || '实验暂时无法加载。'
  } finally {
    loading.value = false
  }
})

function onViewerLoaded(): void {
  if (runtime.value) return
  initRuntime()
}

function initRuntime(): void {
  const m = meta.value
  const cfg = config.value
  if (!m || !cfg) return
  const viewer = viewerRef.value?.getViewer?.()
  if (!viewer) return
  const instance = new ExperimentRuntime({
    viewer,
    manifest: m.asset?.manifest ?? {},
    config: cfg,
    callbacks: {
      onState: (state) => {
        runtimeState.value = state
        Object.assign(paramValues, state.params)
        appliedGeometry.value = { ...state.appliedGeometry }
      },
      onLive: (value) => {
        live.value = value
      },
    },
  })
  instance.rebuildGeometry = (manifest) =>
    Boolean(viewerRef.value?.rebuildModelManifest?.(manifest))
  runtime.value = instance
  instance.init()
  runtimeState.value = instance.getState()
  Object.assign(paramValues, instance.getState().params)
  appliedGeometry.value = { ...instance.getState().appliedGeometry }
  live.value = instance.getLive()
  void setupAttempt(instance)
}

async function setupAttempt(instance: ExperimentRuntime): Promise<void> {
  if (setupStarted) return
  setupStarted = true
  if (resumeFailed) {
    initAnswerDefaults()
    uiReady = true
    return
  }
  if (previewMode.value) {
    initAnswerDefaults()
    uiReady = true
    return
  }
  creatingAttempt.value = true
  try {
    let loaded: ExperimentAttempt
    if (resumeAttempt) {
      if (resumeAttempt.experiment_id !== experimentId.value) {
        throw new Error('实验记录与当前实验不匹配')
      }
      loaded = resumeAttempt
    } else {
      loaded = await api.createAttempt(experimentId.value, taskId.value)
    }
    attempt.value = loaded
    applyAttemptToRuntime(loaded, instance)
    initAnswerDefaults(loaded)
    uiReady = true
    if (loaded.status === 'submitted') {
      submitResult.value = loaded
      saveStatus.value = 'saved'
      // 打开已提交记录时直接落在结果/分析页，避免学生误以为没有提交结果。
      activeStep.value = 3
    } else if (loaded.status === 'in_progress') {
      // 恢复已有记录或刚创建记录后，把当前已加载进度落库为最新修订。
      scheduleAutosave()
    }
  } catch (error) {
    attemptError.value = (error as Error).message || '实验记录创建失败，进度暂未保存。'
    initAnswerDefaults()
    uiReady = true
  } finally {
    creatingAttempt.value = false
  }
}

function initAnswerDefaults(source?: ExperimentAttempt): void {
  for (const q of predictionQuestions.value) {
    if (source?.prediction_answers && source.prediction_answers[q.key] !== undefined) {
      predictionAnswers[q.key] = source.prediction_answers[q.key]
    } else if (predictionAnswers[q.key] === undefined) {
      predictionAnswers[q.key] = ''
    }
  }
  for (const q of analysisQuestions.value) {
    if (source?.analysis_answers && source.analysis_answers[q.key] !== undefined) {
      analysisAnswers[q.key] = source.analysis_answers[q.key]
    } else if (analysisAnswers[q.key] === undefined) {
      analysisAnswers[q.key] = ''
    }
  }
}

function applyAttemptToRuntime(loaded: ExperimentAttempt, instance: ExperimentRuntime): void {
  const saved = loaded.parameter_values || {}
  const geometry: Record<string, number> = {}
  for (const param of parameters.value) {
    if (saved[param.key] === undefined || saved[param.key] === null) continue
    const value = Number(saved[param.key])
    if (!Number.isFinite(value)) continue
    if (param.binding.startsWith('geometry.')) {
      geometry[param.key] = value
      geometryInputs[param.key] = value
    } else {
      try {
        instance.setParameter(param.key, value)
      } catch {
        // 配置版本变化后旧参数可能已不在范围内：保持默认值
      }
    }
  }
  if (Object.keys(geometry).length) {
    instance.commitGeometry(geometry)
    runtimeState.value = instance.getState()
    appliedGeometry.value = { ...instance.getState().appliedGeometry }
    Object.assign(paramValues, instance.getState().params)
  }
}

onBeforeUnmount(() => {
  if (autosaveTimer) window.clearTimeout(autosaveTimer)
  if (geometryTimer) window.clearTimeout(geometryTimer)
  curveResizingCleanup?.()
  curveResizingCleanup = null
  window.removeEventListener('beforeunload', guardBeforeUnload)
  runtime.value?.destroy()
  runtime.value = null
})

// ---------------------------------------------------------------------------
// 离开保护：存在未保存修改时让用户选择保存并离开或留在当前页。
// ---------------------------------------------------------------------------

function hasUnsavedChanges(): boolean {
  return Boolean(
    !previewMode.value &&
      attempt.value &&
      !submitted.value &&
      saveQueue.hasUnsaved(),
  )
}

function guardBeforeUnload(event: BeforeUnloadEvent): void {
  if (!hasUnsavedChanges()) return
  event.preventDefault()
  event.returnValue = ''
}

window.addEventListener('beforeunload', guardBeforeUnload)

onBeforeRouteLeave(async () => {
  if (!hasUnsavedChanges()) return true
  try {
    await ElMessageBox.confirm(
      '当前实验进度尚未保存。保存并离开后，下一次可从「我的实验」继续。',
      '离开实验工作区？',
      {
        confirmButtonText: '保存并离开',
        cancelButtonText: '留在当前页',
        distinguishCancelAndClose: true,
        type: 'warning',
      },
    )
  } catch {
    return false
  }
  const ok = await flushSave()
  if (!ok) {
    ElMessage.error('保存失败，已留在当前页，填写内容仍然保留。')
    return false
  }
  return true
})

// ---------------------------------------------------------------------------
// 运动控制与参数
// ---------------------------------------------------------------------------

function togglePlay(): void {
  if (!runtime.value || !runtimeState.value?.playable || isLocked.value) return
  runtime.value.toggle()
  scheduleAutosave()
}

function resetRun(): void {
  if (!runtime.value || isLocked.value) return
  runtime.value.reset()
  if (attempt.value && !submitted.value) scheduleAutosave()
}

function stepRun(dir: 1 | -1): void {
  if (!runtime.value || runtimeState.value?.motionSystem !== 'kinematics' || isLocked.value) return
  runtime.value.step(dir, 2)
  if (attempt.value && !submitted.value) scheduleAutosave()
}

function onAngleInput(value: number | number[]): void {
  if (!runtime.value || isLocked.value) return
  const deg = Array.isArray(value) ? value[0] : value
  runtime.value.setAngle(deg)
  scheduleAutosave()
}

function setDirection(value: number): void {
  const param = directionParam.value
  if (!param || isLocked.value) return
  try {
    runtime.value?.setParameter(param.key, value)
    paramValues[param.key] = value
    scheduleAutosave()
  } catch (error) {
    ElMessage.warning((error as Error).message)
  }
}

function onLiveParamInput(param: ExperimentParameterConfig, value: number | number[]): void {
  const next = Array.isArray(value) ? value[0] : value
  if (!Number.isFinite(next) || isLocked.value) return
  try {
    runtime.value?.setParameter(param.key, next)
    paramValues[param.key] = next
    scheduleAutosave()
  } catch (error) {
    ElMessage.warning((error as Error).message)
    if (runtimeState.value) Object.assign(paramValues, runtimeState.value.params)
  }
}

function onGeometryInput(param: ExperimentParameterConfig, value: number | number[]): void {
  const next = Array.isArray(value) ? value[0] : value
  if (!Number.isFinite(next) || isLocked.value) return
  geometryInputs[param.key] = next
  geometryMessage.value = ''
  try {
    runtime.value?.setParameter(param.key, next)
  } catch (error) {
    ElMessage.warning((error as Error).message)
  }
}

function onGeometryChange(): void {
  if (geometryTimer) window.clearTimeout(geometryTimer)
  geometryTimer = window.setTimeout(() => {
    applyGeometry(false)
  }, 220)
}

function applyGeometry(notify = true): boolean {
  if (geometryTimer) {
    window.clearTimeout(geometryTimer)
    geometryTimer = undefined
  }
  if (!runtime.value) return false
  const values: Record<string, number> = {}
  for (const param of geometryParams.value) {
    values[param.key] = Number(geometryInputs[param.key] ?? param.default)
  }
  const ok = runtime.value.commitGeometry(values)
  const state = runtime.value.getState()
  runtimeState.value = state
  Object.assign(paramValues, state.params)
  appliedGeometry.value = { ...state.appliedGeometry }
  if (ok) {
    geometryMessage.value = '几何参数已应用到模型，曲线已按新尺寸重新采样。'
    scheduleAutosave()
  } else {
    geometryMessage.value = ''
    if (notify && !state.geometryError && state.scanError) {
      ElMessage.warning(state.scanError)
    }
  }
  return ok
}

function refreshCurve(): void {
  if (!runtime.value || isLocked.value) return
  runtime.value.resampleCurve()
  runtimeState.value = runtime.value.getState()
  geometryMessage.value = '已按当前已应用几何重新采样完整周期曲线。'
  scheduleAutosave()
}

function appliedGeometryText(param: ExperimentParameterConfig): string {
  const rawKey = param.binding.slice('geometry.'.length)
  const value = appliedGeometry.value[rawKey] ?? param.default
  return `${formatNumber(Number(value), 2).replace(/\.00$/, '')} ${param.unit}`
}

function formatNumber(value: number | null | undefined, digits = 2): string {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return '—'
  return Number(value).toFixed(digits)
}

function answerPlaceholder(q: ExperimentQuestion): string {
  if (q.type === 'number') return q.unit ? `请输入数值（${q.unit}）` : '请输入数值'
  if (q.type === 'choice') return '请选择一项'
  return '请输入你的答案'
}

// ---------------------------------------------------------------------------
// 曲线停靠区
// ---------------------------------------------------------------------------

function startCurveResize(event: PointerEvent): void {
  event.preventDefault()
  const startY = event.clientY
  const startHeight = curveHeight.value
  const target = event.currentTarget as HTMLElement | null
  target?.setPointerCapture?.(event.pointerId)
  const move = (e: PointerEvent): void => {
    curveHeight.value = Math.max(140, Math.min(380, startHeight - (e.clientY - startY)))
  }
  const up = (): void => {
    window.removeEventListener('pointermove', move)
    window.removeEventListener('pointerup', up)
    curveResizingCleanup = null
  }
  window.addEventListener('pointermove', move)
  window.addEventListener('pointerup', up)
  curveResizingCleanup = up
}

function onCurveResizeKey(event: KeyboardEvent): void {
  if (event.key !== 'ArrowUp' && event.key !== 'ArrowDown') return
  event.preventDefault()
  const delta = event.key === 'ArrowUp' ? 16 : -16
  curveHeight.value = Math.max(140, Math.min(380, curveHeight.value + delta))
}

function onCurvePointClick(point: { x: number; y: number }): void {
  if (!curveClickable.value || !runtime.value || isLocked.value) return
  runtime.value.setAngle(point.x)
  scheduleAutosave()
}

// ---------------------------------------------------------------------------
// 保存 / 观察 / 提交（序列化，只让最新修订成为最终保存状态）
// ---------------------------------------------------------------------------

function buildResultPayload(): Record<string, any> {
  const snap = runtime.value?.snapshotForSave() ?? {}
  return {
    curve: snap.curve ?? null,
    trajectories: snap.trajectories ?? [],
    outputs: snap.outputs ?? {},
    angle: snap.angle ?? 0,
    simTime: snap.simTime ?? 0,
    period: snap.period ?? null,
    inputRpm: snap.inputRpm ?? null,
    ratios: snap.ratios ?? {},
    appliedGeometry: snap.appliedGeometry ?? null,
    source: snap.source ?? 'none',
  }
}

function buildSavePayload(): Record<string, any> {
  const snap = runtime.value?.snapshotForSave() ?? {}
  return {
    parameter_values: snap.parameter_values ?? {},
    prediction_answers: { ...predictionAnswers },
    analysis_answers: { ...analysisAnswers },
    result_json: buildResultPayload(),
  }
}

function scheduleAutosave(): void {
  if (!uiReady || previewMode.value || !attempt.value || submitted.value || submitting.value) return
  saveQueue.markDirty()
  saveStatus.value = 'pending'
  if (autosaveTimer) window.clearTimeout(autosaveTimer)
  autosaveTimer = window.setTimeout(() => {
    autosaveTimer = undefined
    void flushSave()
  }, 900)
}

async function flushSave(): Promise<boolean> {
  if (autosaveTimer) {
    window.clearTimeout(autosaveTimer)
    autosaveTimer = undefined
  }
  if (previewMode.value || !attempt.value || submitted.value) return true
  const ok = await saveQueue.flush(async () => {
    const targetId = attempt.value?.id
    if (!targetId) return true
    saveStatus.value = 'saving'
    try {
      await api.saveAttempt(targetId, buildSavePayload())
      return true
    } catch {
      saveStatus.value = 'error'
      return false
    }
  })
  if (ok) saveStatus.value = 'saved'
  return ok
}

async function manualSave(): Promise<void> {
  if (!attempt.value || previewMode.value || submitted.value) return
  saveQueue.markDirty()
  await flushSave()
}

async function saveObservation(): Promise<void> {
  if (!attempt.value || isLocked.value || previewMode.value) return
  if (!observationNote.value.trim()) {
    ElMessage.warning('请先填写观察说明。')
    return
  }
  addingObservation.value = true
  try {
    const snap = runtime.value?.snapshotForSave() ?? {}
    const updated = await api.addObservation(attempt.value.id, {
      label: observationLabel.value.trim() || `观察 ${observations.value.length + 1}`,
      note: observationNote.value.trim(),
      parameter_values: snap.parameter_values ?? {},
      outputs: snap.outputs ?? {},
      angle: snap.angle ?? null,
      sim_time: snap.simTime ?? null,
    })
    attempt.value = { ...attempt.value, observation_data: updated.observation_data }
    observationNote.value = ''
    observationLabel.value = ''
  } catch (error) {
    ElMessage.error((error as Error).message || '观察记录未保存，请重试。')
  } finally {
    addingObservation.value = false
  }
}

async function submitExperiment(): Promise<void> {
  if (!attempt.value || submitted.value || previewMode.value || submitting.value) return
  submitting.value = true
  saveQueue.markDirty()
  const saved = await flushSave()
  if (!saved) {
    submitting.value = false
    ElMessage.warning('当前实验进度尚未保存，请重试保存后再提交。')
    return
  }
  try {
    const payload = buildSavePayload()
    payload.observation_data = attempt.value.observation_data || { entries: [] }
    const result = await api.submitAttempt(attempt.value.id, payload)
    attempt.value = result
    submitResult.value = result
    saveQueue.markSaved()
    saveStatus.value = 'saved'
    activeStep.value = 3
  } catch (error) {
    ElMessage.error((error as Error).message || '提交实验失败，进度仍保留在当前页面。')
    scheduleAutosave()
  } finally {
    submitting.value = false
  }
}

function goBack(): void {
  if (ctx.value.from) {
    void router.push(contextBackRoute(ctx.value))
    return
  }
  void router.push({ name: 'studio-experiments' })
}

function goHistory(): void {
  void router.push({ name: 'studio-history' })
}

const flowSteps = [
  { key: 'prediction', label: '预测' },
  { key: 'operation', label: '操作' },
  { key: 'observation', label: '观察' },
  { key: 'analysis', label: '分析' },
]
</script>

<template>
  <div class="exp-workspace">
    <div v-if="loading" class="exp-state">
      <el-skeleton :rows="8" animated />
    </div>
    <div v-else-if="loadError" class="exp-state">
      <ErrorState title="实验暂时无法打开" :message="loadError" @retry="goBack" retry-label="返回实验目录" />
    </div>

    <EngineeringLayout
      v-else-if="meta && config"
      :left-width="256"
      :right-width="320"
      :min-center="560"
      storage-key="experiment-workspace"
      left-title="参数控制"
      right-title="实验记录"
    >
      <template #header>
        <header class="exp-header">
          <div class="exp-header-left">
            <el-button text size="small" @click="goBack">
              <el-icon><ArrowLeft /></el-icon> {{ backLabel }}
            </el-button>
            <span class="exp-title">{{ meta.title }}</span>
            <StatusBadge
              :label="meta.experiment_type === 'transmission' ? '传动关系实验' : meta.experiment_type === 'kinematics' ? '机构运动实验' : '虚拟实验'"
              tone="primary"
              size="small"
            />
            <StatusBadge v-if="previewMode" label="教师预览" tone="info" size="small" />
            <StatusBadge v-if="taskId" label="教学任务实验" tone="success" size="small" />
          </div>
          <div class="exp-header-right">
            <span v-if="!previewMode && creatingAttempt" class="header-note">正在创建实验记录…</span>
            <span v-else-if="!previewMode && !attempt" class="header-note warning">未关联实验记录</span>
            <span v-else-if="!previewMode && submitted" class="header-note">实验报告已提交</span>
            <SaveStatus
              v-else-if="!previewMode && attempt"
              :status="saveStatus"
              @retry="manualSave"
            />
            <el-button
              v-if="!previewMode && attempt && !submitted"
              size="small"
              :disabled="saveStatus === 'saving'"
              @click="manualSave"
            >
              保存进度
            </el-button>
            <el-button size="small" text @click="goHistory">我的实验</el-button>
          </div>
        </header>
      </template>

      <template #left>
        <div class="params-dock">
          <div class="params-scroll">
            <section class="param-section goal-section">
              <h3>实验目标</h3>
              <p class="goal-text">{{ guide.goal || meta.description || '完成本实验的参数调节、观察记录与分析。' }}</p>
              <div v-if="kps.length" class="kp-tags">
                <el-tag v-for="kp in kps" :key="kp.id" size="small" effect="plain">
                  {{ kp.course_name }} · {{ kp.title }}
                </el-tag>
              </div>
              <div v-if="previewMode" class="preview-note" role="status">
                教师预览模式：不创建学生实验记录，不保存观察或成绩，可自由试调参数。
              </div>
            </section>

            <section class="param-section">
              <div class="param-section-head">
                <h3>实时参数</h3>
                <span class="param-hint">改动立即作用于运动</span>
              </div>
              <div v-for="param in liveParams" :key="param.key" class="param-block">
                <template v-if="param.binding === 'driver.direction'">
                  <div class="param-head">
                    <span class="param-label">{{ param.label }}</span>
                    <span class="param-value">{{ (paramValues[param.key] ?? 1) > 0 ? '正向' : '反向' }}</span>
                  </div>
                  <el-radio-group
                    :model-value="paramValues[param.key] ?? 1"
                    size="small"
                    :disabled="isLocked"
                    @update:model-value="(v: string | number | boolean) => setDirection(Number(v))"
                  >
                    <el-radio-button :value="1">正向</el-radio-button>
                    <el-radio-button :value="-1">反向</el-radio-button>
                  </el-radio-group>
                </template>
                <template v-else>
                  <div class="param-head">
                    <label class="param-label" :for="`param-${param.key}`">{{ param.label }}</label>
                    <span class="param-value">{{ paramValues[param.key] ?? param.default }} {{ param.unit }}</span>
                  </div>
                  <el-slider
                    :model-value="paramValues[param.key] ?? param.default"
                    :min="param.min"
                    :max="param.max"
                    :step="param.step"
                    :disabled="isLocked"
                    :format-tooltip="(v: number) => `${v} ${param.unit}`"
                    @update:model-value="(v: number | number[]) => onLiveParamInput(param, v)"
                  />
                  <div class="param-input-row">
                    <el-input-number
                      :id="`param-${param.key}`"
                      :model-value="paramValues[param.key] ?? param.default"
                      :min="param.min"
                      :max="param.max"
                      :step="param.step"
                      :precision="param.step < 1 ? 2 : 0"
                      size="small"
                      :disabled="isLocked"
                      controls-position="right"
                      style="width: 118px"
                      @change="(v: number | undefined) => onLiveParamInput(param, Number(v ?? param.default))"
                    />
                    <span class="unit">{{ param.unit }}</span>
                    <span class="range-note">{{ param.min }} ~ {{ param.max }}</span>
                  </div>
                </template>
              </div>
            </section>

            <section v-if="geometryParams.length" class="param-section">
              <div class="param-section-head">
                <h3>几何尺寸</h3>
                <span v-if="geometryDirty" class="dirty-tag">待应用</span>
                <span v-else class="applied-tag">已应用</span>
              </div>
              <p class="param-hint">拖动可预览数值并防抖重建；也可修改后点击「应用几何参数」。失败时保留上一个有效模型与对应曲线。</p>
              <div v-for="param in geometryParams" :key="param.key" class="param-block">
                <div class="param-head">
                  <label class="param-label" :for="`geo-${param.key}`">{{ param.label }}</label>
                  <span class="param-value">{{ geometryInputs[param.key] ?? param.default }} {{ param.unit }}</span>
                </div>
                <el-slider
                  :model-value="geometryInputs[param.key] ?? param.default"
                  :min="param.min"
                  :max="param.max"
                  :step="param.step"
                  :disabled="isLocked"
                  :format-tooltip="(v: number) => `${v} ${param.unit}`"
                  @update:model-value="(v: number | number[]) => onGeometryInput(param, v)"
                  @change="onGeometryChange"
                />
                <div class="param-input-row">
                  <el-input-number
                    :id="`geo-${param.key}`"
                    :model-value="geometryInputs[param.key] ?? param.default"
                    :min="param.min"
                    :max="param.max"
                    :step="param.step"
                    :precision="param.step < 1 ? 2 : 0"
                    size="small"
                    :disabled="isLocked"
                    controls-position="right"
                    style="width: 118px"
                    @change="(v: number | undefined) => { onGeometryInput(param, Number(v ?? param.default)); onGeometryChange() }"
                  />
                  <span class="unit">{{ param.unit }}</span>
                </div>
                <div class="applied-line" :class="{ differs: geometryDirty }">
                  已应用：{{ appliedGeometryText(param) }}
                </div>
              </div>

              <div v-if="geometryError" class="geometry-error" role="alert">
                <strong>这组尺寸暂时无法应用</strong>
                <span>{{ geometryError }}</span>
              </div>
              <div v-if="geometryMessage && !geometryDirty" class="geometry-ok" role="status">
                {{ geometryMessage }}
              </div>
              <div class="geometry-actions">
                <el-button
                  size="small"
                  type="primary"
                  :disabled="isLocked"
                  @click="applyGeometry(true)"
                >
                  应用几何参数
                </el-button>
                <el-button
                  v-if="geometryDirty && runtimeState?.motionSystem === 'kinematics'"
                  size="small"
                  text
                  :disabled="isLocked"
                  @click="refreshCurve"
                >
                  重算已应用曲线
                </el-button>
              </div>
            </section>
          </div>
        </div>
      </template>

      <main class="center-stack">
        <div class="viewport-area">
          <Asset3DViewer
            ref="viewerRef"
            :glb-path="previewMedia"
            :manifest="viewerManifest"
            :external-motion="true"
            hide-panels
            @loaded="onViewerLoaded"
          />
          <div v-if="runtimeState && !runtimeState.playable" class="solver-mask">
            <ErrorState
              title="当前机构不可播放"
              :message="runtimeState.scanError || runtimeState.error || '求解器尚未就绪，请先调整参数。'"
            />
          </div>
        </div>

        <div class="playback-bar">
          <div class="motion-controls">
            <el-button
              type="primary"
              size="small"
              :disabled="!runtimeState?.playable || isLocked"
              @click="togglePlay"
            >
              <el-icon><VideoPause v-if="runtimeState?.playing" /><VideoPlay v-else /></el-icon>
              {{ runtimeState?.playing ? '暂停' : '播放' }}
            </el-button>
            <el-button
              size="small"
              :disabled="!runtimeState?.playable || isLocked"
              @click="resetRun"
            >
              <el-icon><RefreshLeft /></el-icon> 复位
            </el-button>
            <template v-if="runtimeState?.motionSystem === 'kinematics'">
              <el-button
                size="small"
                :disabled="!runtimeState?.playable || isLocked"
                @click="stepRun(-1)"
              >
                <el-icon><DArrowLeft /></el-icon> -2°
              </el-button>
              <el-button
                size="small"
                :disabled="!runtimeState?.playable || isLocked"
                @click="stepRun(1)"
              >
                +2° <el-icon><DArrowRight /></el-icon>
              </el-button>
            </template>
            <span v-if="!runtimeState?.playable" class="blocked-reason">
              {{ runtimeState?.scanError || runtimeState?.error || '机构暂时无法运动' }}
            </span>
          </div>

          <div class="motion-readouts" aria-label="实时读数">
            <div class="readout">
              <span class="readout-label">输入转速</span>
              <b>{{ formatNumber(live?.inputRpm, 1) }} <small>r/min</small></b>
            </div>
            <div class="readout">
              <span class="readout-label">{{ driveLabel }}</span>
              <b>{{ formatNumber(live?.angleDeg, 1) }} <small>°</small></b>
            </div>
            <div class="readout">
              <span class="readout-label">运动周期</span>
              <b>{{ formatNumber(live?.period, 3) }} <small>s</small></b>
            </div>
            <div class="readout">
              <span class="readout-label">当前方向</span>
              <b>{{ (paramValues['playback_direction'] ?? directionParam?.default ?? 1) > 0 ? '正向' : '反向' }}</b>
            </div>
          </div>
        </div>

        <div v-if="runtimeState?.motionSystem === 'kinematics'" class="angle-bar">
          <label class="angle-label" for="exp-angle-slider">拖动{{ driveLabel }}</label>
          <el-slider
            id="exp-angle-slider"
            class="angle-slider"
            :model-value="live?.angleDeg ?? 0"
            :min="0"
            :max="360"
            :step="1"
            :disabled="!runtimeState?.playable || isLocked"
            :format-tooltip="(v: number) => `${v.toFixed(0)}°`"
            @update:model-value="onAngleInput"
          />
          <el-input-number
            :model-value="Math.round(live?.angleDeg ?? 0)"
            :min="0"
            :max="360"
            :step="1"
            size="small"
            :disabled="!runtimeState?.playable || isLocked"
            controls-position="right"
            style="width: 108px"
            @change="(v: number | undefined) => onAngleInput(Number(v ?? 0))"
          />
          <span class="angle-unit">°</span>
        </div>

        <section class="curve-dock" :class="{ collapsed: !curveOpen }" :style="{ height: curveOpen ? `${curveHeight}px` : '42px' }">
          <div
            v-if="curveOpen"
            class="curve-resizer"
            role="separator"
            aria-orientation="horizontal"
            aria-label="调整曲线区域高度"
            tabindex="0"
            @pointerdown="startCurveResize"
            @keydown="onCurveResizeKey"
          ></div>
          <header class="curve-head">
            <div class="curve-tabs" role="tablist" aria-label="结果视图">
              <button
                v-for="tab in curveTabs"
                :key="tab.key"
                type="button"
                role="tab"
                class="curve-tab"
                :class="{ active: curveTab === tab.key }"
                :aria-selected="curveTab === tab.key"
                @click="selectCurveTab(tab.key)"
              >
                {{ tab.label }}
              </button>
            </div>
            <div class="curve-head-right">
              <span v-if="curve" class="sample-note">
                真实采样 {{ curve.points.length }} 点 · 步长 {{ config.sampling?.angle_step ?? 2 }}°
              </span>
              <el-button text size="small" @click="curveOpen = !curveOpen">
                {{ curveOpen ? '收起曲线' : '展开曲线' }}
              </el-button>
            </div>
          </header>

          <div v-if="curveOpen" class="curve-body">
            <template v-if="curveTab === 'curve'">
              <ExperimentCurve
                v-if="curve"
                :points="curve.points"
                :x-label="curve.xLabel"
                :y-label="curve.yLabel"
                :x-unit="curve.xUnit"
                :y-unit="curve.yUnit"
                :failed="curve.failed"
                :clickable="curveClickable"
                :height="curveHeight - 80"
                title="完整周期曲线"
                @point-click="onCurvePointClick"
              />
              <EmptyState
                v-else
                title="暂无实验曲线"
                description="当前配置缺少可采样的输出定义，或模型尚未就绪。"
                tone="empty"
              />
              <p v-if="curve" class="curve-footnote">
                {{ curve.source === 'kinematics-solver'
                  ? '每个采样点由浏览器端约束求解器实际求解；曲线不插值、不跨越失败断点。'
                  : '按显式声明运动关系计算；曲线不填补缺失点。' }}
                <template v-if="geometryDirty || geometryError">
                  当前曲线对应上一组已应用几何：{{ geometryParams.map((p) => `${p.label} ${appliedGeometryText(p)}`).join('、') }}。
                </template>
                <template v-if="curveClickable && !isLocked">点击曲线采样点可定位到对应输入转角。</template>
              </p>
            </template>

            <template v-else-if="curveTab === 'trajectory'">
              <div v-if="trajectories.length" class="traj-grid">
                <div v-for="traj in trajectories" :key="traj.key" class="traj-card">
                  <div class="traj-title">{{ traj.label }} <span class="mm-muted">X/Y 同为 mm</span></div>
                  <ExperimentCurve
                    :points="traj.points"
                    x-label="x"
                    y-label="y"
                    x-unit="mm"
                    y-unit="mm"
                    color="#087E8B"
                    equal-aspect
                    :height="curveHeight - 104"
                  />
                </div>
              </div>
              <EmptyState v-else title="暂无运动轨迹" description="只有定义轨迹点的机构运动实验会显示这里。" tone="empty" />
            </template>

            <template v-else>
              <div class="data-tab">
                <div class="data-grid">
                  <div v-for="output in primaryOutputs" :key="output.key" class="data-cell">
                    <span class="data-label">{{ output.label }}</span>
                    <b class="mm-num">{{ formatNumber(output.value, 3) }} <small>{{ output.unit }}</small></b>
                  </div>
                  <div class="data-cell">
                    <span class="data-label">运动周期</span>
                    <b class="mm-num">{{ formatNumber(live?.period, 3) }} <small>s</small></b>
                  </div>
                  <div class="data-cell">
                    <span class="data-label">仿真时间</span>
                    <b class="mm-num">{{ formatNumber(live?.simTime, 2) }} <small>s</small></b>
                  </div>
                </div>
                <div class="snapshot-table-wrap">
                  <table class="snapshot-table">
                    <thead>
                      <tr><th>参数</th><th>当前输入</th><th>已应用</th></tr>
                    </thead>
                    <tbody>
                      <tr v-for="param in parameters" :key="param.key">
                        <td>{{ param.label }}</td>
                        <td class="mm-num">{{ param.binding.startsWith('geometry.') ? (geometryInputs[param.key] ?? param.default) : (paramValues[param.key] ?? param.default) }} {{ param.unit }}</td>
                        <td class="mm-num">{{ param.binding.startsWith('geometry.') ? appliedGeometryText(param) : `${paramValues[param.key] ?? param.default} ${param.unit}` }}</td>
                      </tr>
                    </tbody>
                  </table>
                </div>
                <p class="curve-footnote">
                  {{ config.model_binding.motion_system === 'kinematics' ? '数据来自浏览器端约束图求解器实时求解。' : '数据来自模型声明的运动关系（按输入转速比例计算）。' }}
                </p>
              </div>
            </template>
          </div>
        </section>
      </main>

      <template #right>
        <div class="record-dock">
          <nav class="record-nav" aria-label="实验记录步骤">
            <button
              v-for="(step, index) in flowSteps"
              :key="step.key"
              type="button"
              class="record-step"
              :class="{ active: activeStep === index }"
              :aria-current="activeStep === index ? 'step' : undefined"
              @click="activeStep = index"
            >
              <span class="step-num mm-mono">{{ index + 1 }}</span>
              {{ step.label }}
            </button>
          </nav>

          <div class="record-scroll">
            <div v-if="attemptError" class="attempt-alert" role="alert">{{ attemptError }}</div>

            <!-- 预测 -->
            <section v-show="activeStep === 0" class="record-pane">
              <h3>实验预测</h3>
              <p class="pane-tip">先根据实验原理填写预测，再调节参数验证。客观题提交后自动比对，文字题由教师评阅。</p>
              <p v-if="!predictionQuestions.length" class="pane-empty">本实验未设置预测问题。</p>
              <div v-for="(q, index) in predictionQuestions" :key="q.key" class="question-item">
                <label class="question-title">{{ index + 1 }}. {{ q.prompt }}</label>
                <el-input
                  v-if="q.type === 'number'"
                  v-model="predictionAnswers[q.key]"
                  type="number"
                  size="small"
                  :placeholder="answerPlaceholder(q)"
                  :disabled="isLocked"
                  @input="scheduleAutosave"
                />
                <el-radio-group
                  v-else-if="q.type === 'choice'"
                  v-model="predictionAnswers[q.key]"
                  class="choice-group"
                  :disabled="isLocked"
                  @change="scheduleAutosave"
                >
                  <el-radio v-for="opt in q.options ?? []" :key="opt" :value="opt">{{ opt }}</el-radio>
                </el-radio-group>
                <el-input
                  v-else
                  v-model="predictionAnswers[q.key]"
                  type="textarea"
                  :rows="2"
                  size="small"
                  :placeholder="answerPlaceholder(q)"
                  :disabled="isLocked"
                  @input="scheduleAutosave"
                />
              </div>
            </section>

            <!-- 操作 -->
            <section v-show="activeStep === 1" class="record-pane">
              <h3>参数操作</h3>
              <p class="pane-tip">在左侧调整实时参数；播放、暂停、复位、单步与转角拖动都在中央播放条。几何尺寸需要「应用几何参数」后才会重建模型与曲线。</p>
              <div class="operation-grid">
                <div class="op-cell">
                  <span>当前输入转速</span>
                  <b>{{ formatNumber(live?.inputRpm, 1) }} r/min</b>
                </div>
                <div class="op-cell">
                  <span>方向 / 播放速度</span>
                  <b>{{ (paramValues['playback_direction'] ?? 1) > 0 ? '正向' : '反向' }} / {{ paramValues['playback_speed'] ?? 1 }}×</b>
                </div>
                <div class="op-cell">
                  <span>当前输入转角</span>
                  <b>{{ formatNumber(live?.angleDeg, 1) }}°</b>
                </div>
                <div class="op-cell">
                  <span>运动周期</span>
                  <b>{{ formatNumber(live?.period, 3) }} s</b>
                </div>
              </div>

              <template v-if="geometryParams.length">
                <h4 class="record-sub">几何参数：当前输入 / 已应用</h4>
                <div v-for="param in geometryParams" :key="`op-${param.key}`" class="compare-row" :class="{ differs: geometryDirty }">
                  <span>{{ param.label }}</span>
                  <span class="mm-num">{{ geometryInputs[param.key] ?? param.default }} {{ param.unit }}</span>
                  <span class="mm-num applied">已应用 {{ appliedGeometryText(param) }}</span>
                </div>
                <el-button
                  v-if="geometryDirty"
                  size="small"
                  type="primary"
                  plain
                  :disabled="isLocked"
                  @click="applyGeometry(true)"
                >
                  应用几何参数
                </el-button>
                <p v-if="geometryDirty || geometryError" class="pane-note">
                  当前曲线仍对应上一组已应用几何，直到新的尺寸组合通过机构整周求解。
                </p>
              </template>
              <p v-else class="pane-note">本实验的模型几何尺寸固定，不提供几何参数调整。</p>
            </section>

            <!-- 观察 -->
            <section v-show="activeStep === 2" class="record-pane">
              <h3>结果观察</h3>
              <p class="pane-tip">运行到关键位置（如滑块最右端或摇杆极限位置）时，填写说明并保存当前机构状态。</p>
              <div class="obs-form">
                <el-input
                  v-model="observationLabel"
                  size="small"
                  placeholder="观察点名称（可选）"
                  :disabled="isLocked || previewMode"
                />
                <el-input
                  v-model="observationNote"
                  type="textarea"
                  :rows="2"
                  size="small"
                  placeholder="观察说明，例如：曲柄 0° 时滑块位于最右端 500 mm"
                  :disabled="isLocked || previewMode"
                />
                <el-button
                  size="small"
                  type="primary"
                  :loading="addingObservation"
                  :disabled="isLocked || !attempt || previewMode"
                  @click="saveObservation"
                >
                  保存当前观察
                </el-button>
              </div>
              <p v-if="previewMode" class="pane-note">教师预览模式不保存观察记录。</p>
              <p v-else-if="!attempt" class="pane-note">未创建实验记录，不能保存观察。</p>
              <div v-if="observations.length" class="saved-observations">
                <div v-for="entry in observations" :key="entry.index" class="obs-item">
                  <div class="obs-head">
                    <b>{{ entry.label || `观察 ${entry.index}` }}</b>
                    <span v-if="entry.angle !== null && entry.angle !== undefined">{{ formatNumber(entry.angle, 1) }}°</span>
                  </div>
                  <div class="obs-note">{{ entry.note }}</div>
                  <div v-if="entry.outputs && Object.keys(entry.outputs).length" class="obs-outputs">
                    <span v-for="(val, key) in entry.outputs" :key="key">{{ key }}: {{ formatNumber(Number(val), 2) }}</span>
                  </div>
                </div>
              </div>
              <p v-else class="pane-empty">还没有保存的观察记录。</p>
            </section>

            <!-- 分析 -->
            <section v-show="activeStep === 3" class="record-pane">
              <h3>实验分析</h3>
              <p class="pane-tip">结合曲线、实时数据和观察记录回答问题；提交后保留完整报告，自动评分与教师最终成绩分别展示。</p>

              <div v-if="submitted && attempt" class="result-banner" role="status">
                <div class="result-title">实验记录 #{{ attempt.id }} 已提交</div>
                <div v-if="attempt.score !== null" class="result-line">客观题自动评分：<b>{{ formatNumber(attempt.score, 1) }}</b></div>
                <div v-else class="result-line">未设置客观自动评分，等待教师评阅。</div>
                <div v-if="attempt.teacher_score !== null" class="result-line">教师最终成绩：<b>{{ formatNumber(attempt.teacher_score, 1) }}</b></div>
                <div v-if="attempt.teacher_feedback" class="result-line">教师评语：{{ attempt.teacher_feedback }}</div>
                <el-button v-if="!previewMode" size="small" @click="goHistory">查看实验记录</el-button>
              </div>

              <p v-if="!analysisQuestions.length" class="pane-empty">本实验未设置分析问题。</p>
              <div v-for="(q, index) in analysisQuestions" :key="q.key" class="question-item">
                <label class="question-title">{{ index + 1 }}. {{ q.prompt }}</label>
                <el-input
                  v-if="q.type === 'number'"
                  v-model="analysisAnswers[q.key]"
                  type="number"
                  size="small"
                  :placeholder="answerPlaceholder(q)"
                  :disabled="isLocked"
                  @input="scheduleAutosave"
                />
                <el-radio-group
                  v-else-if="q.type === 'choice'"
                  v-model="analysisAnswers[q.key]"
                  class="choice-group"
                  :disabled="isLocked"
                  @change="scheduleAutosave"
                >
                  <el-radio v-for="opt in q.options ?? []" :key="opt" :value="opt">{{ opt }}</el-radio>
                </el-radio-group>
                <el-input
                  v-else
                  v-model="analysisAnswers[q.key]"
                  type="textarea"
                  :rows="3"
                  size="small"
                  :placeholder="answerPlaceholder(q)"
                  :disabled="isLocked"
                  @input="scheduleAutosave"
                />
              </div>

              <div v-if="submitted && scoreDetail?.items?.length" class="score-detail">
                <div class="score-detail-title">客观题自动比对明细</div>
                <el-table :data="scoreDetail.items" size="small" border>
                  <el-table-column label="问题" prop="key" min-width="90" />
                  <el-table-column label="作答" prop="given" min-width="80" />
                  <el-table-column label="结果" width="70">
                    <template #default="{ row }">
                      <StatusBadge
                        :label="row.correct === true ? '正确' : row.correct === false ? '错误' : '待评'"
                        :tone="row.correct === true ? 'success' : row.correct === false ? 'danger' : 'info'"
                        size="small"
                      />
                    </template>
                  </el-table-column>
                </el-table>
              </div>

              <div v-if="!previewMode && attempt && !submitted" class="submit-bar">
                <p class="pane-note">提交前会先保存当前进度；提交后本次记录不可再修改。如教学任务允许多次提交，可新建实验记录。</p>
                <el-button type="primary" :loading="submitting" :disabled="isLocked" @click="submitExperiment">
                  <el-icon><DocumentChecked /></el-icon> 提交实验报告
                </el-button>
              </div>
              <p v-else-if="previewMode" class="pane-note">教师预览模式不生成学生提交记录。</p>
            </section>
          </div>
        </div>
      </template>
    </EngineeringLayout>
  </div>
</template>

<style scoped>
.exp-workspace {
  height: 100%;
  min-height: 0;
  background: var(--mm-bg);
}

.exp-state {
  padding: 24px;
  max-width: 720px;
  margin: 0 auto;
}

.exp-header {
  width: 100%;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.exp-header-left,
.exp-header-right {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  min-width: 0;
}

.exp-title {
  font-size: 14.5px;
  font-weight: 600;
  color: var(--mm-text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 320px;
}

.header-note {
  font-size: 12px;
  color: var(--mm-text-muted);
}

.header-note.warning {
  color: var(--mm-warning);
}

/* 左侧参数 */
.params-dock {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
}

.params-scroll {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 4px 12px 18px;
}

.param-section {
  padding: 12px 0;
  border-bottom: 1px solid var(--el-border-color-lighter);
}

.param-section:last-child {
  border-bottom: none;
}

.param-section h3,
.record-pane h3 {
  margin: 0 0 8px;
  font-size: 13.5px;
  font-weight: 600;
  color: var(--mm-text);
}

.param-section-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 4px;
}

.param-section-head h3 {
  margin: 0;
}

.param-hint {
  font-size: 11.5px;
  color: var(--mm-text-muted);
}

.goal-text {
  margin: 0 0 8px;
  font-size: 12.5px;
  line-height: 1.65;
  color: var(--mm-text-secondary);
  white-space: pre-wrap;
}

.kp-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.kp-tags :deep(.el-tag) {
  max-width: 100%;
  white-space: normal;
  height: auto;
  line-height: 1.5;
}

.preview-note {
  margin-top: 8px;
  padding: 7px 8px;
  border-radius: 6px;
  border: 1px solid var(--mm-info-border);
  background: var(--mm-info-bg);
  color: var(--mm-info);
  font-size: 12px;
  line-height: 1.55;
}

.param-block {
  padding: 8px 0 10px;
  border-top: 1px dashed var(--el-border-color-lighter);
}

.param-block:first-of-type {
  border-top: none;
}

.param-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
}

.param-label {
  font-size: 12.5px;
  font-weight: 500;
  color: var(--mm-text);
}

.param-value {
  font-size: 12px;
  color: var(--mm-text-secondary);
  font-variant-numeric: tabular-nums;
}

.param-input-row {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.unit {
  font-size: 11.5px;
  color: var(--mm-text-muted);
}

.range-note {
  margin-left: auto;
  font-size: 11px;
  color: var(--mm-text-muted);
  font-variant-numeric: tabular-nums;
}

.applied-line {
  margin-top: 2px;
  font-size: 11.5px;
  color: var(--mm-text-muted);
  font-variant-numeric: tabular-nums;
}

.applied-line.differs {
  color: var(--mm-warning);
  font-weight: 500;
}

.dirty-tag,
.applied-tag {
  font-size: 11px;
  padding: 1px 7px;
  border-radius: 999px;
  border: 1px solid;
}

.dirty-tag {
  background: var(--mm-warning-bg);
  border-color: var(--mm-warning-border);
  color: var(--mm-warning);
}

.applied-tag {
  background: var(--mm-success-bg);
  border-color: var(--mm-success-border);
  color: var(--mm-success);
}

.geometry-error {
  display: flex;
  flex-direction: column;
  gap: 2px;
  margin: 8px 0;
  padding: 8px 9px;
  border-radius: 6px;
  border: 1px solid var(--mm-danger-border);
  background: var(--mm-danger-bg);
  color: var(--mm-danger);
  font-size: 12px;
  line-height: 1.55;
}

.geometry-error strong {
  font-weight: 600;
}

.geometry-ok {
  margin: 8px 0;
  padding: 7px 9px;
  border-radius: 6px;
  border: 1px solid var(--mm-success-border);
  background: var(--mm-success-bg);
  color: var(--mm-success);
  font-size: 12px;
  line-height: 1.55;
}

.geometry-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

/* 中央画布与播放控制 */
.center-stack {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  background: var(--mm-canvas-bg);
}

.viewport-area {
  position: relative;
  flex: 1;
  min-height: 160px;
  display: flex;
  overflow: hidden;
}

.viewport-area > :deep(.viewer) {
  flex: 1;
  min-width: 0;
}

.solver-mask {
  position: absolute;
  inset: 12px;
  display: flex;
  align-items: center;
  justify-content: center;
  pointer-events: none;
}

.solver-mask :deep(.error-state) {
  pointer-events: auto;
  max-width: 420px;
}

.playback-bar {
  flex: none;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding: 7px 12px;
  background: var(--mm-surface);
  border-top: 1px solid var(--mm-border);
  border-bottom: 1px solid var(--mm-border);
}

.motion-controls {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.motion-controls :deep(.el-button) {
  padding: 5px 9px;
}

.blocked-reason {
  font-size: 12px;
  color: var(--mm-warning);
  max-width: 260px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.motion-readouts {
  display: flex;
  align-items: center;
  gap: 14px;
  flex-wrap: wrap;
}

.readout {
  display: flex;
  flex-direction: column;
  line-height: 1.3;
}

.readout-label {
  font-size: 11px;
  color: var(--mm-text-muted);
}

.readout b {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--mm-text);
  font-variant-numeric: tabular-nums;
}

.readout small {
  font-size: 10.5px;
  font-weight: 400;
  color: var(--mm-text-muted);
}

.angle-bar {
  flex: none;
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 4px 12px 6px;
  background: var(--mm-surface);
  border-bottom: 1px solid var(--mm-border);
}

.angle-label {
  flex: none;
  font-size: 12px;
  color: var(--mm-text-secondary);
}

.angle-slider {
  flex: 1;
  margin: 0 6px;
}

.angle-unit {
  font-size: 12px;
  color: var(--mm-text-muted);
}

/* 曲线停靠区 */
.curve-dock {
  position: relative;
  flex: none;
  display: flex;
  flex-direction: column;
  min-height: 42px;
  background: var(--mm-surface);
  border-top: 1px solid var(--mm-border);
  overflow: hidden;
}

.curve-resizer {
  position: absolute;
  top: -3px;
  left: 0;
  right: 0;
  height: 7px;
  cursor: row-resize;
  z-index: 8;
}

.curve-resizer::after {
  content: '';
  position: absolute;
  left: 50%;
  top: 2px;
  width: 40px;
  height: 3px;
  margin-left: -20px;
  border-radius: 2px;
  background: var(--mm-border);
}

.curve-resizer:hover::after,
.curve-resizer:focus-visible::after {
  background: var(--mm-primary);
}

.curve-head {
  flex: none;
  height: 42px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 0 10px 0 12px;
  border-bottom: 1px solid var(--mm-border);
  flex-wrap: wrap;
}

.curve-tabs {
  display: flex;
  align-items: center;
  gap: 2px;
}

.curve-tab {
  border: none;
  background: transparent;
  border-radius: 5px;
  padding: 4px 9px;
  font-size: 12.5px;
  font-weight: 500;
  color: var(--mm-text-secondary);
  cursor: pointer;
}

.curve-tab:hover {
  background: var(--mm-hover-bg);
  color: var(--mm-text);
}

.curve-tab.active {
  background: var(--mm-primary-soft);
  color: var(--mm-primary-active);
  font-weight: 600;
}

.curve-head-right {
  display: flex;
  align-items: center;
  gap: 8px;
}

.sample-note {
  font-size: 11.5px;
  color: var(--mm-text-muted);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.curve-body {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: 8px 12px 10px;
}

.curve-footnote {
  margin: 4px 0 0;
  font-size: 11.5px;
  line-height: 1.55;
  color: var(--mm-text-muted);
}

.traj-grid {
  display: flex;
  flex-wrap: wrap;
  gap: 14px;
  align-items: flex-start;
}

.traj-card {
  flex: 1 1 220px;
  max-width: 320px;
}

.traj-title {
  font-size: 12px;
  font-weight: 600;
  margin-bottom: 2px;
}

.data-tab {
  display: flex;
  gap: 16px;
  align-items: flex-start;
  flex-wrap: wrap;
}

.data-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(120px, 1fr));
  gap: 6px;
  flex: 1 1 300px;
}

.data-cell {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 6px 8px;
  border: 1px solid var(--mm-border);
  border-radius: 6px;
  background: var(--mm-surface-subtle);
}

.data-label {
  font-size: 11px;
  color: var(--mm-text-muted);
}

.data-cell b {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--mm-text);
}

.data-cell small {
  font-weight: 400;
  color: var(--mm-text-muted);
}

.snapshot-table-wrap {
  flex: 1 1 280px;
  overflow-x: auto;
  border: 1px solid var(--mm-border);
  border-radius: 6px;
  max-height: 100%;
}

.snapshot-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12px;
}

.snapshot-table th,
.snapshot-table td {
  padding: 4px 8px;
  border-bottom: 1px solid var(--el-border-color-lighter);
  text-align: left;
  white-space: nowrap;
}

.snapshot-table th {
  background: var(--mm-surface-subtle);
  font-weight: 600;
  color: var(--mm-text-secondary);
}

/* 右侧实验记录 */
.record-dock {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
}

.record-nav {
  flex: none;
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  border-bottom: 1px solid var(--mm-border);
  padding: 6px 8px;
  gap: 4px;
  background: var(--mm-surface);
}

.record-step {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
  border: 1px solid transparent;
  background: transparent;
  border-radius: 5px;
  padding: 5px 2px;
  font-size: 12px;
  color: var(--mm-text-secondary);
  cursor: pointer;
}

.record-step:hover {
  background: var(--mm-hover-bg);
  color: var(--mm-text);
}

.record-step.active {
  background: var(--mm-primary-soft);
  border-color: var(--mm-selected-border);
  color: var(--mm-primary-active);
  font-weight: 600;
}

.step-num {
  font-size: 11px;
}

.record-scroll {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 12px 14px 20px;
}

.record-pane h3 {
  margin-bottom: 4px;
}

.pane-tip {
  margin: 0 0 12px;
  font-size: 12px;
  line-height: 1.6;
  color: var(--mm-text-muted);
}

.pane-note {
  margin: 8px 0 0;
  font-size: 12px;
  line-height: 1.6;
  color: var(--mm-text-secondary);
}

.pane-empty {
  margin: 12px 0;
  font-size: 12.5px;
  color: var(--mm-text-muted);
}

.attempt-alert {
  margin-bottom: 10px;
  padding: 8px 9px;
  border-radius: 6px;
  border: 1px solid var(--mm-warning-border);
  background: var(--mm-warning-bg);
  color: var(--mm-warning);
  font-size: 12px;
  line-height: 1.55;
}

.question-item {
  margin-bottom: 12px;
}

.question-title {
  display: block;
  margin-bottom: 5px;
  font-size: 12.5px;
  line-height: 1.55;
  color: var(--mm-text);
  font-weight: 500;
}

.choice-group {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 2px;
}

.operation-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 6px;
  margin-bottom: 10px;
}

.op-cell {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 6px 8px;
  border: 1px solid var(--mm-border);
  border-radius: 6px;
  background: var(--mm-surface-subtle);
}

.op-cell span {
  font-size: 11px;
  color: var(--mm-text-muted);
}

.op-cell b {
  font-size: 12px;
  color: var(--mm-text);
  font-variant-numeric: tabular-nums;
}

.record-sub {
  margin: 12px 0 6px;
  font-size: 12.5px;
  font-weight: 600;
}

.compare-row {
  display: grid;
  grid-template-columns: 1fr auto auto;
  gap: 6px;
  align-items: baseline;
  padding: 4px 0;
  font-size: 12px;
  border-bottom: 1px dashed var(--el-border-color-lighter);
}

.compare-row .applied {
  color: var(--mm-text-muted);
}

.compare-row.differs .applied {
  color: var(--mm-warning);
  font-weight: 500;
}

.obs-form {
  display: flex;
  flex-direction: column;
  gap: 7px;
}

.saved-observations {
  margin-top: 12px;
  display: flex;
  flex-direction: column;
  gap: 7px;
}

.obs-item {
  padding: 7px 8px;
  border: 1px solid var(--mm-border);
  border-radius: 6px;
  background: var(--mm-surface-subtle);
}

.obs-head {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  font-size: 12px;
}

.obs-note {
  margin-top: 2px;
  font-size: 12px;
  line-height: 1.55;
  color: var(--mm-text-secondary);
  white-space: pre-wrap;
}

.obs-outputs {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 8px;
  margin-top: 4px;
  font-size: 11px;
  color: var(--mm-text-muted);
  font-variant-numeric: tabular-nums;
}

.result-banner {
  display: flex;
  flex-direction: column;
  gap: 4px;
  margin-bottom: 12px;
  padding: 9px 10px;
  border-radius: 6px;
  border: 1px solid var(--mm-success-border);
  background: var(--mm-success-bg);
  color: var(--mm-success);
  font-size: 12px;
  line-height: 1.55;
}

.result-title {
  font-weight: 600;
}

.result-line b {
  font-variant-numeric: tabular-nums;
}

.score-detail {
  margin-top: 12px;
}

.score-detail-title {
  margin-bottom: 6px;
  font-size: 12.5px;
  font-weight: 600;
}

.submit-bar {
  margin-top: 16px;
  padding-top: 12px;
  border-top: 1px solid var(--mm-border);
}

.submit-bar .el-button {
  width: 100%;
  margin-top: 8px;
}

@media (max-width: 1100px) {
  .motion-readouts {
    gap: 8px;
  }
  .sample-note {
    display: none;
  }
}

@media (max-width: 760px) {
  .curve-head {
    height: 42px;
  }
  .motion-readouts {
    width: 100%;
    justify-content: space-between;
  }
  .operation-grid {
    grid-template-columns: 1fr;
  }
}
</style>
