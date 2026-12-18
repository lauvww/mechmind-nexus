<script setup lang="ts">
/** 独立实验配置编辑页：目标、绑定模型/知识点、参数、问题、评分、校验与高级 JSON。 */
import { computed, onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import * as api from '@/api/experiments'
import * as coursesApi from '@/api/courses'
import * as mech from '@/api/mechmind'
import type { ExperimentPayload, ValidationReport } from '@/api/experiments'
import type { Asset3D, Course, KnowledgePoint } from '@/api/types'
import PageHeader from '@/components/ui/PageHeader.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import StatusBadge from '@/components/ui/StatusBadge.vue'

const route = useRoute()
const router = useRouter()

const experimentId = computed<number | null>(() => {
  const raw = route.params.experimentId
  if (raw === undefined) return null
  const value = Number(raw)
  return Number.isInteger(value) && value > 0 ? value : null
})
const isEdit = computed(() => experimentId.value !== null)

const loading = ref(true)
const loadError = ref('')
const saving = ref(false)
const validating = ref(false)
const validation = ref<ValidationReport | null>(null)
const formError = ref('')
const kpLoading = ref(false)

const assets = ref<Asset3D[]>([])
const courses = ref<Course[]>([])
const kps = ref<KnowledgePoint[]>([])
const original = ref<ExperimentPayload | null>(null)

const form = reactive({
  asset_id: null as number | null,
  title: '',
  description: '',
  experiment_type: 'kinematics',
  difficulty: 'basic',
  course_uuid: '',
  kp_ids: [] as number[],
  configText: '{}',
})

const selectedAsset = computed(() => assets.value.find((a) => a.id === form.asset_id) ?? null)
const TYPE_OPTIONS = [
  { value: 'kinematics', label: '机构运动实验' },
  { value: 'transmission', label: '传动关系实验' },
  { value: 'assembly', label: '结构与装配实验' },
  { value: 'engineering_parameter', label: '工程参数实验' },
]

const parsed = computed<Record<string, any> | null>(() => {
  try {
    const value = JSON.parse(form.configText || '{}') as unknown
    return value && typeof value === 'object' && !Array.isArray(value)
      ? (value as Record<string, any>)
      : null
  } catch {
    return null
  }
})
const configParseError = computed(() => (parsed.value ? '' : '实验配置 JSON 格式无效，请检查语法或引号。'))

function cloneConfig(): Record<string, any> | null {
  if (!parsed.value) {
    formError.value = configParseError.value || '实验配置必须是 JSON 对象。'
    return null
  }
  return JSON.parse(JSON.stringify(parsed.value)) as Record<string, any>
}

function mutateConfig(mutator: (cfg: Record<string, any>) => void): void {
  const cfg = cloneConfig()
  if (!cfg) return
  mutator(cfg)
  form.configText = JSON.stringify(cfg, null, 2)
  validation.value = null
}

function updateGuideGoal(value: string): void {
  mutateConfig((cfg) => {
    cfg.guide = { ...(cfg.guide ?? {}), goal: value }
  })
}

function parameterList(): Record<string, any>[] {
  const rows = parsed.value?.parameters
  return Array.isArray(rows) ? rows : []
}

function updateParam(index: number, key: string, value: unknown): void {
  mutateConfig((cfg) => {
    if (!Array.isArray(cfg.parameters)) return
    cfg.parameters[index] = { ...cfg.parameters[index], [key]: value }
  })
}

function outputList(): Record<string, any>[] {
  const rows = parsed.value?.outputs
  return Array.isArray(rows) ? rows : []
}

function questionList(group: 'prediction' | 'analysis'): Record<string, any>[] {
  const rows = parsed.value?.questions?.[group]
  return Array.isArray(rows) ? rows : []
}

function updateQuestion(group: 'prediction' | 'analysis', index: number, key: string, value: unknown): void {
  mutateConfig((cfg) => {
    const list = cfg.questions?.[group]
    if (!Array.isArray(list)) return
    list[index] = { ...list[index], [key]: value }
  })
}

function addQuestion(group: 'prediction' | 'analysis'): void {
  mutateConfig((cfg) => {
    cfg.questions = cfg.questions ?? {}
    const list = (cfg.questions[group] = Array.isArray(cfg.questions[group]) ? cfg.questions[group] : [])
    const prefix = group === 'prediction' ? 'pred' : 'ans'
    list.push({ key: `${prefix}_${list.length + 1}`, prompt: '', type: 'text', points: 5 })
  })
}

function removeQuestion(group: 'prediction' | 'analysis', index: number): void {
  mutateConfig((cfg) => {
    if (Array.isArray(cfg.questions?.[group])) cfg.questions[group].splice(index, 1)
  })
}

function updateQuestionOptions(group: 'prediction' | 'analysis', index: number, value: string): void {
  updateQuestion(
    group,
    index,
    'options',
    value
      .split(/[,，\n]/)
      .map((item) => item.trim())
      .filter(Boolean),
  )
}

function criteriaList(): Record<string, any>[] {
  const rows = parsed.value?.evaluation?.criteria
  return Array.isArray(rows) ? rows : []
}

function updateCriterion(index: number, key: string, value: unknown): void {
  mutateConfig((cfg) => {
    if (!Array.isArray(cfg.evaluation?.criteria)) return
    cfg.evaluation.criteria[index] = { ...cfg.evaluation.criteria[index], [key]: value }
  })
}

function addCriterion(): void {
  mutateConfig((cfg) => {
    cfg.evaluation = cfg.evaluation ?? { criteria: [] }
    cfg.evaluation.criteria = Array.isArray(cfg.evaluation.criteria) ? cfg.evaluation.criteria : []
    cfg.evaluation.criteria.push({ key: `criterion_${cfg.evaluation.criteria.length + 1}`, label: '', weight: 0.1, description: '' })
  })
}

function removeCriterion(index: number): void {
  mutateConfig((cfg) => {
    if (Array.isArray(cfg.evaluation?.criteria)) cfg.evaluation.criteria.splice(index, 1)
  })
}

async function loadCoursePoints(uuid: string, keepSelection = false): Promise<void> {
  if (!uuid) {
    kps.value = []
    if (!keepSelection) form.kp_ids = []
    return
  }
  kpLoading.value = true
  try {
    const detail = await coursesApi.getCourse(uuid)
    kps.value = detail.knowledge_points ?? []
    if (!keepSelection) form.kp_ids = []
  } catch {
    kps.value = []
  } finally {
    kpLoading.value = false
  }
}

async function onCourseChange(value: string): Promise<void> {
  form.course_uuid = value ?? ''
  await loadCoursePoints(form.course_uuid)
}

onMounted(load)

async function load(): Promise<void> {
  loading.value = true
  loadError.value = ''
  try {
    const [courseRows, assetRows] = await Promise.all([
      coursesApi.listCourses().catch(() => []),
      mech.listAssets(undefined, true).catch(() => []),
    ])
    courses.value = courseRows
    assets.value = assetRows
    if (experimentId.value) {
      const detail = await api.getExperiment(experimentId.value)
      if (!detail.can_edit) {
        loadError.value = '当前账号无权编辑这个实验。'
        return
      }
      original.value = detail
      form.asset_id = detail.asset_id
      form.title = detail.title
      form.description = detail.description
      form.experiment_type = detail.experiment_type
      form.difficulty = detail.difficulty || 'basic'
      form.course_uuid = detail.knowledge_points[0]?.course_uuid ?? ''
      form.kp_ids = detail.knowledge_points.map((kp) => kp.id)
      form.configText = JSON.stringify(detail.config ?? {}, null, 2)
      if (form.course_uuid) {
        kpLoading.value = true
        try {
          const course = await coursesApi.getCourse(form.course_uuid)
          kps.value = course.knowledge_points ?? []
        } catch {
          kps.value = []
        } finally {
          kpLoading.value = false
        }
      }
    } else {
      form.course_uuid = courses.value[0]?.course_uuid ?? ''
      await loadCoursePoints(form.course_uuid)
      form.configText = JSON.stringify({ version: 1, experiment_type: 'kinematics', parameters: [], outputs: [], questions: { prediction: [], analysis: [] } }, null, 2)
    }
  } catch (error) {
    loadError.value = (error as Error).message || '实验编辑内容暂时无法加载。'
  } finally {
    loading.value = false
  }
}

function generateTemplate(): string {
  const asset = selectedAsset.value
  const title = form.title.trim() || '未命名虚拟实验'
  const manifest = (asset?.manifest ?? {}) as Record<string, any>
  const base = {
    version: 1,
    experiment_type: form.experiment_type,
    asset_id: form.asset_id ?? 0,
    difficulty: form.difficulty,
    guide: {
      goal: `通过参数调节与运动观察，理解${asset?.name ?? '机械机构'}的运动规律。`,
    },
    questions: { prediction: [], analysis: [] },
    evaluation: {
      criteria: [
        { key: 'prediction', label: '实验预测', weight: 0.2, description: '预测有依据、答案正确。' },
        { key: 'operation', label: '参数操作与记录', weight: 0.3, description: '按要求操作并完整记录。' },
        { key: 'analysis', label: '数据分析', weight: 0.3, description: '基于真实数据完成分析。' },
        { key: 'conclusion', label: '结论与报告', weight: 0.2, description: '结论完整、表达清晰。' },
      ],
    },
  }
  if (manifest.kinematics) {
    const spec = manifest.kinematics
    const bodies: any[] = Array.isArray(spec.bodies) ? spec.bodies : []
    const drivers: any[] = Array.isArray(spec.drivers) ? spec.drivers : []
    const driverBody = drivers[0]?.body
    const rpmDefault = Number(drivers[0]?.rpm ?? 30)
    const pts = spec.points ?? {}
    const nonGround = bodies.filter((b) => !b.ground).map((b) => b.id)
    const outputBody = nonGround.find((id) => id !== driverBody) ?? nonGround[0] ?? ''
    const driverRpm = Math.min(120, Math.max(5, Math.round(rpmDefault)))
    const outputs: any[] = [
      { key: 'driver_angle', label: '驱动构件转角', unit: 'deg', source: 'driver_angle' },
    ]
    const pointBody = bodies.find((b) => !b.ground && pts[b.id] && Object.keys(pts[b.id]).length)?.id
    if (pointBody) {
      const pointName = Object.keys(pts[pointBody])[0]
      outputs.push({
        key: 'point_x',
        label: `${pointBody} 上 ${pointBody}.${pointName} 的 x`,
        unit: 'mm',
        source: 'point_x',
        body: pointBody,
        point: pointName,
      })
      outputs.push({
        key: 'point_y',
        label: `${pointBody} 上 ${pointBody}.${pointName} 的 y`,
        unit: 'mm',
        source: 'point_y',
        body: pointBody,
        point: pointName,
      })
    }
    if (outputBody) {
      outputs.push({
        key: 'output_rotation',
        label: `${outputBody} 角位移`,
        unit: 'deg',
        source: 'body_rotation',
        body: outputBody,
      })
    }
    return JSON.stringify(
      {
        ...base,
        model_binding: {
          motion_system: 'kinematics',
          ...(manifest.geometry?.adapter ? { geometry_adapter: manifest.geometry.adapter } : {}),
        },
        parameters: [
          { key: 'input_rpm', label: '输入转速', unit: 'r/min', type: 'number', min: 5, max: 120, step: 5, default: driverRpm, binding: 'driver.rpm' },
          { key: 'initial_angle', label: '初始转角', unit: 'deg', type: 'number', min: 0, max: 360, step: 1, default: 0, binding: 'driver.angle' },
          { key: 'playback_speed', label: '播放速度', unit: '倍', type: 'number', min: 0.25, max: 4, step: 0.25, default: 1, binding: 'playback.speed' },
          { key: 'playback_direction', label: '播放方向', unit: '', type: 'number', min: -1, max: 1, step: 2, default: 1, binding: 'driver.direction' },
          ...(Array.isArray(manifest.geometry?.parameters)
            ? manifest.geometry.parameters.map((p: any) => ({
                key: p.key,
                label: p.label,
                unit: p.unit ?? 'mm',
                type: 'number',
                min: p.min,
                max: p.max,
                step: p.step,
                default: p.default,
                binding: `geometry.${p.key}`,
              }))
            : []),
        ],
        outputs,
        sampling: { angle_step: 2, full_cycle: true },
      },
      null,
      2,
    )
  }
  if (Array.isArray(manifest.motions) && manifest.motions.length) {
    const nodes: string[] = []
    for (const m of manifest.motions) {
      if (m && typeof m.node === 'string' && !nodes.includes(m.node)) nodes.push(m.node)
    }
    const driver = nodes[0] ?? ''
    const outputs = nodes.slice(0, 4).map((node, idx) => ({
      key: idx === 0 ? 'input_rpm' : `node_${idx}_rpm`,
      label: `${manifest.nodes?.[node]?.label ?? node} 转速`,
      unit: 'r/min',
      source: 'motion_rpm',
      node,
    }))
    if (driver) {
      outputs.unshift({ key: 'driver_angle', label: '输入构件转角', unit: 'deg', source: 'driver_angle' } as any)
    }
    return JSON.stringify(
      {
        ...base,
        model_binding: { motion_system: 'motions', driver_node: driver, output_nodes: nodes.slice(0, 6) },
        parameters: [
          { key: 'input_rpm', label: '输入转速', unit: 'r/min', type: 'number', min: 10, max: 120, step: 5, default: 60, binding: 'driver.rpm' },
          { key: 'playback_speed', label: '播放速度', unit: '倍', type: 'number', min: 0.25, max: 4, step: 0.25, default: 1, binding: 'playback.speed' },
          { key: 'playback_direction', label: '播放方向', unit: '', type: 'number', min: -1, max: 1, step: 2, default: 1, binding: 'driver.direction' },
          ...(Array.isArray(manifest.geometry?.parameters)
            ? manifest.geometry.parameters.map((p: any) => ({
                key: p.key,
                label: p.label,
                unit: p.unit ?? 'mm',
                type: 'number',
                min: p.min,
                max: p.max,
                step: p.step,
                default: p.default,
                binding: `geometry.${p.key}`,
              }))
            : []),
        ],
        outputs,
        sampling: { angle_step: 5, full_cycle: true },
      },
      null,
      2,
    )
  }
  return form.configText
}

async function validateForm(): Promise<void> {
  formError.value = ''
  const cfg = cloneConfig()
  if (!cfg) return
  if (!form.asset_id) {
    formError.value = '请先选择关联三维模型。'
    return
  }
  validating.value = true
  try {
    validation.value = await api.validateConfig({
      asset_id: form.asset_id,
      experiment_type: form.experiment_type,
      config: cfg,
    })
  } catch (error) {
    formError.value = (error as Error).message || '配置校验请求失败，请稍后重试。'
  } finally {
    validating.value = false
  }
}

async function applyTemplate(): Promise<void> {
  if (!form.asset_id) {
    formError.value = '请先选择关联三维模型，再生成配置模板。'
    return
  }
  if (form.configText.trim() && form.configText.trim() !== '{}') {
    try {
      await ElMessageBox.confirm('生成模板会覆盖当前实验配置，确定继续？', '生成配置模板', {
        type: 'warning',
        confirmButtonText: '覆盖并生成',
        cancelButtonText: '取消',
      })
    } catch {
      return
    }
  }
  form.configText = generateTemplate()
  validation.value = null
}

async function save(runPreview = false): Promise<void> {
  formError.value = ''
  if (!form.asset_id) {
    formError.value = '请选择关联三维模型。'
    return
  }
  if (!form.title.trim()) {
    formError.value = '请输入实验名称。'
    return
  }
  const config = cloneConfig()
  if (!config) return
  config.difficulty = form.difficulty
  config.experiment_type = form.experiment_type
  form.configText = JSON.stringify(config, null, 2)
  saving.value = true
  try {
    const payload = {
      asset_id: form.asset_id,
      title: form.title.trim(),
      description: form.description,
      experiment_type: form.experiment_type,
      difficulty: form.difficulty,
      config,
      knowledge_point_ids: form.kp_ids,
    }
    const saved = experimentId.value
      ? await api.updateExperiment(experimentId.value, payload)
      : await api.createExperiment(payload)
    if (runPreview) {
      await api.previewExperiment(saved.id)
      void router.push({
        name: 'studio-experiment-run',
        params: { experimentId: String(saved.id) },
        query: { preview: '1', from: 'manage' },
      })
      return
    }
    ElMessage.success(experimentId.value ? '实验配置已保存' : '实验草稿已创建')
    void router.push({ name: 'teach-experiments' })
  } catch (error) {
    formError.value = (error as Error).message || '保存失败，填写内容仍在当前页面。'
  } finally {
    saving.value = false
  }
}

function goBack(): void {
  void router.push({ name: 'teach-experiments' })
}

function updateDifficulty(value: string): void {
  form.difficulty = value
  mutateConfig((cfg) => {
    cfg.difficulty = value
  })
}

function updateExperimentType(value: string): void {
  form.experiment_type = value
  mutateConfig((cfg) => {
    cfg.experiment_type = value
  })
}

function updateSamplingStep(value: number | undefined): void {
  mutateConfig((cfg) => {
    cfg.sampling = { ...(cfg.sampling ?? {}), angle_step: Number(value ?? 2), full_cycle: true }
  })
}
</script>

<template>
  <div class="mm-page experiment-editor-page">
    <PageHeader
      eyebrow="教学管理 · 实验"
      :title="isEdit ? `编辑实验：${original?.title ?? ''}` : '新建虚拟实验'"
      subtitle="先选择绑定模型，再维护参数、问题与评分；发布前请按系统校验结果处理错误。"
    >
      <template #actions>
        <el-button @click="goBack">返回实验管理</el-button>
        <el-button :loading="saving" :disabled="loading || Boolean(loadError)" @click="save(false)">保存草稿</el-button>
        <el-button type="primary" :loading="saving" :disabled="loading || Boolean(loadError)" @click="save(true)">保存并运行预览</el-button>
      </template>
    </PageHeader>

    <div v-if="loading" class="editor-skeleton"><el-skeleton :rows="8" animated /></div>
    <ErrorState v-else-if="loadError" title="实验编辑页无法打开" :message="loadError" @retry="load" />

    <div v-else class="editor-layout">
      <div class="editor-main">
        <section class="panel-section form-section">
          <header class="section-head"><h2>目标与绑定</h2></header>
          <div class="form-grid">
            <label class="field span2">
              <span class="field-label">实验名称 <em>*</em></span>
              <el-input v-model="form.title" maxlength="300" placeholder="例如：曲柄滑块机构运动分析实验" />
            </label>
            <label class="field span2">
              <span class="field-label">实验简介</span>
              <el-input v-model="form.description" type="textarea" :rows="2" maxlength="3000" />
            </label>
            <label class="field">
              <span class="field-label">绑定三维模型 <em>*</em></span>
              <el-select v-model="form.asset_id" filterable placeholder="选择现有三维模型" style="width: 100%">
                <el-option
                  v-for="asset in assets"
                  :key="asset.id"
                  :label="`${asset.name}（${asset.glb_path ? 'GLB' : '参数化图元'}${asset.status !== 'published' ? ' · 未发布' : ''}）`"
                  :value="asset.id"
                />
              </el-select>
            </label>
            <label class="field">
              <span class="field-label">实验类型</span>
              <el-select :model-value="form.experiment_type" style="width: 100%" @change="updateExperimentType">
                <el-option v-for="t in TYPE_OPTIONS" :key="t.value" :label="t.label" :value="t.value" />
              </el-select>
            </label>
            <label class="field">
              <span class="field-label">难度</span>
              <el-select :model-value="form.difficulty" style="width: 100%" @change="updateDifficulty">
                <el-option label="基础" value="basic" />
                <el-option label="进阶" value="intermediate" />
                <el-option label="综合" value="advanced" />
              </el-select>
            </label>
            <label class="field">
              <span class="field-label">所属课程</span>
              <el-select :model-value="form.course_uuid" filterable placeholder="选择课程以加载知识点" style="width: 100%" @change="onCourseChange">
                <el-option v-for="course in courses" :key="course.course_uuid" :label="course.name" :value="course.course_uuid" />
              </el-select>
            </label>
            <label class="field span2">
              <span class="field-label">关联知识点</span>
              <el-select
                v-model="form.kp_ids"
                multiple
                filterable
                collapse-tags
                collapse-tags-tooltip
                :loading="kpLoading"
                :disabled="!form.course_uuid"
                placeholder="可多选；复用于现有课程知识点体系"
                style="width: 100%"
              >
                <el-option
                  v-for="kp in kps"
                  :key="kp.id"
                  :label="`${kp.chapter_no ? `第${kp.chapter_no}章 ` : ''}${kp.title}`"
                  :value="kp.id"
                />
              </el-select>
            </label>
            <label class="field span2">
              <span class="field-label">实验目标（学习指南）</span>
              <el-input
                :model-value="parsed?.guide?.goal ?? ''"
                type="textarea"
                :rows="2"
                placeholder="用一句话说明本实验要理解或验证的规律"
                @update:model-value="updateGuideGoal"
              />
            </label>
          </div>
          <div class="template-row">
            <el-button size="small" @click="applyTemplate">按所选模型生成配置模板</el-button>
            <span class="field-hint">模板按模型约束图 / 运动关系生成初始参数与输出，可继续在下方修改。</span>
          </div>
        </section>

        <section class="panel-section form-section">
          <header class="section-head">
            <h2>参数与输出</h2>
            <span class="mm-muted section-sub">{{ parameterList().length }} 个可调参数 · {{ outputList().length }} 项输出</span>
          </header>
          <div v-if="!parsed" class="inline-error" role="alert">{{ configParseError }}</div>
          <p v-else-if="!parameterList().length" class="empty-line">还没有参数；可先用模板生成，或在高级 JSON 中配置。</p>
          <div v-else class="param-table-wrap">
            <table class="edit-table">
              <thead>
                <tr>
                  <th>名称</th>
                  <th>单位</th>
                  <th>最小</th>
                  <th>最大</th>
                  <th>步长</th>
                  <th>默认</th>
                  <th>绑定</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="(param, index) in parameterList()" :key="param.key ?? index">
                  <td><el-input size="small" :model-value="param.label" @update:model-value="(v: string) => updateParam(index, 'label', v)" /></td>
                  <td><el-input size="small" :model-value="param.unit" style="width: 74px" @update:model-value="(v: string) => updateParam(index, 'unit', v)" /></td>
                  <td><el-input-number size="small" :model-value="Number(param.min)" controls-position="right" style="width: 98px" @change="(v: number | undefined) => updateParam(index, 'min', Number(v ?? 0))" /></td>
                  <td><el-input-number size="small" :model-value="Number(param.max)" controls-position="right" style="width: 98px" @change="(v: number | undefined) => updateParam(index, 'max', Number(v ?? 0))" /></td>
                  <td><el-input-number size="small" :model-value="Number(param.step)" controls-position="right" style="width: 98px" @change="(v: number | undefined) => updateParam(index, 'step', Number(v ?? 0.1))" /></td>
                  <td><el-input-number size="small" :model-value="Number(param.default)" controls-position="right" style="width: 98px" @change="(v: number | undefined) => updateParam(index, 'default', Number(v ?? 0))" /></td>
                  <td><code class="binding-code">{{ param.binding }}</code></td>
                </tr>
              </tbody>
            </table>
          </div>
          <div v-if="outputList().length" class="output-list">
            <span class="output-title">输出（由绑定自动产生）</span>
            <span v-for="out in outputList()" :key="out.key" class="output-chip">{{ out.label }}（{{ out.unit || '—' }}）</span>
          </div>
        </section>

        <section v-if="parsed" class="panel-section form-section">
          <header class="section-head">
            <h2>教学问题</h2>
            <span class="mm-muted section-sub">预测 {{ questionList('prediction').length }} 题 · 分析 {{ questionList('analysis').length }} 题</span>
          </header>

          <template v-for="group in (['prediction', 'analysis'] as const)" :key="group">
            <div class="question-group-head">
              <h3>{{ group === 'prediction' ? '实验预测' : '实验分析' }}</h3>
              <el-button size="small" @click="addQuestion(group)">添加问题</el-button>
            </div>
            <p v-if="!questionList(group).length" class="empty-line">还没有{{ group === 'prediction' ? '预测' : '分析' }}问题。</p>
            <div v-for="(q, index) in questionList(group)" :key="q.key ?? `${group}-${index}`" class="question-edit">
              <div class="question-edit-top">
                <span class="q-index mm-mono">{{ index + 1 }}</span>
                <el-select
                  :model-value="q.type || 'text'"
                  size="small"
                  style="width: 110px"
                  @change="(v: string) => updateQuestion(group, index, 'type', v)"
                >
                  <el-option label="文字作答" value="text" />
                  <el-option label="数值作答" value="number" />
                  <el-option label="单项选择" value="choice" />
                </el-select>
                <el-input-number
                  :model-value="Number(q.points ?? 5)"
                  :min="0"
                  :max="100"
                  size="small"
                  controls-position="right"
                  style="width: 100px"
                  @change="(v: number | undefined) => updateQuestion(group, index, 'points', Number(v ?? 0))"
                />
                <el-button text type="danger" size="small" @click="removeQuestion(group, index)">删除</el-button>
              </div>
              <el-input
                :model-value="q.prompt ?? ''"
                type="textarea"
                :rows="2"
                placeholder="填写题目内容"
                @update:model-value="(v: string) => updateQuestion(group, index, 'prompt', v)"
              />
              <el-input
                v-if="q.type === 'choice'"
                :model-value="(q.options ?? []).join('，')"
                size="small"
                placeholder="选项用逗号分隔"
                @update:model-value="(v: string) => updateQuestionOptions(group, index, v)"
              />
            </div>
          </template>
        </section>

        <section v-if="parsed" class="panel-section form-section">
          <header class="section-head">
            <h2>评分标准</h2>
            <el-button size="small" @click="addCriterion">添加评分项</el-button>
          </header>
          <p v-if="!criteriaList().length" class="empty-line">还没有评分标准。</p>
          <div v-for="(criterion, index) in criteriaList()" :key="criterion.key ?? index" class="criterion-row">
            <el-input size="small" :model-value="criterion.label" placeholder="评分项名称" @update:model-value="(v: string) => updateCriterion(index, 'label', v)" />
            <el-input-number
              size="small"
              :model-value="Number(criterion.weight ?? 0)"
              :min="0"
              :max="1"
              :step="0.05"
              controls-position="right"
              style="width: 110px"
              @change="(v: number | undefined) => updateCriterion(index, 'weight', Number(v ?? 0))"
            />
            <el-input size="small" :model-value="criterion.description ?? ''" placeholder="评价说明" @update:model-value="(v: string) => updateCriterion(index, 'description', v)" />
            <el-button text type="danger" size="small" @click="removeCriterion(index)">删除</el-button>
          </div>
        </section>

        <section v-if="parsed" class="panel-section form-section">
          <header class="section-head"><h2>采样与高级 JSON</h2></header>
          <label class="field inline-field">
            <span class="field-label">周期采样角度步长（°）</span>
            <el-input-number
              :model-value="Number(parsed?.sampling?.angle_step ?? 2)"
              :min="0.5"
              :max="30"
              :step="0.5"
              size="small"
              controls-position="right"
              style="width: 120px"
              @change="updateSamplingStep"
            />
          </label>
          <el-collapse style="margin-top: 12px">
            <el-collapse-item title="高级配置 JSON" name="json">
              <p class="field-hint">配置仅允许白名单字段：model_binding / parameters / outputs / sampling / guide / questions / evaluation；不执行任何脚本。</p>
              <el-input v-model="form.configText" type="textarea" :rows="16" class="mono-input" spellcheck="false" @input="validation = null" />
              <div v-if="!parsed" class="inline-error" role="alert">{{ configParseError }}</div>
            </el-collapse-item>
          </el-collapse>
          <div v-if="formError" class="inline-error" role="alert" style="margin-top: 10px">{{ formError }}</div>
        </section>
      </div>

      <aside class="editor-side">
        <section class="side-card">
          <h3>绑定模型</h3>
          <div v-if="selectedAsset" class="asset-summary">
            <div class="asset-name">{{ selectedAsset.name }}</div>
            <div class="mm-muted asset-meta">{{ selectedAsset.glb_path ? 'GLB 模型' : '参数化图元' }} · {{ selectedAsset.status === 'published' ? '已发布' : selectedAsset.status === 'draft' ? '草稿' : '已归档' }}</div>
          </div>
          <p v-else class="empty-line">尚未选择三维模型。</p>
          <p class="side-note">模型负责几何与运动学数据，实验配置定义参数、问题与评分；二者独立保存。</p>
        </section>

        <section class="side-card">
          <div class="side-head">
            <h3>配置校验</h3>
            <el-button size="small" type="primary" plain :loading="validating" @click="validateForm">校验配置</el-button>
          </div>
          <p v-if="!validation" class="empty-line">保存草稿不要求校验通过；发布前系统会按模型约束、参数范围、问题与评分进行校验。</p>
          <template v-else>
            <StatusBadge :label="validation.valid ? '配置校验通过' : '配置校验未通过'" :tone="validation.valid ? 'success' : 'danger'" />
            <ul v-if="validation.errors.length" class="validation-list errors">
              <li v-for="(err, idx) in validation.errors" :key="idx">{{ err }}</li>
            </ul>
            <ul v-if="validation.warnings.length" class="validation-list warnings">
              <li v-for="(warn, idx) in validation.warnings" :key="idx">{{ warn }}</li>
            </ul>
            <div v-if="validation.valid && Object.keys(validation.stats ?? {}).length" class="validation-stats">
              <span v-for="(value, key) in validation.stats" :key="key">{{ key }}：{{ value }}</span>
            </div>
          </template>
        </section>

        <section class="side-card">
          <h3>发布提示</h3>
          <p class="side-note">发布由后端再次校验模型可用性与完整求解周期；「运行预览」不创建学生记录，也不保存正式成绩。</p>
        </section>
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
  grid-template-columns: minmax(0, 1fr) 340px;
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
  justify-content: space-between;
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

.span2 {
  grid-column: 1 / -1;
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

.inline-field {
  max-width: 280px;
}

.field-hint {
  margin: 0;
  font-size: 12px;
  line-height: 1.6;
  color: var(--mm-text-muted);
}

.template-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  margin-top: 12px;
}

.param-table-wrap {
  overflow-x: auto;
  border: 1px solid var(--mm-border);
  border-radius: 6px;
}

.edit-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12.5px;
}

