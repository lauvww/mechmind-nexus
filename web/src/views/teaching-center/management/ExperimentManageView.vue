<script setup lang="ts">
/**
 * 教师实验管理：创建/编辑实验配置（版本化）、配置校验、发布/下架与预览。
 * 教学配置与 GLB manifest 分开保存；发布前必须通过求解器/绑定/资产校验。
 */
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import Asset3DViewer from '@/components/Asset3DViewer.vue'
import * as api from '@/api/experiments'
import * as coursesApi from '@/api/courses'
import * as mech from '@/api/mechmind'
import type { ExperimentPayload, ValidationReport } from '@/api/experiments'
import type { Asset3D, Course, KnowledgePoint } from '@/api/types'
import { mediaUrl } from '@/utils/media'
import { formatDateTime } from '@/utils/format'

const router = useRouter()
const loading = ref(false)
const rows = ref<ExperimentPayload[]>([])
const statusFilter = ref('')
const assets = ref<Asset3D[]>([])
const courses = ref<Course[]>([])
const kps = ref<KnowledgePoint[]>([])
const kpLoading = ref(false)

const dialogVisible = ref(false)
const editingId = ref<number | null>(null)
const saving = ref(false)
const validating = ref(false)
const validation = ref<ValidationReport | null>(null)
const form = reactive({
  asset_id: null as number | null,
  title: '',
  description: '',
  experiment_type: 'kinematics',
  difficulty: 'basic',
  course_uuid: '',
  kp_ids: [] as number[],
  configText: '',
})

const previewVisible = ref(false)
const previewLoading = ref(false)
const previewData = ref<{ experiment: ExperimentPayload; validation: ValidationReport; asset_manifest: Record<string, any> } | null>(null)
const previewExp = ref<ExperimentPayload | null>(null)

const selectedAsset = computed(() => assets.value.find((a) => a.id === form.asset_id) ?? null)
const previewUrl = computed(() => mediaUrl(previewExp.value?.asset_glb_path ?? ''))
const previewManifest = computed(() => previewExp.value?.asset?.manifest ?? null)
const isEdit = computed(() => editingId.value !== null)

const TYPE_OPTIONS = [
  { value: 'kinematics', label: '机构运动实验（kinematics）' },
  { value: 'transmission', label: '传动关系实验（transmission）' },
  { value: 'assembly', label: '结构与装配实验（assembly）' },
  { value: 'engineering_parameter', label: '工程参数实验（engineering_parameter）' },
]
const STATUS_LABEL: Record<string, string> = { draft: '草稿', published: '已发布', offline: '已下架' }
const STATUS_TYPE: Record<string, 'info' | 'success' | 'warning'> = {
  draft: 'info',
  published: 'success',
  offline: 'warning',
}

onMounted(async () => {
  await load()
  try {
    const [courseList, assetList] = await Promise.all([
      coursesApi.listCourses(),
      mech.listAssets(undefined, true),
    ])
    courses.value = courseList
    assets.value = assetList
  } catch {
    courses.value = []
    assets.value = []
  }
})

async function load(): Promise<void> {
  loading.value = true
  try {
    const params: Record<string, any> = {}
    if (statusFilter.value) params.status = statusFilter.value
    rows.value = (await api.listManage(params)).experiments
  } catch {
    rows.value = []
  } finally {
    loading.value = false
  }
}

watch(statusFilter, load)

// ---------------------------------------------------------------------------
// 配置模板生成
// ---------------------------------------------------------------------------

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

function parseConfig(): Record<string, any> | null {
  try {
    const parsed = JSON.parse(form.configText || '{}')
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      ElMessage.error('实验配置必须是 JSON 对象')
      return null
    }
    return parsed
  } catch (error) {
    ElMessage.error(`配置 JSON 解析失败：${(error as Error).message}`)
    return null
  }
}

watch(
  () => form.course_uuid,
  async (uuid, old) => {
    if (!uuid) {
      kps.value = []
      return
    }
    if (old && uuid !== old && !isEdit.value) form.kp_ids = []
    kpLoading.value = true
    try {
      const detail = await coursesApi.getCourse(uuid)
      kps.value = detail.knowledge_points ?? []
    } catch {
      kps.value = []
    } finally {
      kpLoading.value = false
    }
  },
)

