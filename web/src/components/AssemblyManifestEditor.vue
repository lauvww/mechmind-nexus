<script setup lang="ts">
/**
 * manifest 可视化编辑器。
 *
 * 设计目标：让教师不用手写 JSON 就能补零件名、设爆炸方向、配运动与装配顺序；
 * 同时保留「高级用户直接编辑 JSON」入口。
 *
 * 兼容策略：只读写 v1 已知字段 + 本项目查看器新增的可选字段，
 * 其余字段（dimensions_mm 等）原样保留，不丢数据。
 */
import { computed, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { axisVector, type Vec3 } from '@/three/assemblyModel'

interface MotionRow {
  type: 'rotate' | 'fixed'
  node: string
  /** 显示用：x/y/z；原配置是向量轴时为 custom（下拉只读，避免覆盖） */
  axis: string
  rpm: number
  parent: string
  /** 原始 motion 对象：编辑时只覆盖改到的字段，orbit/scale/label 等原样带回 */
  raw: Record<string, unknown>
}

interface ExplodeRow {
  node: string
  direction: Vec3
  distance: number | null
}

const props = defineProps<{
  modelValue: Record<string, unknown>
  /** GLB 里实际存在的节点名（优先用于下拉）；为空时用 manifest.nodes */
  nodeNames?: string[]
}>()

const emit = defineEmits<{ (e: 'update:modelValue', value: Record<string, unknown>): void }>()

const jsonText = ref('')

/** 已知字段之外的内容原样保留 */
const PASSTHROUGH = new Set(['dimensions_mm'])

const draft = ref<Record<string, unknown>>({})
/** 输入框本地草稿：逐字符输入不立刻落库/重算，失焦或回车才提交 */
const localLabels = ref<Record<string, string>>({})

function clone(value: Record<string, unknown>): Record<string, unknown> {
  return JSON.parse(JSON.stringify(value ?? {})) as Record<string, unknown>
}

watch(
  () => props.modelValue,
  (value) => {
    draft.value = clone(value)
    jsonText.value = JSON.stringify(draft.value, null, 2)
    const labels: Record<string, string> = {}
    const nodes = draft.value.nodes
    if (nodes && typeof nodes === 'object' && !Array.isArray(nodes)) {
      for (const [name, entry] of Object.entries(nodes as Record<string, Record<string, unknown>>)) {
        labels[name] = typeof entry?.label === 'string' ? entry.label : ''
      }
    }
    localLabels.value = labels
  },
  { immediate: true, deep: true },
)

const nodeMap = computed<Record<string, Record<string, unknown>>>(() => {
  const value = draft.value.nodes
  if (!value || typeof value !== 'object' || Array.isArray(value)) return {}
  return value as Record<string, Record<string, unknown>>
})

const nodeList = computed<string[]>(() => {
  const fromGlb = props.nodeNames ?? []
  const fromManifest = Object.keys(nodeMap.value)
  return [...new Set([...fromGlb, ...fromManifest])]
})

const motions = computed<MotionRow[]>(() => {
  const value = draft.value.motions
  if (!Array.isArray(value)) return []
  return value.map((item) => {
    const record = (item ?? {}) as Record<string, unknown>
    const axis = record.axis
    const orbit = (record.orbit ?? {}) as Record<string, unknown>
    return {
      type: record.type === 'fixed' ? 'fixed' : 'rotate',
      node: typeof record.node === 'string' ? record.node : '',
      axis: typeof axis === 'string' ? axis : Array.isArray(axis) ? 'custom' : 'z',
      rpm: typeof record.rpm === 'number' ? record.rpm : 0,
      // orbit.node 优先于 parent，编辑器必须显示运行时真正使用的载体
      parent:
        typeof orbit.node === 'string'
          ? orbit.node
          : typeof record.parent === 'string'
            ? record.parent
            : '',
      raw: record,
    }
  })
})

const explodeMode = computed<'radial' | 'axis' | 'custom' | 'stack'>(() => {
  const value = (draft.value.explode ?? {}) as Record<string, unknown>
  if (value.mode === 'axis' || value.mode === 'custom' || value.mode === 'radial' || value.mode === 'stack') {
    return value.mode
  }
  return value.direction ? 'axis' : 'radial'
})

/**
 * explode.direction 允许 ``'x'|'y'|'z'`` 或三元向量。
 * 向量若不是标准轴，下拉显示「自定义向量」且不可改——否则一次误操作就会把 [0,0,1] 覆盖成字符串。
 */
const explodeDirection = computed({
  get: () => {
    const value = (draft.value.explode ?? {}) as Record<string, unknown>
    if (typeof value.direction === 'string') return value.direction
    if (Array.isArray(value.direction)) {
      const [x, y, z] = value.direction.map((item) => Number(item) || 0)
      if (x === 1 && y === 0 && z === 0) return 'x'
      if (x === 0 && y === 1 && z === 0) return 'y'
      if (x === 0 && y === 0 && z === 1) return 'z'
      return 'custom'
    }
    return 'y'
  },
  set: (next: string) => {
    if (next === 'custom') return
    patchExplode({ direction: next })
  },
})

const explodeDistance = computed({
  get: () => {
    const value = (draft.value.explode ?? {}) as Record<string, unknown>
    return typeof value.distance === 'number' ? value.distance : 0.55
  },
  set: (next: number | undefined) => patchExplode({ distance: next ?? 0.55 }),
})

const explodeGap = computed({
  get: () => {
    const value = (draft.value.explode ?? {}) as Record<string, unknown>
    return typeof value.gap === 'number' ? value.gap : 0.08
  },
  set: (next: number | undefined) => patchExplode({ gap: next ?? 0.08 }),
})

const explodeStaggerStep = computed({
  get: () => {
    const value = (draft.value.explode ?? {}) as Record<string, unknown>
    return typeof value.staggerStep === 'number' ? value.staggerStep : 0
  },
  set: (next: number | undefined) => patchExplode({ staggerStep: next ?? 0 }),
})

const groupNames = computed<string[]>(() => {
  const value = draft.value.groups
  if (!value || typeof value !== 'object' || Array.isArray(value)) return []
  return Object.keys(value)
})

const customRows = computed<ExplodeRow[]>(() => {
  const value = (draft.value.explode ?? {}) as Record<string, unknown>
  const nodes = (value.nodes ?? {}) as Record<string, Record<string, unknown>>
  const names = [...new Set([...groupNames.value, ...nodeList.value])]
  return names.map((name) => {
    const entry = nodes[name] ?? {}
    const direction = Array.isArray(entry.direction) ? (entry.direction as Vec3) : ([0, 0, 0] as Vec3)
    return {
      node: name,
      direction,
      distance: typeof entry.distance === 'number' ? entry.distance : null,
    }
  })
})

const steps = computed<string[]>(() => {
  const value = draft.value.assembly_steps
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string') : []
})

function commit(): void {
  jsonText.value = JSON.stringify(draft.value, null, 2)
  emit('update:modelValue', clone(draft.value))
}

function patchExplode(patch: Record<string, unknown>): void {
  const current = (draft.value.explode ?? {}) as Record<string, unknown>
  draft.value.explode = { ...current, ...patch }
  commit()
}

function setMode(mode: 'radial' | 'axis' | 'custom' | 'stack'): void {
  const current = (draft.value.explode ?? {}) as Record<string, unknown>
  const next: Record<string, unknown> = { ...current, mode }
  if (!next.distance) next.distance = 0.55
  if (!next.direction) next.direction = 'y'
  if (mode === 'stack') {
    if (typeof next.gap !== 'number') next.gap = 0.08
    if (typeof next.staggerStep !== 'number') next.staggerStep = 0
  }
  draft.value.explode = next
  commit()
}

function nodeLabelOf(name: string): string {
  const draftLabel = localLabels.value[name]
  if (typeof draftLabel === 'string' && draftLabel.trim()) return draftLabel
  const entry = nodeMap.value[name]
  return entry && typeof entry.label === 'string' && entry.label ? entry.label : ''
}

function setNodeLabel(name: string, label: string): void {
  localLabels.value = { ...localLabels.value, [name]: label }
}

function commitNodeLabel(name: string): void {
  const label = localLabels.value[name] ?? ''
  const nodes = { ...nodeMap.value }
  const entry = { ...(nodes[name] ?? {}) }
  if (label.trim()) entry.label = label.trim()
  else delete entry.label
  nodes[name] = entry
  draft.value.nodes = nodes
  commit()
}

function addNode(): void {
  const names = new Set(Object.keys(nodeMap.value))
  let index = 1
  while (names.has(`part_${index}`)) index += 1
  const name = `part_${index}`
  draft.value.nodes = { ...nodeMap.value, [name]: { label: '' } }
  commit()
}

function removeNode(name: string): void {
  const nodes = { ...nodeMap.value }
  if (!(name in nodes)) return
  delete nodes[name]
  draft.value.nodes = nodes
  // 删除节点时同步清理所有引用，否则保存后 Viewer 会对每个悬空引用报警、装配队列空转。
  if (Array.isArray(draft.value.assembly_steps)) {
    draft.value.assembly_steps = draft.value.assembly_steps.filter((item) => item !== name)
  }
  if (Array.isArray(draft.value.motions)) {
    draft.value.motions = draft.value.motions.filter(
      (motion) => motion.node !== name && motion.parent !== name && motion.orbit?.node !== name,
    )
  }
  const explode = { ...((draft.value.explode ?? {}) as Record<string, unknown>) }
  if (explode.nodes && typeof explode.nodes === 'object' && !Array.isArray(explode.nodes)) {
    const custom = { ...(explode.nodes as Record<string, unknown>) }
    delete custom[name]
    explode.nodes = custom
  }
  if (Array.isArray(explode.order)) {
    explode.order = (explode.order as string[]).filter((item) => item !== name)
  }
  draft.value.explode = explode
  // groups 里也要移除，否则 JSON 会留悬空成员，重新加回同名节点会“自动回组”
  if (draft.value.groups && typeof draft.value.groups === 'object' && !Array.isArray(draft.value.groups)) {
    const groups = { ...(draft.value.groups as Record<string, string[]>) }
    for (const [groupName, members] of Object.entries(groups)) {
      if (!Array.isArray(members)) continue
      const next = members.filter((item) => item !== name)
      if (next.length) groups[groupName] = next
      else delete groups[groupName]
    }
    draft.value.groups = groups
  }
  commit()
}

function clearOrbit(index: number): void {
  const list = Array.isArray(draft.value.motions)
    ? ([...draft.value.motions] as Record<string, unknown>[])
    : []
  const next = list[index]
  if (!next) return
  delete next.orbit
  draft.value.motions = list
  commit()
}

function setMotion(index: number, patch: Partial<Omit<MotionRow, 'raw'>>): void {
  const list = Array.isArray(draft.value.motions)
    ? ([...draft.value.motions] as Record<string, unknown>[])
    : []
  const next: Record<string, unknown> = { ...(list[index] ?? {}) }
  if (patch.type !== undefined) next.type = patch.type
  if (patch.node !== undefined) next.node = patch.node
  // axis === 'custom' 表示原来是向量轴：没有显式选择就不动它
  if (patch.axis !== undefined && patch.axis !== 'custom') next.axis = patch.axis
  if (patch.rpm !== undefined) next.rpm = Number(patch.rpm) || 0
  if (patch.parent !== undefined) {
    const orbit = next.orbit && typeof next.orbit === 'object'
      ? { ...(next.orbit as Record<string, unknown>) }
      : null
    if (patch.parent) {
      // 已有 orbit 时改 orbit.node，否则写 parent；orbit.node 优先于 parent
      if (orbit) next.orbit = { ...orbit, node: patch.parent }
      else next.parent = patch.parent
    } else {
      delete next.parent
      // 只清载体，不删除 orbit 的 center/axis/rpm；避免一次点击丢掉整条公转配置
      if (orbit) {
        delete orbit.node
        next.orbit = orbit
      }
    }
  }
  if (next.type === 'fixed') {
    delete next.axis
    delete next.rpm
  }
  list[index] = next
  draft.value.motions = list
  commit()
}

function addMotion(): void {
  const node = nodeList.value[0] ?? ''
  const list = Array.isArray(draft.value.motions)
    ? ([...draft.value.motions] as Record<string, unknown>[])
    : []
  list.push({ type: 'rotate', node, axis: 'z', rpm: 30 })
  draft.value.motions = list
  commit()
}

function removeMotion(index: number): void {
  const list = Array.isArray(draft.value.motions)
    ? ([...draft.value.motions] as Record<string, unknown>[])
    : []
  list.splice(index, 1)
  draft.value.motions = list
  commit()
}

function addStep(name: string): void {
  if (!name) return
  draft.value.assembly_steps = [...steps.value, name]
  commit()
}

function removeStep(index: number): void {
  draft.value.assembly_steps = steps.value.filter((_, i) => i !== index)
  commit()
}

function moveStep(index: number, delta: number): void {
  const list = [...steps.value]
  const target = index + delta
  if (target < 0 || target >= list.length) return
  ;[list[index], list[target]] = [list[target], list[index]]
  draft.value.assembly_steps = list
  commit()
}

function autoSteps(): void {
  draft.value.assembly_steps = [...nodeList.value]
  commit()
}

function setCustomDirection(node: string, axisIndex: number, value: number): void {
  const explode = { ...((draft.value.explode ?? {}) as Record<string, unknown>) }
  const nodes = { ...((explode.nodes ?? {}) as Record<string, Record<string, unknown>>) }
  const current = Array.isArray(nodes[node]?.direction)
    ? ([...(nodes[node].direction as number[])] as Vec3)
    : ([0, 0, 0] as Vec3)
  current[axisIndex] = Number.isFinite(value) ? value : 0
  nodes[node] = { ...(nodes[node] ?? {}), direction: current }
  explode.mode = explode.mode ?? 'custom'
  explode.nodes = nodes
  draft.value.explode = explode
  commit()
}

function setCustomDistance(node: string, value: number | null): void {
  const explode = { ...((draft.value.explode ?? {}) as Record<string, unknown>) }
  const nodes = { ...((explode.nodes ?? {}) as Record<string, Record<string, unknown>>) }
  const entry: Record<string, unknown> = { ...(nodes[node] ?? {}) }
  if (value == null || !Number.isFinite(value)) {
    delete entry.distance
  } else {
    if (!Array.isArray(entry.direction)) {
      ElMessage.warning('先给这个零件/组设置爆炸方向，再设距离')
      return
    }
    entry.distance = value
  }
  nodes[node] = entry
  explode.nodes = nodes
  draft.value.explode = explode
  commit()
}

/** 把归一化方向填成"从装配中心指向该零件"需要模型数据，这里只提供坐标轴快捷按钮 */
function quickDirection(node: string, axis: 'x' | 'y' | 'z', sign: 1 | -1): void {
  const vector = axisVector(axis, [0, 1, 0])
  const explode = { ...((draft.value.explode ?? {}) as Record<string, unknown>) }
  const nodes = { ...((explode.nodes ?? {}) as Record<string, Record<string, unknown>>) }
  nodes[node] = { ...(nodes[node] ?? {}), direction: vector.map((v) => v * sign) }
  explode.nodes = nodes
  explode.mode = 'custom'
  draft.value.explode = explode
  commit()
}

function applyJson(): void {
  try {
    const parsed = JSON.parse(jsonText.value) as unknown
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      ElMessage.error('manifest 必须是 JSON 对象')
      return
    }
    draft.value = parsed as Record<string, unknown>
    emit('update:modelValue', clone(draft.value))
    ElMessage.success('已应用 JSON')
  } catch (error) {
    ElMessage.error(`JSON 解析失败：${(error as Error).message}`)
  }
}