.edit-table th,
.edit-table td {
  padding: 6px 8px;
  border-bottom: 1px solid var(--el-border-color-lighter);
  text-align: left;
  vertical-align: middle;
}

.edit-table th {
  background: var(--mm-surface-subtle);
  font-weight: 600;
  color: var(--mm-text-secondary);
  white-space: nowrap;
}

.edit-table td:first-child {
  min-width: 118px;
}

.edit-table td:nth-child(2) {
  min-width: 78px;
}

.edit-table td .el-input {
  min-width: 76px;
}

.binding-code {
  font-family: var(--mm-font-mono);
  font-size: 11.5px;
  color: var(--mm-text-secondary);
  white-space: nowrap;
}

.output-list {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
  align-items: center;
  margin-top: 10px;
  font-size: 12px;
}

.output-title {
  font-weight: 600;
  color: var(--mm-text-secondary);
  margin-right: 4px;
}

.output-chip {
  border: 1px solid var(--mm-border);
  background: var(--mm-surface-subtle);
  border-radius: 4px;
  padding: 1px 6px;
  color: var(--mm-text-secondary);
}

.question-group-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  margin: 10px 0 6px;
}

.question-group-head h3 {
  margin: 0;
  font-size: 13.5px;
  font-weight: 600;
}

.question-edit {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 10px 0;
  border-top: 1px dashed var(--el-border-color-lighter);
}

