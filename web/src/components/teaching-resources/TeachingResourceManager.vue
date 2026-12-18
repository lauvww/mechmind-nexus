<script setup lang="ts">
/**
 * 教师端：某章级知识点的三维教学资源关联管理。
 * 添加只选已有模型；配置角色/顺序/教学说明/重点零件；关联不改模型。
 */
import { computed, reactive, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import * as teachingApi from '@/api/teachingResources'
import { listCatalog } from '@/api/experiments'
import type { ExperimentPayload } from '@/api/experiments'
import FocusNodeSelector from './FocusNodeSelector.vue'
import AssetTeachingPicker from './AssetTeachingPicker.vue'
import {
  TEACHING_ROLE_LABEL,
  TEACHING_ROLE_TONE,
  manifestNodes,
  nodeLabel,
} from '@/utils/teachingResources'
import type { Asset3D, TeachingExperimentItem, TeachingResourceItem } from '@/api/types'

const props = defineProps<{
  modelValue: boolean
  kpId: number
  kpTitle?: string
}>()

const emit = defineEmits<{
  (e: 'update:modelValue', value: boolean): void
}>()

const visible = computed({
  get: () => props.modelValue,
  set: (value: boolean) => emit('update:modelValue', value),
})

const loading = ref(false)
const saving = ref(false)
const loadError = ref('')
const resources = ref<TeachingResourceItem[]>([])
const experiments = ref<TeachingExperimentItem[]>([])
const experimentOptions = ref<ExperimentPayload[]>([])
const pickedExperimentId = ref<number | null>(null)
const canManage = ref(false)
const pickerOpen = ref(false)
const savingExperiment = ref(false)

const EXPERIMENT_TYPE_LABEL: Record<string, string> = {
  kinematics: '机构运动',
  transmission: '传动关系',
  assembly: '结构装配',
  engineering_parameter: '工程参数',
}

const availableExperimentOptions = computed(() => {
  const linked = new Set(experiments.value.map((row) => Number(row.id)))
  return experimentOptions.value.filter((row) => !linked.has(Number(row.id)))
})

const configDialog = ref(false)
const editing = ref<TeachingResourceItem | null>(null)
const form = reactive({
  display_role: 'supplementary' as 'primary' | 'supplementary' | 'reference',
  display_order: 10,
  learning_note: '',
  focus_nodes: [] as string[],
  node_notes: {} as Record<string, string>,
})

const editingNodes = computed(() =>
  editing.value ? manifestNodes(editing.value.asset.manifest) : [],
)
const excludedIds = computed(() => resources.value.map((row) => row.asset_id))

async function load(): Promise<void> {
  if (!props.kpId) return
  loading.value = true
  loadError.value = ''
  try {
    const data = await teachingApi.getTeachingResources(props.kpId, true)
    resources.value = data.resources
    experiments.value = data.experiments ?? []
    canManage.value = data.can_manage
    if (canManage.value) void loadExperimentOptions()
  } catch (error) {
    loadError.value = error instanceof Error ? error.message : '加载关联资源失败'
  } finally {
    loading.value = false
  }
}

async function loadExperimentOptions(): Promise<void> {
  try {
    const data = await listCatalog()
    experimentOptions.value = data.experiments
  } catch {
    experimentOptions.value = []
  }
}

watch(
  () => [props.modelValue, props.kpId] as const,
  ([open]) => {
    if (open) load()
  },
  { immediate: true },
)

function roleLabel(role: string): string {
  return TEACHING_ROLE_LABEL[role] ?? role
}

function focusSummary(row: TeachingResourceItem): string {
  if (!row.focus_nodes.length) return '未设置重点零件'
  return row.focus_nodes.map((name) => nodeLabel(row.asset.manifest, name, row.node_labels)).join('、')
}

async function onPickAsset(asset: Asset3D): Promise<void> {
  try {
    saving.value = true
    await teachingApi.addTeachingResource(props.kpId, {
      asset_id: asset.id,
      display_role: 'supplementary',
    })
    pickerOpen.value = false
    ElMessage.success(`已添加「${asset.name}」，可继续配置角色与重点零件`)
    await load()
  } catch {
    // 拦截器已提示
  } finally {
    saving.value = false
  }
}

function openConfig(row: TeachingResourceItem): void {
  editing.value = row
  form.display_role = row.display_role
  form.display_order = row.display_order
  form.learning_note = row.learning_note
  // Manifest 删除节点后只回填仍有效的节点，避免带着失效值提交被 422 卡住。
  const validNames = new Set(manifestNodes(row.asset.manifest).map((node) => node.name))
  form.focus_nodes = row.focus_nodes.filter((name) => validNames.has(name))
  form.node_notes = Object.fromEntries(
    Object.entries(row.node_notes).filter(([name]) => validNames.has(name)),
  )
  configDialog.value = true
}

async function saveConfig(): Promise<void> {
  if (!editing.value) return
  saving.value = true
  try {
    await teachingApi.updateTeachingResource(props.kpId, editing.value.id, {
      display_role: form.display_role,
      display_order: form.display_order,
      learning_note: form.learning_note,
      focus_nodes: form.focus_nodes,
      node_notes: form.node_notes,
    })
    ElMessage.success('关联配置已保存')
    configDialog.value = false
    await load()
  } catch {
    // 拦截器已提示
  } finally {
    saving.value = false
  }
}

async function setPrimary(row: TeachingResourceItem): Promise<void> {
  try {
    await teachingApi.setPrimaryTeachingResource(props.kpId, row.id)
    ElMessage.success('已设为主资源')
    await load()
  } catch {
    // 拦截器已提示
  }
}

async function move(index: number, delta: number): Promise<void> {
  const target = index + delta
  if (target < 0 || target >= resources.value.length) return
  const ids = resources.value.map((row) => row.id)
  ;[ids[index], ids[target]] = [ids[target], ids[index]]
  try {
    const data = await teachingApi.reorderTeachingResources(props.kpId, ids)
    resources.value = data.resources
    experiments.value = data.experiments ?? []
    canManage.value = data.can_manage
    if (canManage.value) void loadExperimentOptions()
  } catch {
    await load()
  }
}

async function onAddExperiment(): Promise<void> {
  if (!pickedExperimentId.value) return
  savingExperiment.value = true
  try {
    await teachingApi.addTeachingExperiment(props.kpId, {
      experiment_id: pickedExperimentId.value,
    })
    ElMessage.success('已关联虚拟实验')
    pickedExperimentId.value = null
    await load()
  } catch {
    // 拦截器已提示
  } finally {
    savingExperiment.value = false
  }
}

async function moveExperiment(index: number, delta: number): Promise<void> {
  const target = index + delta
  if (target < 0 || target >= experiments.value.length) return
  const ids = experiments.value.map((row) => Number(row.id))
  ;[ids[index], ids[target]] = [ids[target], ids[index]]
  try {
    const data = await teachingApi.reorderTeachingExperiments(props.kpId, ids)
    experiments.value = data.experiments
  } catch {
    await load()
  }
}

async function removeExperiment(row: TeachingExperimentItem): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `解除知识点与虚拟实验「${row.name}」的关联？不会删除实验本身。`,
      '移除实验关联',
      { type: 'warning' },
    )
  } catch {
    return
  }
  try {
    await teachingApi.removeTeachingExperiment(props.kpId, Number(row.id))
    ElMessage.success('已移除虚拟实验关联')
    await load()
  } catch {
    // 拦截器已提示
  }
}