async function openCreate(): Promise<void> {
  editingId.value = null
  validation.value = null
  form.asset_id = null
  form.title = ''
  form.description = ''
  form.experiment_type = 'kinematics'
  form.difficulty = 'basic'
  form.course_uuid = ''
  form.kp_ids = []
  form.configText = ''
  dialogVisible.value = true
}

async function openEdit(row: ExperimentPayload): Promise<void> {
  editingId.value = row.id
  validation.value = null
  form.asset_id = row.asset_id
  form.title = row.title
  form.description = row.description
  form.experiment_type = row.experiment_type
  form.difficulty = row.difficulty
  form.kp_ids = row.knowledge_points.map((kp) => kp.id)
  form.course_uuid = row.knowledge_points[0]?.course_uuid ?? ''
  dialogVisible.value = true
  try {
    const detail = await api.getExperiment(row.id)
    form.configText = JSON.stringify(detail.config ?? {}, null, 2)
    if (form.course_uuid) {
      kpLoading.value = true
      const course = await coursesApi.getCourse(form.course_uuid)
      kps.value = course.knowledge_points ?? []
      kpLoading.value = false
    }
  } catch (error) {
    ElMessage.error((error as Error).message)
  }
}

async function validateForm(): Promise<void> {
  if (!form.asset_id) {
    ElMessage.warning('请先选择三维资产')
    return
  }
  const config = parseConfig()
  if (!config) return
  validating.value = true
  try {
    validation.value = await api.validateConfig({
      asset_id: form.asset_id,
      experiment_type: form.experiment_type,
      config,
    })
  } finally {
    validating.value = false
  }
}

async function saveExperiment(): Promise<void> {
  if (!form.asset_id) {
    ElMessage.warning('请选择关联三维资产')
    return
  }
  if (!form.title.trim()) {
    ElMessage.warning('请输入实验名称')
    return
  }
  const config = parseConfig()
  if (!config) return
  saving.value = true
  try {
    const payload = {
      asset_id: form.asset_id,
      title: form.title.trim(),
      description: form.description,
      experiment_type: form.experiment_type,
      config,
      knowledge_point_ids: form.kp_ids,
    }
    if (editingId.value) {
      await api.updateExperiment(editingId.value, payload)
      ElMessage.success('实验已更新' + '（配置变更时版本号已递增）')
    } else {
      await api.createExperiment(payload)
      ElMessage.success('实验草稿已创建')
    }
    dialogVisible.value = false
    await load()
  } finally {
    saving.value = false
  }
}

async function publish(row: ExperimentPayload): Promise<void> {
  try {
    await api.publishExperiment(row.id)
    ElMessage.success('实验已发布')
    await load()
  } catch {
    // 全局拦截器已提示具体校验失败原因
  }
}

async function offline(row: ExperimentPayload): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `下架后学生将无法在实验大厅看到「${row.title}」，已有实验记录仍保留可查。确定下架？`,
      '下架实验',
      { type: 'warning' },
    )
  } catch {
    return
  }
  await api.offlineExperiment(row.id)
  ElMessage.success('实验已下架')
  await load()
}

async function openPreview(row: ExperimentPayload): Promise<void> {
  previewVisible.value = true
  previewLoading.value = true
  previewData.value = null
  previewExp.value = row
  try {
    const data = await api.previewExperiment(row.id)
    previewData.value = data
    previewExp.value = data.experiment
  } catch {
    previewVisible.value = false
  } finally {
    previewLoading.value = false
  }
}

function enterPreviewWorkspace(row: ExperimentPayload): void {
  previewVisible.value = false
  router.push({
    name: 'tc-experiment-run',
    params: { experimentId: String(row.id) },
    query: { preview: '1', from: 'manage' },
  })
}

function goCenter(): void {
  router.push({ name: 'tc-experiments' })
}
</script>

