<script setup lang="ts">
/**
 * 虚拟实验工作区：左侧控制/教学流程，中央真实三维机构，右侧实时数据/曲线，
 * 底部四步教学流程（预测 → 参数操作 → 结果观察 → 实验分析）。
 *
 * 实时运动与曲线全部在浏览器端由 ExperimentRuntime 驱动：
 * kinematics 资产走约束图求解器，motions 资产走声明式运动关系，二者不混用。
 */
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import Asset3DViewer from '@/components/Asset3DViewer.vue'
import ExperimentCurve from '@/components/ExperimentCurve.vue'
import * as api from '@/api/experiments'
import type {
  ExperimentAttempt,
  ExperimentConfig,
  ExperimentPayload,
  ExperimentParameterConfig,
  ExperimentQuestion,
} from '@/api/experiments'
import { mediaUrl } from '@/utils/media'
import { formatDateTime } from '@/utils/format'
import { ExperimentRuntime, type RuntimeLive, type RuntimeState } from '@/experiments/runtime'

const route = useRoute()
const router = useRouter()
const experimentId = computed(() => Number(route.params.experimentId))
const taskId = computed(() => {
  const raw = route.query.taskId
  const value = Array.isArray(raw) ? raw[0] : raw
  return value ? Number(value) : null
})
const resumeAttemptId = computed(() => {
  const raw = route.query.attemptId
  const value = Array.isArray(raw) ? raw[0] : raw
  return value ? Number(value) : null
})
const previewMode = computed(() => String(route.query.preview ?? '') === '1')

const meta = ref<ExperimentPayload | null>(null)
const loading = ref(true)
const loadError = ref('')
const viewerRef = ref<any>(null)

const runtime = ref<ExperimentRuntime | null>(null)
const runtimeState = ref<RuntimeState | null>(null)
const live = ref<RuntimeLive | null>(null)
const paramValues = reactive<Record<string, number>>({})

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

let autosaveTimer: number | undefined
let geometryTimer: number | undefined
let uiReady = false
let resumeAttempt: ExperimentAttempt | null = null
// 恢复旧记录时优先使用记录创建时的配置快照，配置升级后仍按原版本解释与保存。
const resumeConfig = ref<ExperimentConfig | null>(null)

const config = computed(
  () => resumeConfig.value ?? meta.value?.config ?? null,
)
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
const isLocked = computed(() => submitted.value)
const previewMedia = computed(() => mediaUrl(meta.value?.asset_glb_path ?? ''))
// 通用实验步骤（不再依赖每个实验的 guide.steps / guide.instructions 教学文案）
const genericSteps = [
  '在「实验预测」中先提交你的预测答案。',
  '在左侧「参数控制」中调整输入转速、方向与播放速度；如支持几何参数，修改后应用几何参数重建模型。',
  '播放、暂停、单步或拖动转角观察机构运动，在「结果观察」中记录关键位置数据。',
  '结合右侧实时数据与完整周期曲线完成「实验分析」，提交实验报告。',
]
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
    const labels = meta.value?.asset?.manifest?.nodes ?? {}
    return labels[driver ?? '']?.label || driver || '输入构件'
  }
  return '曲柄转角'
})
const primaryOutputs = computed(() => live.value?.outputLabels ?? [])
const motorDirection = computed({
  get: () => paramValues['playback_direction'] ?? 1,
  set: (value: number) => setDirection(value),
})
const speedParam = computed(() =>
  parameters.value.find((p) => p.binding === 'playback.speed') ?? null,
)
const directionParam = computed(() =>
  parameters.value.find((p) => p.binding === 'driver.direction') ?? null,
)
const angleParam = computed(() =>
  parameters.value.find((p) => p.binding === 'driver.angle') ?? null,
)
const liveParams = computed(() =>
  parameters.value.filter((p) => !p.binding.startsWith('geometry.')),
)
const geometryParams = computed(() =>
  parameters.value.filter((p) => p.binding.startsWith('geometry.')),
)

// ---------------------------------------------------------------------------
// 加载
// ---------------------------------------------------------------------------

onMounted(async () => {
  loading.value = true
  try {
    const loaded = await api.getExperiment(experimentId.value)
    if (resumeAttemptId.value) {
      try {
        resumeAttempt = await api.getAttempt(resumeAttemptId.value)
        if (resumeAttempt?.experiment_id === experimentId.value) {
          resumeConfig.value = resumeAttempt.config_snapshot ?? null
        }
      } catch (error) {
        attemptError.value = `读取实验记录失败：${(error as Error).message}`
      }
    }
    meta.value = loaded
    const initCfg = resumeConfig.value ?? loaded.config
    for (const q of initCfg?.parameters ?? []) paramValues[q.key] = q.default
  } catch (error) {
    loadError.value = (error as Error).message || '实验加载失败'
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
  live.value = instance.getLive()
  void setupAttempt(instance)
}

let setupStarted = false
async function setupAttempt(instance: ExperimentRuntime): Promise<void> {
  if (setupStarted) return
  setupStarted = true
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
    } else {
      scheduleAutosave()
    }
  } catch (error) {
    attemptError.value = (error as Error).message || '创建实验记录失败'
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
    } else {
      try {
        instance.setParameter(param.key, value)
      } catch {
        // 配置版本变化后旧参数可能已不在范围内：忽略并保持默认值
      }
    }
  }
  if (Object.keys(geometry).length) {
    try {
      instance.commitGeometry(geometry)
    } catch {
      // 保持默认几何
    }
  }
}