function formatJson(): void {
  try {
    jsonText.value = JSON.stringify(JSON.parse(jsonText.value), null, 2)
  } catch {
    ElMessage.error('JSON 解析失败，无法格式化')
  }
}

function passthroughSummary(): string {
  return Object.keys(draft.value)
    .filter((key) => PASSTHROUGH.has(key))
    .join('、')
}
</script>

<template>
  <div class="manifest-editor">
    <el-collapse>
      <el-collapse-item title="零件与命名" name="nodes">
        <div class="hint">
          节点名来自 GLB 或 primitive 的零件 id，改名请改源模型；这里补中文 label 与知识点绑定。
          <el-button text size="small" @click="addNode">手动添加节点</el-button>
        </div>
        <el-table :data="nodeList" size="small" max-height="260">
          <el-table-column label="节点名" min-width="150">
            <template #default="{ row: name }">
              <span class="mm-mono">{{ name }}</span>
            </template>
          </el-table-column>
          <el-table-column label="label（显示名）" min-width="180">
            <template #default="{ row: name }">
              <el-input
                :model-value="localLabels[name] ?? ''"
                size="small"
                placeholder="例如：主动齿轮"
                @update:model-value="(value: string) => setNodeLabel(name, value)"
                @blur="commitNodeLabel(name)"
                @keyup.enter="commitNodeLabel(name)"
              />
            </template>
          </el-table-column>
          <el-table-column width="60" align="right">
            <template #default="{ row: name }">
              <el-button text type="danger" size="small" @click="removeNode(name)">移除</el-button>
            </template>
          </el-table-column>
        </el-table>
        <div v-if="!nodeList.length" class="hint">还没有节点：先加载模型或手动添加。</div>
      </el-collapse-item>

      <el-collapse-item title="爆炸视图" name="explode">
        <el-form label-width="96px" size="small">
          <el-form-item label="模式">
            <el-radio-group :model-value="explodeMode" @update:model-value="(v: string | number | boolean | undefined) => setMode(v === 'stack' ? 'stack' : v === 'axis' ? 'axis' : v === 'custom' ? 'custom' : 'radial')">
              <el-radio-button value="radial">径向</el-radio-button>
              <el-radio-button value="axis">轴向</el-radio-button>
              <el-radio-button value="custom">逐零件</el-radio-button>
              <el-radio-button value="stack">分层</el-radio-button>
            </el-radio-group>
          </el-form-item>
          <el-form-item v-if="explodeMode === 'axis' || explodeMode === 'stack'" label="方向轴">
            <el-select
              v-model="explodeDirection"
              style="width: 140px"
              :disabled="explodeDirection === 'custom'"
            >
              <el-option v-if="explodeDirection === 'custom'" label="自定义向量" value="custom" />
              <el-option label="X 轴" value="x" />
              <el-option label="Y 轴" value="y" />
              <el-option label="Z 轴" value="z" />
            </el-select>
          </el-form-item>
          <el-form-item v-if="explodeMode !== 'stack'" label="爆炸距离">
            <el-input-number
              v-model="explodeDistance"
              :min="0"
              :max="5"
              :step="0.05"
              :precision="2"
              size="small"
            />
            <span class="hint inline">模型长边的倍数</span>
          </el-form-item>
          <template v-if="explodeMode === 'stack'">
            <el-form-item label="层间距">
              <el-input-number v-model="explodeGap" :min="0" :max="1" :step="0.01" :precision="2" size="small" />
              <span class="hint inline">模型长边的倍数</span>
            </el-form-item>
            <el-form-item label="左右错位">
              <el-input-number v-model="explodeStaggerStep" :min="0" :max="1" :step="0.01" :precision="2" size="small" />
              <span class="hint inline">相邻层沿 X/Y 平面错开</span>
            </el-form-item>
          </template>
        </el-form>

        <div v-if="explodeMode === 'custom'" class="custom">
          <div class="hint">逐零件指定方向（归一化向量，0 表示该轴不动）：</div>
          <div v-for="row in customRows" :key="row.node" class="custom-row">
            <span class="mm-mono custom-name">{{ row.node }}</span>
            <el-input-number
              v-for="(axis, index) in ['X', 'Y', 'Z']"
              :key="axis"
              :model-value="row.direction[index]"
              :step="0.2"
              :precision="2"
              :controls="false"
              size="small"
              class="axis-input"
              :placeholder="axis"
              @update:model-value="(value: number | undefined) => setCustomDirection(row.node, index, value ?? 0)"
            />
            <el-input-number
              :model-value="row.distance ?? undefined"
              :step="0.1"
              :min="0"
              :precision="2"
              :controls="false"
              size="small"
              class="axis-input"
              placeholder="距离倍数"
              @update:model-value="(value: number | undefined) => setCustomDistance(row.node, value ?? null)"
            />
            <div class="quick">
              <el-button size="small" text @click="quickDirection(row.node, 'z', 1)">+Z</el-button>
              <el-button size="small" text @click="quickDirection(row.node, 'z', -1)">-Z</el-button>
              <el-button size="small" text @click="quickDirection(row.node, 'y', 1)">+Y</el-button>
            </div>
          </div>
        </div>
      </el-collapse-item>

      <el-collapse-item title="运动" name="motions">
        <div class="hint">
          轴 + 转速（rpm）。行星轮这类"自转 + 公转"的零件，在「公转载体」里选行星架节点。
        </div>
        <el-table :data="motions" size="small" max-height="240">
          <el-table-column label="节点" min-width="130">
            <template #default="{ row, $index }">
              <el-select
                :model-value="row.node"
                size="small"
                filterable
                allow-create
                @update:model-value="(value: string) => setMotion($index, { node: value })"
              >
                <el-option v-for="name in nodeList" :key="name" :label="name" :value="name" />
              </el-select>
            </template>
          </el-table-column>
          <el-table-column label="轴" width="80">
            <template #default="{ row, $index }">
              <el-select
                :model-value="row.axis"
                size="small"
                :disabled="row.axis === 'custom'"
                @update:model-value="(value: string) => setMotion($index, { axis: value })"
              >
                <el-option v-if="row.axis === 'custom'" label="自定义向量" value="custom" />
                <el-option label="X" value="x" />
                <el-option label="Y" value="y" />
                <el-option label="Z" value="z" />
              </el-select>
            </template>
          </el-table-column>
          <el-table-column label="rpm" width="110">
            <template #default="{ row, $index }">
              <el-input-number
                :model-value="row.rpm"
                :step="5"
                :precision="1"
                size="small"
                controls-position="right"
                @update:model-value="(value: number | undefined) => setMotion($index, { rpm: value ?? 0 })"
              />
            </template>
          </el-table-column>
          <el-table-column label="公转载体" min-width="120">
            <template #default="{ row, $index }">
              <el-select
                :model-value="row.parent"
                size="small"
                clearable
                filterable
                allow-create
                placeholder="无"
                @update:model-value="(value: string) => setMotion($index, { parent: value ?? '' })"
              >
                <el-option v-for="name in nodeList" :key="name" :label="name" :value="name" />
              </el-select>
            </template>
          </el-table-column>
          <el-table-column width="72" align="right">
            <template #default="{ row, $index }">
              <el-button
                v-if="row.raw.orbit"
                text
                size="small"
                @click="clearOrbit($index)"
              >清公转</el-button>
              <el-button text type="danger" size="small" @click="removeMotion($index)">移除</el-button>
            </template>
          </el-table-column>
        </el-table>
        <el-button size="small" @click="addMotion">添加运动</el-button>
      </el-collapse-item>

      <el-collapse-item title="装配顺序" name="steps">
        <div class="hint">
          按顺序点「下一步」让零件回到原位，用于课堂演示拆装。
        </div>
        <div v-for="(step, index) in steps" :key="`${step}-${index}`" class="step-row">
          <span class="step-index">{{ index + 1 }}</span>
          <span class="mm-mono">{{ step }}</span>
          <span class="muted small">{{ nodeLabelOf(step) }}</span>
          <div class="step-actions">
            <el-button text size="small" @click="moveStep(index, -1)">上移</el-button>
            <el-button text size="small" @click="moveStep(index, 1)">下移</el-button>
            <el-button text type="danger" size="small" @click="removeStep(index)">移除</el-button>
          </div>
        </div>
        <div class="row">
          <el-select
            :model-value="''"
            size="small"
            placeholder="添加步骤"
            style="width: 200px"
            @update:model-value="(value: string) => addStep(value)"
          >
            <el-option v-for="name in nodeList" :key="name" :label="name" :value="name" />
          </el-select>
          <el-button size="small" @click="autoSteps">按节点顺序填充</el-button>
        </div>
      </el-collapse-item>

      <el-collapse-item title="高级：JSON 直接编辑" name="json">
        <div class="hint">
          适用于配置体积/缩放等字段。保留字段：{{ passthroughSummary() || '（无）' }}。
        </div>
        <el-input v-model="jsonText" type="textarea" :rows="8" class="mono-input" />
        <div class="row">
          <el-button size="small" type="primary" @click="applyJson">应用 JSON</el-button>
          <el-button size="small" @click="formatJson">格式化</el-button>
        </div>
      </el-collapse-item>
    </el-collapse>
  </div>