<template>
  <div class="manage-page">
    <div class="page-head">
      <div>
        <h1>教师实验管理</h1>
        <p>
          创建与配置虚拟实验：选择现有三维资产、关联课程知识点、配置参数白名单、输出绑定、教学流程与评价标准。
          发布前系统校验资产 manifest、求解器支持约束、自由度与完整周期可解性。
        </p>
      </div>
      <div class="head-actions">
        <el-button @click="goCenter">返回实验目录</el-button>
        <el-button type="primary" @click="openCreate">
          <el-icon><Plus /></el-icon> 新建实验
        </el-button>
      </div>
    </div>

    <div class="toolbar">
      <el-radio-group v-model="statusFilter" size="small">
        <el-radio-button value="">全部</el-radio-button>
        <el-radio-button value="draft">草稿</el-radio-button>
        <el-radio-button value="published">已发布</el-radio-button>
        <el-radio-button value="offline">已下架</el-radio-button>
      </el-radio-group>
      <span class="count-note">共 {{ rows.length }} 个实验</span>
    </div>

    <el-table v-loading="loading" :data="rows" border size="small" style="width: 100%">
      <el-table-column label="实验名称" min-width="220">
        <template #default="{ row }">
          <div class="cell-title">{{ row.title }}</div>
          <div class="cell-sub">{{ row.description }}</div>
        </template>
      </el-table-column>
      <el-table-column label="类型 / 难度" width="140">
        <template #default="{ row }">
          <el-tag size="small" :type="row.experiment_type === 'transmission' ? 'warning' : 'primary'">
            {{ row.experiment_type }}
          </el-tag>
          <div class="cell-sub" style="margin-top: 4px">{{ row.difficulty_label }}</div>
        </template>
      </el-table-column>
      <el-table-column label="关联资产" min-width="150">
        <template #default="{ row }">
          <div>{{ row.asset_name }}</div>
          <div class="cell-sub">
            {{ row.motion_system === 'kinematics' ? '约束图运动学' : row.motion_system === 'motions' ? '声明式 motions' : row.motion_system }}
          </div>
        </template>
      </el-table-column>
      <el-table-column label="关联知识点" min-width="180">
        <template #default="{ row }">
          <div v-if="!row.knowledge_points?.length" class="cell-sub">未关联</div>
          <div v-for="kp in row.knowledge_points || []" :key="kp.id" class="cell-sub">
            {{ kp.course_name }} · {{ kp.title }}
          </div>
        </template>
      </el-table-column>
      <el-table-column label="版本" width="70" align="center">
        <template #default="{ row }">v{{ row.config_version }}</template>
      </el-table-column>
      <el-table-column label="状态" width="90">
        <template #default="{ row }">
          <el-tag size="small" :type="STATUS_TYPE[row.status]">{{ STATUS_LABEL[row.status] }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column label="记录数" width="100" align="center">
        <template #default="{ row }">
          <div>{{ row.submitted_count ?? 0 }} / {{ row.attempt_count ?? 0 }}</div>
          <div class="cell-sub">已提交/全部</div>
        </template>
      </el-table-column>
      <el-table-column label="更新时间" width="150">
        <template #default="{ row }">
          <span class="cell-sub">{{ formatDateTime(row.updated_at) }}</span>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="250" fixed="right">
        <template #default="{ row }">
          <el-button size="small" link type="primary" @click="openEdit(row)">编辑</el-button>
          <el-button size="small" link type="primary" @click="openPreview(row)">预览</el-button>
          <el-button
            v-if="row.status !== 'published'"
            size="small"
            link
            type="success"
            @click="publish(row)"
          >
            发布
          </el-button>
          <el-button v-else size="small" link type="warning" @click="offline(row)">下架</el-button>
          <el-button size="small" link @click="enterPreviewWorkspace(row)">运行预览</el-button>
        </template>
      </el-table-column>
    </el-table>

    <!-- 编辑弹窗 -->
    <el-dialog
      v-model="dialogVisible"
      :title="isEdit ? `编辑实验 #${editingId}` : '新建虚拟实验'"
      width="900px"
      top="5vh"
      destroy-on-close
    >
      <el-form label-width="96px" size="small">
        <el-row :gutter="14">
          <el-col :span="12">
            <el-form-item label="关联三维资产" required>
              <el-select v-model="form.asset_id" filterable placeholder="选择现有三维资产" style="width: 100%">
                <el-option
                  v-for="asset in assets"
                  :key="asset.id"
                  :label="`${asset.name}（${asset.glb_path ? 'GLB' : '参数化图元'}${asset.status !== 'published' ? ' · 未发布' : ''}）`"
                  :value="asset.id"
                />
              </el-select>
            </el-form-item>
          </el-col>
          <el-col :span="12">
            <el-form-item label="实验类型" required>
              <el-select v-model="form.experiment_type" style="width: 100%">
                <el-option v-for="t in TYPE_OPTIONS" :key="t.value" :label="t.label" :value="t.value" />
              </el-select>
            </el-form-item>
          </el-col>
          <el-col :span="16">
            <el-form-item label="实验名称" required>
              <el-input v-model="form.title" maxlength="300" placeholder="例如：曲柄滑块机构运动分析实验" />
            </el-form-item>
          </el-col>
          <el-col :span="8">
            <el-form-item label="难度">
              <el-select v-model="form.difficulty" style="width: 100%">
                <el-option label="基础" value="basic" />
                <el-option label="进阶" value="intermediate" />
                <el-option label="综合" value="advanced" />
              </el-select>
            </el-form-item>
          </el-col>
          <el-col :span="24">
            <el-form-item label="实验简介">
              <el-input v-model="form.description" type="textarea" :rows="2" maxlength="3000" />
            </el-form-item>
          </el-col>
          <el-col :span="8">
            <el-form-item label="所属课程">
              <el-select v-model="form.course_uuid" filterable placeholder="选择课程以加载知识点" style="width: 100%">
                <el-option v-for="c in courses" :key="c.course_uuid" :label="c.name" :value="c.course_uuid" />
              </el-select>
            </el-form-item>
          </el-col>
          <el-col :span="16">
            <el-form-item label="关联知识点">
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
                <el-option v-for="kp in kps" :key="kp.id" :label="`${kp.chapter_no ? `第${kp.chapter_no}章 ` : ''}${kp.title}`" :value="kp.id" />
              </el-select>
            </el-form-item>
          </el-col>
          <el-col :span="24">
            <el-form-item label="实验配置 JSON" required>
              <div class="config-tools">
                <el-button size="small" @click="form.configText = generateTemplate()">按所选资产生成模板</el-button>
                <el-button size="small" @click="validateForm" :loading="validating">校验配置</el-button>
                <span class="config-hint">
                  配置只允许白名单字段（model_binding / parameters / outputs / sampling / guide / questions / evaluation），禁止任何脚本字段。
                </span>
              </div>
              <el-input
                v-model="form.configText"
                type="textarea"
                :rows="15"
                spellcheck="false"
                class="config-editor"
                placeholder="点击「按所选资产生成模板」快速开始，或粘贴实验配置 JSON"
              />
            </el-form-item>
          </el-col>
        </el-row>
      </el-form>

      <el-alert
        v-if="validation"
        :type="validation.valid ? 'success' : 'error'"
        :title="validation.valid ? '配置校验通过（发布前仍会再次校验资产发布状态）' : '配置校验未通过'"
        :closable="false"
        show-icon
        style="margin-bottom: 8px"
      />
      <div v-if="validation" class="validation-box">
        <div v-for="(err, idx) in validation.errors" :key="idx" class="validation-error">• {{ err }}</div>
        <div v-for="(warn, idx) in validation.warnings" :key="`w-${idx}`" class="validation-warn">• {{ warn }}</div>
        <div v-if="validation.valid && Object.keys(validation.stats || {}).length" class="validation-stats">
          统计：{{ JSON.stringify(validation.stats) }}
        </div>
      </div>

      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="saveExperiment">保存草稿</el-button>
      </template>
    </el-dialog>

    <!-- 预览弹窗 -->
    <el-dialog v-model="previewVisible" title="实验预览与发布前校验" width="980px" top="5vh" destroy-on-close>
      <div v-loading="previewLoading">
        <template v-if="previewData && previewExp">
          <el-alert
            :type="previewData.validation.valid ? 'success' : 'error'"
            :title="previewData.validation.valid ? '校验通过：资产、绑定、约束与参数范围均合法' : '校验未通过'"
            :closable="false"
            show-icon
            style="margin-bottom: 10px"
          />
          <div v-if="previewData.validation.errors.length" class="validation-box" style="margin-bottom: 10px">
            <div v-for="(err, idx) in previewData.validation.errors" :key="idx" class="validation-error">• {{ err }}</div>
          </div>
          <div v-for="(warn, idx) in previewData.validation.warnings" :key="`pw-${idx}`" class="validation-warn">• {{ warn }}</div>

          <el-row :gutter="14">
            <el-col :span="14">
              <div class="preview-viewer">
                <Asset3DViewer
                  :glb-path="previewUrl"
                  :manifest="previewManifest"
                  :external-motion="true"
                />
              </div>
              <el-button
                type="primary"
                style="margin-top: 10px"
                @click="enterPreviewWorkspace(previewExp)"
              >
                进入实验工作区运行预览（不保存学生记录）
              </el-button>
            </el-col>
            <el-col :span="10">
              <div class="preview-info">
                <h3>{{ previewExp.title }}</h3>
                <el-tag size="small">{{ previewExp.experiment_type }}</el-tag>
                <el-tag size="small" type="info" style="margin-left: 6px">v{{ previewExp.config_version }}</el-tag>
                <p class="preview-goal">{{ previewExp.goal }}</p>
                <div class="preview-meta">关联资产：{{ previewExp.asset_name }}（{{ previewExp.asset?.status }}）</div>
                <div class="preview-meta">运动系统：{{ previewExp.motion_system }}</div>
                <div class="preview-meta">知识点：
                  <span v-for="kp in previewExp.knowledge_points" :key="kp.id">{{ kp.title }}；</span>
                </div>
                <h4>可调参数（{{ previewExp.config?.parameters?.length ?? 0 }}）</h4>
                <div v-for="p in previewExp.config?.parameters ?? []" :key="p.key" class="preview-param">
                  <b>{{ p.label }}</b>（{{ p.unit || '—' }}） {{ p.min }}~{{ p.max }}，默认 {{ p.default }} → <code>{{ p.binding }}</code>
                </div>
                <h4>输出数据（{{ previewExp.config?.outputs?.length ?? 0 }}）</h4>
                <div v-for="o in previewExp.config?.outputs ?? []" :key="o.key" class="preview-param">
                  <b>{{ o.label }}</b>（{{ o.unit || '—' }}） → <code>{{ o.source }}</code>
                </div>
                <h4>教学流程问题</h4>
                <div class="preview-meta">
                  预测 {{ previewExp.config?.questions?.prediction?.length ?? 0 }} 题 ·
                  分析 {{ previewExp.config?.questions?.analysis?.length ?? 0 }} 题 ·
                  评价标准 {{ previewExp.config?.evaluation?.criteria?.length ?? 0 }} 项
                </div>
              </div>
            </el-col>
          </el-row>
        </template>
      </div>
    </el-dialog>
  </div>
</template>

<style scoped>
.manage-page {
  padding: 20px 24px 32px;
  max-width: 1440px;
  margin: 0 auto;
}
.page-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 20px;
  margin-bottom: 14px;
}
.page-head h1 {
  margin: 0 0 6px;
  font-size: 20px;
}
.page-head p {
  margin: 0;
  font-size: 12.5px;
  color: #64748b;
  line-height: 1.6;
  max-width: 820px;
}
.head-actions {
  display: flex;
  gap: 8px;
  flex-shrink: 0;
}
.toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 10px;
}
.count-note {
  font-size: 12px;
  color: #64748b;
}
.cell-title {
  font-weight: 600;
  color: #0f172a;
}
.cell-sub {
  font-size: 11.5px;
  color: #64748b;
  line-height: 1.5;
}
.config-tools {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 6px;
  flex-wrap: wrap;
}
.config-hint {
  font-size: 11px;
  color: #94a3b8;
}
.config-editor :deep(textarea) {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 12px;
  line-height: 1.5;
}
.validation-box {
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  padding: 8px 10px;
  font-size: 12px;
  line-height: 1.6;
}
.validation-error {
  color: #b91c1c;
}
.validation-warn {
  color: #b45309;
}
.validation-stats {
  color: #475569;
  margin-top: 4px;
}
.preview-viewer {
  height: 420px;
  border: 1px solid var(--mm-border);
  border-radius: 8px;
  overflow: hidden;
}
.preview-info {
  font-size: 12.5px;
  color: #334155;
  line-height: 1.7;
}
.preview-info h3 {
  margin: 0 0 6px;
}
.preview-info h4 {
  margin: 12px 0 4px;
  font-size: 12.5px;
  color: #1e293b;
}
.preview-goal {
  margin: 8px 0;
  color: #475569;
}
.preview-meta {
  font-size: 12px;
  color: #64748b;
}
.preview-param {
  font-size: 12px;
  padding: 2px 0;
  border-bottom: 1px dashed #e2e8f0;
}
.preview-param code {
  background: #f1f5f9;
  padding: 1px 4px;
  border-radius: 3px;
  font-size: 11px;
}
</style>