onBeforeUnmount(() => {
  if (autosaveTimer) window.clearTimeout(autosaveTimer)
  if (geometryTimer) window.clearTimeout(geometryTimer)
  runtime.value?.destroy()
  runtime.value = null
})

// ---------------------------------------------------------------------------
// 运动控制
// ---------------------------------------------------------------------------

function togglePlay(): void {
  runtime.value?.toggle()
}

function resetRun(): void {
  runtime.value?.reset()
  if (attempt.value && !submitted.value) scheduleAutosave()
}

function stepRun(dir: 1 | -1): void {
  if (runtimeState.value?.motionSystem !== 'kinematics') return
  runtime.value?.step(dir, 2)
  if (attempt.value && !submitted.value) scheduleAutosave()
}

function onAngleInput(value: number | number[]): void {
  const deg = Array.isArray(value) ? value[0] : value
  runtime.value?.setAngle(deg)
}

function setDirection(value: number): void {
  const param = directionParam.value
  if (!param || isLocked.value) return
  try {
    runtime.value?.setParameter(param.key, value)
  } catch (error) {
    ElMessage.warning((error as Error).message)
  }
}

function onLiveParamInput(param: ExperimentParameterConfig, value: number | number[]): void {
  const next = Array.isArray(value) ? value[0] : value
  if (!Number.isFinite(next)) return
  try {
    runtime.value?.setParameter(param.key, next)
    paramValues[param.key] = next
  } catch (error) {
    ElMessage.warning((error as Error).message)
    if (runtimeState.value) Object.assign(paramValues, runtimeState.value.params)
  }
}

function onGeometryInput(param: ExperimentParameterConfig, value: number | number[]): void {
  const next = Array.isArray(value) ? value[0] : value
  if (!Number.isFinite(next)) return
  paramValues[param.key] = next
  try {
    runtime.value?.setParameter(param.key, next)
  } catch (error) {
    ElMessage.warning((error as Error).message)
  }
}

function onGeometryChange(): void {
  if (geometryTimer) window.clearTimeout(geometryTimer)
  geometryTimer = window.setTimeout(() => applyGeometry(false), 140)
}

function applyGeometry(notify = true): void {
  if (geometryTimer) {
    window.clearTimeout(geometryTimer)
    geometryTimer = undefined
  }
  if (!runtime.value) return
  const ok = runtime.value.commitGeometry()
  const state = runtime.value.getState()
  runtimeState.value = state
  Object.assign(paramValues, state.params)
  if (ok) {
    if (notify) ElMessage.success('几何参数已应用，机构与曲线已按新尺寸重建')
    scheduleAutosave()
  } else if (notify || state.geometryError) {
    ElMessage.warning(state.geometryError || state.scanError || '几何参数无效')
  }
}

function refreshCurve(): void {
  runtime.value?.resampleCurve()
  ElMessage.success('已按当前几何重新采样完整周期')
}

// ---------------------------------------------------------------------------
// 保存 / 观察 / 提交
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
  if (!uiReady || previewMode.value || !attempt.value || submitted.value) return
  saveStatus.value = 'pending'
  if (autosaveTimer) window.clearTimeout(autosaveTimer)
  autosaveTimer = window.setTimeout(() => {
    void doAutosave()
  }, 900)
}

async function doAutosave(): Promise<void> {
  if (!attempt.value || submitted.value) return
  saveStatus.value = 'saving'
  try {
    await api.saveAttempt(attempt.value.id, buildSavePayload())
    saveStatus.value = 'saved'
  } catch {
    saveStatus.value = 'error'
  }
}

async function manualSave(): Promise<void> {
  if (!attempt.value) return
  if (autosaveTimer) window.clearTimeout(autosaveTimer)
  await doAutosave()
  if (saveStatus.value === 'saved') ElMessage.success('实验进度已保存')
}

async function saveObservation(): Promise<void> {
  if (!attempt.value || submitted.value) return
  if (!observationNote.value.trim()) {
    ElMessage.warning('请先填写观察说明')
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
    ElMessage.success('观察记录已保存')
  } finally {
    addingObservation.value = false
  }
}

async function submitExperiment(): Promise<void> {
  if (!attempt.value || submitted.value) return
  submitting.value = true
  if (autosaveTimer) window.clearTimeout(autosaveTimer)
  try {
    const payload = buildSavePayload()
    payload.observation_data = attempt.value.observation_data || { entries: [] }
    const result = await api.submitAttempt(attempt.value.id, payload)
    attempt.value = result
    submitResult.value = result
    activeStep.value = 3
    saveStatus.value = 'saved'
    ElMessage.success('实验报告已提交')
  } catch (error) {
    ElMessage.error((error as Error).message || '提交实验失败')
  } finally {
    submitting.value = false
  }
}