</template>

<style scoped>
.manifest-editor {
  width: 100%;
  min-width: 0;
  border: 1px solid var(--mm-border);
  border-radius: 8px;
  padding: 0 8px 4px;
}

/* 折叠面板压扁：默认高度 48px 在 760px 宽的小弹窗里显得很占地方 */
.manifest-editor :deep(.el-collapse-item__header) {
  height: 34px;
  line-height: 34px;
  font-size: 13px;
}

.manifest-editor :deep(.el-collapse-item__content) {
  padding-bottom: 10px;
}

/* el-form-item 的 content 是 flex，不撑满会被压成一条窄柱 */
.manifest-editor :deep(.el-collapse) {
  width: 100%;
  border: none;
}

.hint {
  font-size: 11.5px;
  line-height: 17px;
  color: var(--mm-muted);
  margin-bottom: 6px;
}

.hint.inline {
  margin: 0 0 0 8px;
}

.custom {
  margin-top: 8px;
}

.custom-row {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-bottom: 6px;
  flex-wrap: wrap;
}

.custom-name {
  width: 170px;
  font-size: 12px;
  overflow: hidden;
  text-overflow: ellipsis;
}

.axis-input {
  width: 86px;
}

.quick {
  display: flex;
  gap: 2px;
}

.step-row {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 4px 0;
  border-bottom: 1px dashed var(--mm-border);
  font-size: 13px;
}

.step-index {
  width: 20px;
  color: var(--mm-muted);
}

.step-actions {
  margin-left: auto;
  display: flex;
}

.row {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 8px;
}

.mono-input :deep(textarea) {
  font-family: 'JetBrains Mono', monospace;
  font-size: 12px;
}

.muted {
  color: var(--mm-muted);
}

.small {
  font-size: 12px;
}
</style>