async function remove(row: TeachingResourceItem): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `移除知识点与模型「${row.asset.name}」的关联？只解除教学关联，不删除三维模型。`,
      '移除关联',
      { type: 'warning' },
    )
  } catch {
    return
  }
  try {
    await teachingApi.removeTeachingResource(props.kpId, row.id)
    ElMessage.success('已移除关联')
    await load()
  } catch {
    // 拦截器已提示
  }
}
</script>

<template>
  <el-dialog
    v-model="visible"
    :title="`三维教学资源 · ${kpTitle || `知识点 ${kpId}`}`"
    width="920px"
    top="5vh"
    class="teaching-resource-manager"
  >
    <div class="manager-toolbar">
      <div class="mm-muted toolbar-tip">
        关联只选择已有模型，可多课程/多知识点复用；教学说明与重点零件属于关联配置，不写入模型 Manifest。
      </div>
      <el-button type="primary" size="small" :disabled="!canManage" @click="pickerOpen = true">
        添加三维模型
      </el-button>
    </div>

    <el-alert v-if="!canManage && !loading" type="warning" :closable="false" show-icon class="deny" title="只有课程负责人或管理员可以维护关联" />
    <el-alert v-if="loadError" type="error" :closable="false" :title="loadError" show-icon>
      <el-button size="small" @click="load">重试</el-button>
    </el-alert>
    <el-skeleton v-else-if="loading" :rows="4" animated />
    <el-empty v-else-if="!resources.length" description="该知识点还没有关联三维模型" :image-size="70" />
    <div v-else class="manager-list">
      <div v-for="(row, index) in resources" :key="row.id" class="manager-item">
        <div class="item-head">
          <div class="item-title-row">
            <span class="order-index">{{ index + 1 }}</span>
            <span class="item-name">{{ row.asset.name }}</span>
            <el-tag size="small" :type="TEACHING_ROLE_TONE[row.display_role] ?? 'info'" effect="plain">
              {{ roleLabel(row.display_role) }}
            </el-tag>
            <el-tag v-if="row.asset.status !== 'published'" size="small" type="warning" effect="plain">
              {{ row.asset.status === 'draft' ? '草稿' : '已归档' }}
            </el-tag>
          </div>
          <div class="item-actions">
            <el-button size="small" :disabled="!canManage || index === 0" @click="move(index, -1)">上移</el-button>
            <el-button size="small" :disabled="!canManage || index === resources.length - 1" @click="move(index, 1)">下移</el-button>
            <el-button size="small" :disabled="!canManage || row.display_role === 'primary'" @click="setPrimary(row)">
              设为主资源
            </el-button>
            <el-button size="small" type="primary" plain :disabled="!canManage" @click="openConfig(row)">
              配置
            </el-button>
            <el-button size="small" type="danger" plain :disabled="!canManage" @click="remove(row)">移除</el-button>
          </div>
        </div>
        <div class="item-meta">
          <span>顺序 {{ row.display_order }}</span>
          <span>重点零件：{{ focusSummary(row) }}</span>
        </div>
        <div v-if="row.learning_note" class="item-note">{{ row.learning_note }}</div>
        <div v-if="row.invalid_focus_nodes?.length" class="item-warn">
          模型 Manifest 中已不存在的重点节点：{{ row.invalid_focus_nodes.join('、') }}（已忽略）
        </div>
      </div>
    </div>

    <div class="experiments-section">
      <div class="manager-toolbar">
        <div class="section-title">
          关联虚拟实验
          <span class="mm-muted section-tip">复用实验中心已有发布实验；仅关联，不复制实验配置。</span>
        </div>
        <div v-if="canManage" class="experiment-add-row">
          <el-select
            v-model="pickedExperimentId"
            filterable
            clearable
            placeholder="选择已发布虚拟实验"
            style="width: 230px"
            :loading="savingExperiment"
          >
            <el-option
              v-for="item in availableExperimentOptions"
              :key="item.id"
              :label="`${item.title}（${EXPERIMENT_TYPE_LABEL[item.experiment_type] ?? item.experiment_type}）`"
              :value="item.id"
            />
          </el-select>
          <el-button
            type="primary"
            size="small"
            :disabled="!pickedExperimentId || savingExperiment"
            :loading="savingExperiment"
            @click="onAddExperiment"
          >
            关联实验
          </el-button>
        </div>
      </div>
      <el-empty
        v-if="!experiments.length"
        description="该知识点还没有关联虚拟实验"
        :image-size="50"
      />
      <div v-else class="experiment-manage-list">
        <div v-for="(row, index) in experiments" :key="row.id" class="experiment-manage-item">
          <div class="experiment-info">
            <span class="order-index">{{ index + 1 }}</span>
            <span class="item-name">{{ row.name }}</span>
            <el-tag size="small" effect="plain">
              {{ EXPERIMENT_TYPE_LABEL[row.experiment_type ?? ''] ?? row.experiment_type }}
            </el-tag>
            <span class="mm-muted">模型：{{ row.asset_name || '—' }}</span>
          </div>
          <div class="item-actions">
            <el-button size="small" :disabled="!canManage || index === 0" @click="moveExperiment(index, -1)">上移</el-button>
            <el-button size="small" :disabled="!canManage || index === experiments.length - 1" @click="moveExperiment(index, 1)">下移</el-button>
            <el-button size="small" type="danger" plain :disabled="!canManage" @click="removeExperiment(row)">移除</el-button>
          </div>
          <div v-if="row.goal || row.description" class="item-note">
            {{ row.goal || row.description }}
          </div>
        </div>
      </div>
    </div>

    <AssetTeachingPicker
      v-model="pickerOpen"
      :excluded-asset-ids="excludedIds"
      @select="onPickAsset"
    />

    <el-dialog
      v-model="configDialog"
      :title="`关联配置 · ${editing?.asset.name ?? ''}`"
      width="680px"
      append-to-body
    >
      <el-form v-if="editing" label-position="top" class="config-form">
        <div class="row2">
          <el-form-item label="资源角色">
            <el-select v-model="form.display_role" style="width: 100%">
              <el-option label="主资源（primary）" value="primary" />
              <el-option label="补充资源（supplementary）" value="supplementary" />
              <el-option label="参考资源（reference）" value="reference" />
            </el-select>
          </el-form-item>
          <el-form-item label="展示顺序（越小越靠前）">
            <el-input-number v-model="form.display_order" :min="0" :max="9999" style="width: 100%" />
          </el-form-item>
        </div>
        <el-form-item label="教学说明">
          <el-input
            v-model="form.learning_note"
            type="textarea"
            :rows="3"
            maxlength="2000"
            show-word-limit
            placeholder="学生打开该模型时看到的一句话/一段教学说明"
          />
        </el-form-item>
        <el-form-item label="重点观察零件（来自模型 Manifest 节点）">
          <FocusNodeSelector
            v-model:focus-nodes="form.focus_nodes"
            v-model:node-notes="form.node_notes"
            :nodes="editingNodes"
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="configDialog = false">取消</el-button>
        <el-button type="primary" :loading="saving" :disabled="!canManage" @click="saveConfig">保存配置</el-button>
      </template>
    </el-dialog>
  </el-dialog>