const backLabel = computed(() => {
  const from = String(route.query.from ?? '')
  if (from === 'model') return '返回模型'
  if (from === 'chapter') return '返回章节'
  if (from === 'task') return '返回我的任务'
  if (from === 'history') return '返回我的实验'
  if (from === 'manage') return '返回实验管理'
  return '返回实验目录'
})

function backToCenter(): void {
  const from = String(route.query.from ?? '')
  const assetId = String(route.query.assetId ?? '')
  if (from === 'model' && assetId) {
    const query: Record<string, string> = {}
    if (route.query.courseUuid) query.courseUuid = String(route.query.courseUuid)
    if (route.query.kpId) query.kpId = String(route.query.kpId)
    if (route.query.modelQ) query.q = String(route.query.modelQ)
    if (route.query.modelCategory) query.category = String(route.query.modelCategory)
    void router.push({ name: 'tc-model-detail', params: { assetId }, query })
    return
  }
  if (from === 'chapter' && route.query.courseUuid && route.query.kpId) {
    void router.push({
      name: 'chapter-learn',
      params: {
        courseUuid: String(route.query.courseUuid),
        knowledgePointId: String(route.query.kpId),
      },
    })
    return
  }
  if (from === 'task') {
    void router.push({ name: 'my-tasks' })
    return
  }
  if (from === 'history') {
    void router.push({ name: 'tc-history' })
    return
  }
  if (from === 'manage') {
    void router.push({ name: 'tc-manage-experiments' })
    return
  }
  if (from === 'catalog' && window.history.state?.back) {
    router.back()
    return
  }
  void router.push({ name: 'tc-experiments' })
}

function goHistory(): void {
  router.push({ name: 'tc-history' })
}

function formatNumber(value: number | null | undefined, digits = 2): string {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return '—'
  return Number(value).toFixed(digits)
}

function outputDisplay(key: string): string {
  const item = primaryOutputs.value.find((o) => o.key === key)
  return formatNumber(item?.value ?? null, 3)
}

function answerPlaceholder(q: ExperimentQuestion): string {
  if (q.type === 'number') return q.unit ? `请输入数值（${q.unit}）` : '请输入数值'
  return '请输入你的答案'
}
</script>