.question-edit-top {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.q-index {
  width: 22px;
  color: var(--mm-text-muted);
  font-size: 12px;
}

.criterion-row {
  display: grid;
  grid-template-columns: 1.1fr 110px 1.6fr auto;
  gap: 8px;
  align-items: center;
  padding: 6px 0;
  border-top: 1px dashed var(--el-border-color-lighter);
}

.editor-side {
  display: flex;
  flex-direction: column;
  gap: 14px;
  position: sticky;
  top: 12px;
}

.side-card {
  background: var(--mm-surface);
  border: 1px solid var(--mm-border);
  border-radius: var(--mm-radius-panel);
  padding: 14px 16px;
}

.side-card h3 {
  margin: 0 0 8px;
  font-size: 14px;
  font-weight: 600;
}

.side-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 8px;
}

.side-head h3 {
  margin: 0;
}

.asset-name {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--mm-text);
}

.asset-meta {
  margin-top: 2px;
  font-size: 12px;
}

.side-note {
  margin: 8px 0 0;
  font-size: 12px;
  line-height: 1.65;
  color: var(--mm-text-secondary);
}

.empty-line {
  margin: 4px 0;
  font-size: 12.5px;
  color: var(--mm-text-muted);
}

.validation-list {
  margin: 8px 0 0;
  padding-left: 18px;
  font-size: 12px;
  line-height: 1.6;
}

.validation-list.errors {
  color: var(--mm-danger);
}

.validation-list.warnings {
  color: var(--mm-warning);
}

.validation-stats {
  display: flex;
  flex-direction: column;
  gap: 2px;
  margin-top: 8px;
  font-size: 12px;
  color: var(--mm-text-secondary);
  font-variant-numeric: tabular-nums;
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

@media (max-width: 1120px) {
  .editor-layout {
    grid-template-columns: 1fr;
  }
  .editor-side {
    position: static;
  }
}

@media (max-width: 760px) {
  .form-grid {
    grid-template-columns: 1fr;
  }
  .criterion-row {
    grid-template-columns: 1fr;
  }
}
</style>