</template>

<style scoped>
.manager-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 10px;
}

.toolbar-tip {
  font-size: 12px;
  line-height: 1.5;
}

.deny {
  margin-bottom: 10px;
}

.manager-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-height: 60vh;
  overflow-y: auto;
  padding-right: 2px;
}

.manager-item {
  border: 1px solid var(--mm-border);
  border-radius: 8px;
  padding: 9px 11px;
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.item-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}

.item-title-row {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.order-index {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 20px;
  height: 20px;
  border-radius: 50%;
  background: var(--mm-primary-soft);
  color: var(--mm-primary);
  font-size: 12px;
  font-weight: 600;
}

.item-name {
  font-size: 13.5px;
  font-weight: 600;
}

.item-actions {
  display: flex;
  gap: 4px;
  flex-wrap: wrap;
}

.item-meta {
  display: flex;
  gap: 14px;
  flex-wrap: wrap;
  font-size: 12px;
  color: var(--mm-muted, var(--mm-text-muted));
}

.item-note {
  font-size: 12.5px;
  color: var(--mm-text-secondary);
  line-height: 1.55;
  white-space: pre-wrap;
}

.item-warn {
  font-size: 12px;
  color: var(--mm-warning);
}

.experiments-section {
  margin-top: 18px;
  padding-top: 12px;
  border-top: 1px dashed var(--mm-border);
}

.section-title {
  font-size: 14px;
  font-weight: 600;
  display: flex;
  align-items: baseline;
  gap: 6px;
  flex-wrap: wrap;
}

.section-tip {
  font-size: 12px;
  font-weight: 400;
}

.experiment-add-row {
  display: flex;
  align-items: center;
  gap: 6px;
}

.experiment-manage-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.experiment-manage-item {
  border: 1px solid var(--mm-border);
  border-radius: 8px;
  padding: 8px 10px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.experiment-info {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.row2 {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px 14px;
}

.config-form :deep(.el-form-item) {
  margin-bottom: 12px;
}
</style>