<template>
  <div class="exp-workspace" v-loading="loading">
    <div v-if="loadError" class="exp-error">
      <el-result icon="error" title="实验加载失败" :sub-title="loadError">
        <template #extra>
          <el-button type="primary" @click="backToCenter">{{ backLabel }}</el-button>
        </template>
      </el-result>
    </div>

    <template v-else-if="meta && config">
      <!-- 顶栏 -->
      <header class="exp-header">
        <div class="exp-header-left">
          <el-button text size="small" @click="backToCenter">
            <el-icon><ArrowLeft /></el-icon> {{ backLabel }}
          </el-button>
          <span class="exp-title">{{ meta.title }}</span>
          <el-tag size="small" effect="dark" :type="meta.experiment_type === 'transmission' ? 'warning' : 'primary'">
            {{ meta.experiment_type === 'transmission' ? '传动关系实验' : meta.experiment_type === 'kinematics' ? '机构运动实验' : meta.experiment_type }}
          </el-tag>
          <el-tag v-if="previewMode" size="small" type="info">教师预览</el-tag>
          <el-tag v-if="taskId" size="small" type="success">教学任务实验</el-tag>
          <el-tag size="small" type="info">配置 v{{ meta.config_version }}</el-tag>
        </div>
        <div class="exp-header-right">
          <span v-if="!previewMode" class="save-status" :class="saveStatus">
            <template v-if="!attempt && creatingAttempt">正在创建实验记录…</template>
            <template v-else-if="!attempt">未关联实验记录</template>
            <template v-else-if="submitted">已提交《实验记录 #{{ attempt.id }}》</template>
            <template v-else-if="saveStatus === 'pending'">待保存…</template>
            <template v-else-if="saveStatus === 'saving'">保存中…</template>
            <template v-else-if="saveStatus === 'saved'">进度已自动保存</template>
            <template v-else-if="saveStatus === 'error'">保存失败</template>
            <template v-else>实验记录 #{{ attempt.id }}</template>
          </span>
          <el-button v-if="!previewMode && attempt" size="small" :disabled="submitted" @click="manualSave">
            保存进度
          </el-button>
          <el-button size="small" @click="goHistory">我的实验记录</el-button>
        </div>
      </header>

      <el-alert
        v-if="attemptError"
        class="attempt-alert"
        type="warning"
        :closable="false"
        show-icon
        :title="attemptError"
      />

      <!-- 主体三栏 -->
      <div class="exp-body">
        <!-- 左栏：目标 / 参数 / 步骤 -->
        <aside class="panel left-panel">
          <div class="panel-section">
            <h3 class="section-title">实验目标</h3>
            <p class="goal-text">{{ guide.goal || meta.description }}</p>
            <div v-if="kps.length" class="kp-list">
              <el-tag v-for="kp in kps" :key="kp.id" size="small" effect="plain">
                {{ kp.course_name }} · {{ kp.title }}
              </el-tag>
            </div>
          </div>

          <div class="panel-section">
            <h3 class="section-title">参数控制</h3>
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
                  <span class="param-label">{{ param.label }}</span>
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
                <div class="param-range">
                  <span>{{ param.min }}</span>
                  <span>{{ param.max }} {{ param.unit }}</span>
                </div>
              </template>
            </div>

            <template v-if="geometryParams.length">
              <div class="geometry-head">
                <span>几何尺寸（同步重建模型）</span>
                <el-tag v-if="runtimeState?.geometryDirty" size="small" type="warning">未应用</el-tag>
              </div>
              <p class="geometry-hint">拖动可预览数值，松开后自动防抖重建；也可点击「应用几何参数」。</p>
              <div v-for="param in geometryParams" :key="param.key" class="param-block">
                <div class="param-head">
                  <span class="param-label">{{ param.label }}</span>
                  <span class="param-value">{{ paramValues[param.key] ?? param.default }} {{ param.unit }}</span>
                </div>
                <el-slider
                  :model-value="paramValues[param.key] ?? param.default"
                  :min="param.min"
                  :max="param.max"
                  :step="param.step"
                  :disabled="isLocked"
                  :format-tooltip="(v: number) => `${v} ${param.unit}`"
                  @update:model-value="(v: number | number[]) => onGeometryInput(param, v)"
                  @change="onGeometryChange"
                />
              </div>
              <el-alert
                v-if="runtimeState?.geometryError"
                type="error"
                :closable="false"
                show-icon
                :title="runtimeState.geometryError"
              />
              <el-button
                size="small"
                type="primary"
                plain
                :disabled="isLocked"
                style="width: 100%"
                @click="applyGeometry(true)"
              >
                应用几何参数
              </el-button>
            </template>
          </div>

          <div class="panel-section">
            <h3 class="section-title">实验步骤</h3>
            <ol class="step-list">
              <li v-for="(step, index) in genericSteps" :key="index">{{ step }}</li>
            </ol>
            <p class="geometry-hint" style="margin-top: 8px">
              运动求解、几何重建与曲线采样均在浏览器端完成；{{ geometryParams.length ? '几何参数修改后自动重建模型并重算曲线，非法组合会保留上一个有效模型并提示原因。' : '当前实验的模型几何尺寸固定，不提供几何参数调整。' }}
            </p>
          </div>
        </aside>

        <!-- 中央：三维视窗 + 运动控制 -->
        <main class="center-panel">
          <div class="viewport-card">
            <Asset3DViewer
              ref="viewerRef"
              :glb-path="previewMedia"
              :manifest="viewerManifest"
              :height="undefined"
              :external-motion="true"
              @loaded="onViewerLoaded"
            />
            <div v-if="runtimeState && !runtimeState.playable" class="solver-mask">
              <el-alert
                type="error"
                :closable="false"
                show-icon
                title="当前机构不可播放"
                :description="runtimeState.scanError || runtimeState.error || '求解器未就绪'"
              />
            </div>
          </div>

          <div class="motion-bar">
            <div class="motion-controls">
              <el-button type="primary" :disabled="!runtimeState?.playable || isLocked" @click="togglePlay">
                <el-icon><VideoPause v-if="runtimeState?.playing" /><VideoPlay v-else /></el-icon>
                {{ runtimeState?.playing ? '暂停' : '开始' }}
              </el-button>
              <el-button :disabled="!runtimeState?.playable || isLocked" @click="resetRun">
                <el-icon><RefreshLeft /></el-icon> 复位
              </el-button>
              <template v-if="runtimeState?.motionSystem === 'kinematics'">
                <el-button :disabled="!runtimeState?.playable || isLocked" @click="stepRun(-1)">
                  <el-icon><DArrowLeft /></el-icon> 单步 -2°
                </el-button>
                <el-button :disabled="!runtimeState?.playable || isLocked" @click="stepRun(1)">
                  单步 +2° <el-icon><DArrowRight /></el-icon>
                </el-button>
                <el-button text size="small" :disabled="!runtimeState?.playable || isLocked" @click="refreshCurve">
                  重算曲线
                </el-button>
              </template>
            </div>
            <div class="motion-readouts">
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
                <span class="readout-label">仿真时间</span>
                <b>{{ formatNumber(live?.simTime, 2) }} <small>s</small></b>
              </div>
            </div>
          </div>

          <div v-if="runtimeState?.motionSystem === 'kinematics'" class="angle-bar">
            <span class="angle-label">拖动{{ driveLabel }}</span>
            <el-slider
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
              style="width: 112px"
              @change="(v: number | undefined) => onAngleInput(Number(v ?? 0))"
            />
            <span class="angle-unit">°</span>
          </div>

          <div v-if="meta.description" class="exp-desc">{{ meta.description }}</div>
        </main>

        <!-- 右栏：实时数据 / 曲线 / 观察记录 -->
        <aside class="panel right-panel">
          <div class="panel-section">
            <h3 class="section-title">实时运动数据</h3>
            <div class="output-grid">
              <div v-for="output in primaryOutputs" :key="output.key" class="output-card">
                <span class="output-label">{{ output.label }}</span>
                <span class="output-value">{{ outputDisplay(output.key) }} <small>{{ output.unit }}</small></span>
              </div>
              <div v-if="live" class="output-card">
                <span class="output-label">运动周期</span>
                <span class="output-value">{{ formatNumber(live.period, 3) }} <small>s</small></span>
              </div>
            </div>
            <p class="data-source">
              数据来源：{{ config.model_binding.motion_system === 'kinematics' ? '浏览器端约束图实时求解' : 'Manifest 声明式运动关系（按输入转速比例缩放）' }}
            </p>
            <div v-if="runtimeState?.scanError" class="solver-error">{{ runtimeState.scanError }}</div>
          </div>

          <div class="panel-section">
            <div class="section-row">
              <h3 class="section-title">{{ runtimeState?.motionSystem === 'motions' ? '输入转角—输出转角关系' : '实验曲线' }}</h3>
              <el-tag size="small" type="info">真实采样</el-tag>
            </div>
            <ExperimentCurve
              v-if="curve"
              :points="curve.points"
              :x-label="curve.xLabel"
              :y-label="curve.yLabel"
              :x-unit="curve.xUnit"
              :y-unit="curve.yUnit"
              :failed="curve.failed"
              :source="curve.source"
            />
            <div v-else class="empty-hint">暂无曲线（缺少可采样的输出定义）</div>
            <div v-if="curve" class="curve-note">
              采样 {{ curve.points.length }} 点 · 角度步长 {{ config.sampling?.angle_step ?? 2 }}° ·
              完整周期 ·
              {{ curve.source === 'kinematics-solver' ? '每点由约束求解器实际求解，热启动保持分支连续' : '由显式声明转速比计算' }}
            </div>
          </div>

          <div v-if="trajectories.length" class="panel-section">
            <h3 class="section-title">连杆点运动轨迹</h3>
            <div v-for="traj in trajectories" :key="traj.key" class="traj-block">
              <ExperimentCurve
                :points="traj.points"
                x-label="x"
                y-label="y"
                x-unit="mm"
                y-unit="mm"
                color="#0f766e"
                :height="190"
              />
              <div class="curve-note">{{ traj.label }}（完整周期真实采样）</div>
            </div>
          </div>

          <div class="panel-section">
            <div class="section-row">
              <h3 class="section-title">当前参数快照</h3>
              <el-tag v-if="runtimeState?.geometryDirty" size="small" type="warning">几何待应用</el-tag>
            </div>
            <table class="param-table">
              <tbody>
                <tr v-for="param in parameters" :key="param.key">
                  <td>{{ param.label }}</td>
                  <td>{{ paramValues[param.key] ?? param.default }} {{ param.unit }}</td>
                </tr>
              </tbody>
            </table>
          </div>

          <div class="panel-section">
            <div class="section-row">
              <h3 class="section-title">观察记录</h3>
              <span class="muted">{{ observations.length }} 条</span>
            </div>
            <div v-if="!observations.length" class="empty-hint">还没有保存的观察记录</div>
            <div v-for="entry in observations" :key="entry.index" class="obs-item">
              <div class="obs-head">
                <b>{{ entry.label || `观察 ${entry.index}` }}</b>
                <span>{{ entry.angle !== null && entry.angle !== undefined ? `${formatNumber(entry.angle, 1)}°` : '' }}</span>
              </div>
              <div class="obs-note">{{ entry.note }}</div>
              <div class="obs-meta">
                <span v-for="(val, key) in entry.outputs" :key="key">{{ key }}: {{ formatNumber(Number(val), 2) }}</span>
              </div>
            </div>
          </div>
        </aside>
      </div>

      <!-- 底部四步教学流程 -->
      <section class="flow-panel">
        <div class="flow-steps">
          <button
            v-for="(label, index) in ['① 实验预测', '② 参数操作', '③ 结果观察', '④ 实验分析']"
            :key="index"
            class="flow-step"
            :class="{ active: activeStep === index }"
            type="button"
            @click="activeStep = index"
          >
            {{ label }}
          </button>
        </div>

        <div class="flow-content">
          <!-- 实验预测 -->
          <div v-show="activeStep === 0" class="flow-pane">
            <p class="flow-tip">
              先根据实验原理提交预测，再开始调节参数验证。客观题提交后由系统自动比对，文字题由教师评阅。
            </p>
            <div v-if="!predictionQuestions.length" class="empty-hint">本实验未设置预测问题。</div>
            <div v-for="(q, index) in predictionQuestions" :key="q.key" class="question-item">
              <div class="question-title">{{ index + 1 }}. {{ q.prompt }}</div>
              <el-input
                v-if="q.type === 'number'"
                v-model="predictionAnswers[q.key]"
                type="number"
                size="small"
                :placeholder="answerPlaceholder(q)"
                :disabled="isLocked"
                style="max-width: 280px"
                @input="scheduleAutosave"
              />
              <el-radio-group
                v-else-if="q.type === 'choice'"
                v-model="predictionAnswers[q.key]"
                size="small"
                :disabled="isLocked"
                @change="scheduleAutosave"
              >
                <el-radio v-for="opt in q.options ?? []" :key="opt" :value="opt">{{ opt }}</el-radio>
              </el-radio-group>
              <el-input
                v-else
                v-model="predictionAnswers[q.key]"
                type="textarea"
                :rows="1"
                size="small"
                :placeholder="answerPlaceholder(q)"
                :disabled="isLocked"
                @input="scheduleAutosave"
              />
            </div>
          </div>

          <!-- 参数操作 -->
          <div v-show="activeStep === 1" class="flow-pane">
            <p class="flow-tip">
              在左侧「参数控制」中调整输入转速、方向、播放速度与几何尺寸（如支持），然后点击「开始 / 暂停 / 复位 / 单步」观察机构运动。
            </p>
            <div class="operation-summary">
              <div class="summary-card">
                <span>运动系统</span>
                <b>{{ config.model_binding.motion_system === 'kinematics' ? '约束图运动学求解' : '声明式 motions' }}</b>
              </div>
              <div class="summary-card">
                <span>当前输入转速</span>
                <b>{{ formatNumber(live?.inputRpm, 1) }} r/min</b>
              </div>
              <div class="summary-card">
                <span>当前运动周期</span>
                <b>{{ formatNumber(live?.period, 3) }} s</b>
              </div>
              <div class="summary-card">
                <span>播放速度 / 方向</span>
                <b>{{ paramValues['playback_speed'] ?? 1 }}× / {{ (paramValues['playback_direction'] ?? 1) > 0 ? '正向' : '反向' }}</b>
              </div>
              <div v-for="param in geometryParams" :key="`summary-${param.key}`" class="summary-card">
                <span>{{ param.label }}（已应用）</span>
                <b>
                  {{ runtimeState?.appliedGeometry[param.binding.replace('geometry.', '')] ?? param.default }} {{ param.unit }}
                </b>
              </div>
            </div>
          </div>

          <!-- 结果观察 -->
          <div v-show="activeStep === 2" class="flow-pane">
            <p class="flow-tip">运行到关键位置（如滑块最右端/最左端、摇杆极限位置）时，填写说明并保存当前机构状态。</p>
            <div class="obs-form">
              <el-input v-model="observationLabel" size="small" placeholder="观察点名称（可选）" style="width: 180px" :disabled="isLocked" />
              <el-input v-model="observationNote" size="small" placeholder="观察说明，例如：曲柄 0° 时滑块位于最右端 500 mm" :disabled="isLocked" />
              <el-button size="small" type="primary" :loading="addingObservation" :disabled="isLocked || !attempt" @click="saveObservation">
                记录当前观察
              </el-button>
            </div>
            <div v-if="!attempt && !previewMode" class="empty-hint">未创建实验记录，不能保存观察。</div>
            <div v-else-if="previewMode" class="empty-hint">教师预览模式不保存观察记录。</div>
            <div class="saved-observations">
              <span v-for="entry in observations" :key="entry.index" class="obs-chip">
                {{ entry.index }}. {{ entry.label }}：{{ entry.note }}
              </span>
            </div>
          </div>

          <!-- 实验分析 -->
          <div v-show="activeStep === 3" class="flow-pane">
            <p class="flow-tip">
              结合右侧真实曲线、实时数据和已保存的观察记录回答分析问题；提交后保存完整实验报告（参数、预测、观察、分析、曲线采样）。
            </p>
            <div v-if="submitted && attempt" class="result-banner">
              <div class="result-score">
                <span>实验记录 #{{ attempt.id }} 已提交</span>
                <b v-if="attempt.score !== null">客观题自动评分：{{ formatNumber(attempt.score, 1) }} 分</b>
                <b v-else>客观题未设置自动评分，等待教师评阅</b>
                <span v-if="attempt.teacher_score !== null">教师最终成绩：{{ formatNumber(attempt.teacher_score, 1) }} 分</span>
                <span v-if="attempt.teacher_feedback">教师评语：{{ attempt.teacher_feedback }}</span>
              </div>
              <el-button size="small" @click="goHistory">查看实验记录</el-button>
            </div>
            <div v-if="!analysisQuestions.length" class="empty-hint">本实验未设置分析问题。</div>
            <div v-for="(q, index) in analysisQuestions" :key="q.key" class="question-item">
              <div class="question-title">{{ index + 1 }}. {{ q.prompt }}</div>
              <el-input
                v-if="q.type === 'number'"
                v-model="analysisAnswers[q.key]"
                type="number"
                size="small"
                :placeholder="answerPlaceholder(q)"
                :disabled="isLocked"
                style="max-width: 280px"
                @input="scheduleAutosave"
              />
              <el-radio-group
                v-else-if="q.type === 'choice'"
                v-model="analysisAnswers[q.key]"
                size="small"
                :disabled="isLocked"
                @change="scheduleAutosave"
              >
                <el-radio v-for="opt in q.options ?? []" :key="opt" :value="opt">{{ opt }}</el-radio>
              </el-radio-group>
              <el-input
                v-else
                v-model="analysisAnswers[q.key]"
                type="textarea"
                :rows="2"
                size="small"
                :placeholder="answerPlaceholder(q)"
                :disabled="isLocked"
                @input="scheduleAutosave"
              />
            </div>
            <div v-if="submitted && scoreDetail?.items?.length" class="score-detail">
              <div class="score-detail-title">客观题自动比对明细（自动评分仅统计客观题）</div>
              <el-table :data="scoreDetail.items" size="small" border>
                <el-table-column label="问题" prop="key" width="170" />
                <el-table-column label="分值" prop="points" width="70" />
                <el-table-column label="作答" prop="given" width="130" />
                <el-table-column label="结果" width="90">
                  <template #default="{ row }">
                    <el-tag v-if="row.correct === true" size="small" type="success">正确</el-tag>
                    <el-tag v-else-if="row.correct === false" size="small" type="danger">错误</el-tag>
                    <el-tag v-else size="small" type="info">教师评阅</el-tag>
                  </template>
                </el-table-column>
                <el-table-column label="说明" prop="feedback" />
              </el-table>
            </div>
            <div v-if="!previewMode && attempt && !submitted" class="submit-bar">
              <span class="muted">提交后不可再修改本次记录；如任务允许多次提交可新建实验记录。</span>
              <el-button type="success" :loading="submitting" @click="submitExperiment">
                <el-icon><DocumentChecked /></el-icon> 提交实验报告
              </el-button>
            </div>
            <div v-else-if="previewMode" class="empty-hint">教师预览模式不生成学生提交记录。</div>
          </div>
        </div>
      </section>
    </template>
  </div>
</template>

<style scoped>
.exp-workspace {
  height: calc(100vh - 52px);
  display: flex;
  flex-direction: column;
  background: #eef2f6;
  overflow: hidden;
}
.exp-error {
  padding: 60px 20px;
}
.exp-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 8px 16px;
  background: #fff;
  border-bottom: 1px solid var(--mm-border);
  flex-shrink: 0;
  gap: 12px;
}
.exp-header-left,
.exp-header-right {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.exp-title {
  font-weight: 700;
  font-size: 15px;
  color: #0f172a;
}
.save-status {
  font-size: 12px;
  color: #64748b;
}
.save-status.saved {
  color: #15803d;
}
.save-status.error {
  color: #b91c1c;
}
.attempt-alert {
  margin: 6px 12px 0;
  flex-shrink: 0;
}
.exp-body {
  flex: 1;
  min-height: 0;
  display: grid;
  grid-template-columns: 290px minmax(420px, 1fr) 380px;
  gap: 10px;
  padding: 10px 12px 8px;
}
.panel {
  background: #fff;
  border: 1px solid var(--mm-border);
  border-radius: 8px;
  overflow-y: auto;
  min-height: 0;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04);
}
.panel-section {
  padding: 12px 14px;
  border-bottom: 1px solid #eef0f4;
}
.panel-section:last-child {
  border-bottom: none;
}
.section-title {
  margin: 0 0 8px;
  font-size: 13px;
  font-weight: 700;
  color: #1e293b;
  letter-spacing: 0.2px;
}
.section-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 6px;
}
.section-row .section-title {
  margin-bottom: 0;
}
.goal-text {
  margin: 0 0 8px;
  font-size: 12.5px;
  line-height: 1.65;
  color: #334155;
}
.kp-list {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}
.param-block {
  margin-bottom: 8px;
}
.param-head {
  display: flex;
  justify-content: space-between;
  font-size: 12.5px;
}
.param-label {
  color: #334155;
}
.param-value {
  font-weight: 600;
  color: #1d4ed8;
  font-variant-numeric: tabular-nums;
}
.param-range {
  display: flex;
  justify-content: space-between;
  font-size: 10.5px;
  color: #94a3b8;
  margin-top: -4px;
}
.geometry-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-top: 10px;
  padding-top: 8px;
  border-top: 1px dashed #cbd5e1;
  font-size: 12.5px;
  font-weight: 600;
  color: #0f766e;
}
.geometry-hint {
  font-size: 11px;
  color: #64748b;
  margin: 4px 0 8px;
  line-height: 1.5;
}
.step-list,
.instruction-list {
  margin: 0;
  padding-left: 18px;
  font-size: 12px;
  line-height: 1.7;
  color: #334155;
}
.center-panel {
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-height: 0;
}
.viewport-card {
  flex: 1;
  min-height: 260px;
  background: #fff;
  border: 1px solid var(--mm-border);
  border-radius: 8px;
  overflow: hidden;
  position: relative;
  display: flex;
}
.viewport-card > :deep(.viewer) {
  flex: 1;
  height: 100%;
  display: flex;
  flex-direction: column;
}
.viewport-card :deep(.canvas-host),
.viewport-card :deep(canvas) {
  flex: 1;
}
.solver-mask {
  position: absolute;
  left: 12px;
  right: 12px;
  bottom: 12px;
  z-index: 5;
}
.motion-bar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  background: #fff;
  border: 1px solid var(--mm-border);
  border-radius: 8px;
  padding: 8px 12px;
  flex-shrink: 0;
}
.motion-controls {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.motion-readouts {
  display: flex;
  gap: 14px;
  flex-wrap: wrap;
}
.readout {
  display: flex;
  flex-direction: column;
  line-height: 1.25;
}
.readout-label {
  font-size: 10.5px;
  color: #64748b;
}
.readout b {
  font-size: 14px;
  color: #0f172a;
  font-variant-numeric: tabular-nums;
}
.readout small {
  font-weight: 400;
  font-size: 10.5px;
  color: #64748b;
}
.angle-bar {
  display: flex;
  align-items: center;
  gap: 10px;
  background: #fff;
  border: 1px solid var(--mm-border);
  border-radius: 8px;
  padding: 6px 12px;
  flex-shrink: 0;
}
.angle-label {
  font-size: 12px;
  color: #334155;
  white-space: nowrap;
}
.angle-slider {
  flex: 1;
}
.angle-unit {
  font-size: 12px;
  color: #64748b;
}
.exp-desc {
  background: #fff;
  border: 1px solid var(--mm-border);
  border-radius: 8px;
  padding: 8px 12px;
  font-size: 12px;
  line-height: 1.6;
  color: #475569;
  flex-shrink: 0;
  max-height: 54px;
  overflow: auto;
}
.output-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}
.output-card {
  background: linear-gradient(180deg, #f8fafc, #f1f5f9);
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  padding: 8px 10px;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.output-label {
  font-size: 11px;
  color: #64748b;
}
.output-value {
  font-size: 16px;
  font-weight: 700;
  color: #0f172a;
  font-variant-numeric: tabular-nums;
}
.output-value small {
  font-size: 10.5px;
  font-weight: 400;
  color: #64748b;
}
.data-source {
  margin: 8px 0 0;
  font-size: 11px;
  color: #64748b;
  line-height: 1.5;
}
.solver-error {
  margin-top: 6px;
  padding: 6px 8px;
  border-radius: 5px;
  background: #fef2f2;
  color: #b91c1c;
  font-size: 11.5px;
  line-height: 1.5;
}
.curve-note {
  font-size: 11px;
  color: #64748b;
  line-height: 1.5;
  margin-top: 4px;
}
.traj-block + .traj-block {
  margin-top: 8px;
}
.param-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 11.5px;
}
.param-table td {
  padding: 4px 2px;
  border-bottom: 1px dashed #e2e8f0;
  color: #334155;
}
.param-table td:last-child {
  text-align: right;
  font-weight: 600;
  color: #1d4ed8;
  font-variant-numeric: tabular-nums;
}
.obs-item {
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  padding: 6px 8px;
  margin-bottom: 6px;
  background: #f8fafc;
}
.obs-head {
  display: flex;
  justify-content: space-between;
  font-size: 12px;
  color: #1e293b;
}
.obs-note {
  font-size: 12px;
  color: #334155;
  margin: 3px 0;
  line-height: 1.5;
}
.obs-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 2px 8px;
  font-size: 10.5px;
  color: #64748b;
}
.empty-hint {
  font-size: 12px;
  color: #94a3b8;
  padding: 4px 0;
}
.muted {
  font-size: 11.5px;
  color: #64748b;
}
.flow-panel {
  flex-shrink: 0;
  margin: 0 12px 10px;
  background: #fff;
  border: 1px solid var(--mm-border);
  border-radius: 8px;
  display: flex;
  flex-direction: column;
  max-height: 236px;
  min-height: 132px;
}
.flow-steps {
  display: flex;
  border-bottom: 1px solid #e2e8f0;
  background: #f8fafc;
  border-radius: 8px 8px 0 0;
}
.flow-step {
  border: none;
  background: transparent;
  padding: 8px 18px;
  font-size: 12.5px;
  font-weight: 600;
  color: #64748b;
  cursor: pointer;
  border-bottom: 2px solid transparent;
}
.flow-step.active {
  color: #1d4ed8;
  border-bottom-color: #1d4ed8;
  background: #fff;
}
.flow-content {
  padding: 10px 14px;
  overflow-y: auto;
}
.flow-pane {
  min-height: 72px;
}
.flow-tip {
  margin: 0 0 8px;
  font-size: 12px;
  color: #64748b;
  line-height: 1.5;
}
.question-item {
  margin-bottom: 8px;
}
.question-title {
  font-size: 12.5px;
  color: #1e293b;
  margin-bottom: 4px;
  font-weight: 600;
}
.operation-summary {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.summary-card {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 6px 10px;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  background: #f8fafc;
  min-width: 130px;
}
.summary-card span {
  font-size: 10.5px;
  color: #64748b;
}
.summary-card b {
  font-size: 12.5px;
  color: #0f172a;
}
.obs-form {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  align-items: center;
  margin-bottom: 6px;
}
.obs-form .el-input:nth-of-type(2) {
  flex: 1;
  min-width: 220px;
}
.saved-observations {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.obs-chip {
  font-size: 11px;
  padding: 3px 8px;
  border-radius: 999px;
  background: #eff6ff;
  color: #1e40af;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.result-banner {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  padding: 8px 10px;
  border-radius: 6px;
  background: #f0fdf4;
  border: 1px solid #bbf7d0;
  margin-bottom: 8px;
}
.result-score {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 14px;
  font-size: 12px;
  color: #166534;
}
.result-score b {
  color: #14532d;
}
.submit-bar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  margin-top: 8px;
  flex-wrap: wrap;
}
.score-detail {
  margin-top: 8px;
}
.score-detail-title {
  font-size: 12px;
  font-weight: 600;
  color: #334155;
  margin-bottom: 4px;
}
@media (max-width: 1320px) {
  .exp-body {
    grid-template-columns: 260px minmax(360px, 1fr) 330px;
  }
}
</style>
