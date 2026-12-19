/**
 * 装配 manifest 解析（与 Three.js 解耦，便于单测与复用）。
 *
 * 兼容 manifest v1 与本项目为通用查看器新增的可选字段；
 * 所有字段均为可选，缺省时按默认行为解析。
 */

export type Vec3 = [number, number, number]
export type AxisSpec = 'x' | 'y' | 'z' | Vec3

export interface MotionOrbit {
  /** 公转中心（父级局部坐标）；缺省取父节点包围盒中心 */
  center?: Vec3
  /** 公转轴；缺省取父节点旋转轴 */
  axis?: AxisSpec
  /** 公转转速（rpm），与 node 自转叠加 */
  rpm?: number
}

export interface MotionSpec {
  type: 'rotate' | 'translate' | 'path' | 'fixed'
  node: string
  axis?: AxisSpec
  /** 旋转中心（节点本地坐标）；缺省绕节点原点。用于铰点/轴孔不落在原点的 CAD 零件。 */
  origin?: Vec3
  rpm?: number
  /** 公转载体节点名：行星轮随行星架公转 */
  parent?: string
  /** 等价于 parent 的显式写法 */
  orbit?: MotionOrbit & { node?: string }
  /** 转动方向倍数，兼容负 rpm 的旧写法 */
  scale?: number
  /**
   * 平移位移曲线（毫米），等间隔覆盖一个完整周期，首尾相接。
   * `rpm` 表示每分钟走完几个周期；从动件升程直接写实际位移，不做正弦近似。
   */
  profile?: number[]
  /** 平移曲线的相位偏移，单位周期（0–1） */
  phase?: number
  /** 闭环路径动画的路径点（场景单位，首尾自动闭合） */
  path?: Vec3[]
  /** 闭环路径动画的线速度（场景单位/秒） */
  speed?: number
  /** 闭环路径运动方向，1 或 -1 */
  direction?: number
}

export interface ExplodeCustomPart {
  direction: Vec3
  distance?: number
}

export interface ExplodeSpec {
  mode?: 'radial' | 'axis' | 'custom' | 'stack'
  direction?: AxisSpec
  /** 爆炸距离 = 模型长边 × distance（默认 0.55） */
  distance?: number
  /** custom 模式逐零件方向 */
  nodes?: Record<string, ExplodeCustomPart>
  /** stack 模式：从外到内的爆炸顺序；缺省取 assembly_steps 的逆序 */
  order?: string[]
  /** stack 模式：相邻层间隙 = 模型长边 × gap */
  gap?: number
  /** stack 模式：左右错位的 Secondary 方向 */
  stagger?: Vec3
  /** stack 模式：相邻层错位距离 = 模型长边 × staggerStep */
  staggerStep?: number
}

import type { PrimitiveModel } from './primitiveModel'
import type { MechanismSpec } from './kinematics'

export interface GeometryLink {
  id: string
  body: string
  node: string
  point_a: string
  point_b: string
  source_pivot: Vec3
  source_tip: Vec3
  target_pivot: Vec3
  target_tip: Vec3
  source_length: number
  length: number
  parameter?: string
}

export interface GeometryParameter {
  key: string
  label: string
  unit?: string
  default: number
  min: number
  max: number
  step: number
  link?: string
}

export interface GeometrySpec {
  adapter: 'four_bar' | 'crank_slider' | 'parallelogram'
  mode?: 'crank_rocker' | 'double_crank'
  branch?: 1 | -1
  input_angle_deg?: number
  links?: GeometryLink[]
  parameters: GeometryParameter[]
}

export interface ManifestNode {
  label?: string
}

export interface AssemblyManifest {
  dimensions_mm?: Vec3
  scale_to_unit?: number
  nodes: Record<string, ManifestNode>
  /** 零件分组：树里归为一组、爆炸时作为一个整体移动 */
  groups?: Record<string, string[]>
  motions: MotionSpec[]
  explode: ExplodeSpec
  assembly_steps: string[]
  /** 参数化图元模型（有它时不再需要 GLB，几何由前端程序化生成） */
  primitive?: PrimitiveModel
  /** 机构运动学声明（约束图，与 primitive 或 GLB 节点配套） */
  kinematics?: MechanismSpec
  /** 可调几何声明（四杆 GLB 轴向缩放、曲柄滑块/平行四边形 primitive 重建共用） */
  geometry?: GeometrySpec
}

export class ManifestError extends Error {}

const AXES: Record<string, Vec3> = {
  x: [1, 0, 0],
  y: [0, 1, 0],
  z: [0, 0, 1],
}

export function axisVector(axis: AxisSpec | undefined, fallback: Vec3 = [0, 1, 0]): Vec3 {
  if (Array.isArray(axis)) {
    const [x, y, z] = axis
    const length = Math.hypot(x, y, z)
    if (!Number.isFinite(length) || length < 1e-9) return fallback
    return [x / length, y / length, z / length]
  }
  return AXES[axis ?? ''] ?? fallback
}

/// 只允许 `[x, y, z]` 有限数字。
export function isVec3(value: unknown): value is Vec3 {
  return (
    Array.isArray(value) &&
    value.length === 3 &&
    value.every((item) => typeof item === 'number' && Number.isFinite(item))
  )
}

function normalizeNodeEntry(value: unknown): ManifestNode {
  if (!value || typeof value !== 'object') return {}
  const record = value as Record<string, unknown>
  const node: ManifestNode = {}
  if (typeof record.label === 'string') node.label = record.label
  return node
}

function normalizeMotions(value: unknown): MotionSpec[] {
  if (!Array.isArray(value)) return []
  const motions: MotionSpec[] = []
  for (const item of value) {
    if (!item || typeof item !== 'object') continue
    const record = item as Record<string, unknown>
    const node = typeof record.node === 'string' ? record.node : ''
    if (!node) continue
    // 'spin' 是 'rotate' 的历史别名（现役 spur_helical_gears / spur_gear_train 仍写 spin）。
    // 未知 type（transalte/pathh 这类拼写错误）直接跳过，不能静默变成自转。
    const rawType = record.type
    if (
      rawType !== undefined &&
      rawType !== 'rotate' &&
      rawType !== 'spin' &&
      rawType !== 'translate' &&
      rawType !== 'path' &&
      rawType !== 'fixed'
    ) {
      continue
    }
    const type: MotionSpec['type'] =
      rawType === 'fixed'
        ? 'fixed'
        : rawType === 'translate'
          ? 'translate'
          : rawType === 'path'
            ? 'path'
            : 'rotate'
    const motion: MotionSpec = { type, node }
    if (typeof record.axis === 'string' || isVec3(record.axis)) motion.axis = record.axis as AxisSpec
    if (isVec3(record.origin)) motion.origin = record.origin
    if (typeof record.rpm === 'number' && Number.isFinite(record.rpm)) motion.rpm = record.rpm
    if (typeof record.scale === 'number' && Number.isFinite(record.scale)) motion.scale = record.scale
    if (Array.isArray(record.profile)) {
      const profile = record.profile.filter(
        (item): item is number => typeof item === 'number' && Number.isFinite(item),
      )
      if (profile.length >= 2) motion.profile = profile
    }
    if (typeof record.phase === 'number' && Number.isFinite(record.phase)) motion.phase = record.phase
    if (Array.isArray(record.path)) {
      const path = record.path.filter(isVec3)
      if (path.length >= 3) motion.path = path
    }
    if (typeof record.speed === 'number' && Number.isFinite(record.speed)) motion.speed = record.speed
    if (record.direction === 1 || record.direction === -1) motion.direction = record.direction
    if (typeof record.parent === 'string') motion.parent = record.parent
    if (record.orbit && typeof record.orbit === 'object') {
      const orbit = record.orbit as Record<string, unknown>
      const normalizedOrbit: MotionOrbit & { node?: string } = {}
      if (typeof orbit.node === 'string') normalizedOrbit.node = orbit.node
      if (isVec3(orbit.center)) normalizedOrbit.center = orbit.center as Vec3
      if (typeof orbit.axis === 'string' || isVec3(orbit.axis)) {
        normalizedOrbit.axis = orbit.axis as AxisSpec
      }
      if (typeof orbit.rpm === 'number' && Number.isFinite(orbit.rpm)) normalizedOrbit.rpm = orbit.rpm
      motion.orbit = normalizedOrbit
    }
    motions.push(motion)
  }
  return motions
}

function normalizeGroups(value: unknown, nodes: Record<string, ManifestNode>): Record<string, string[]> | undefined {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return undefined
  const out: Record<string, string[]> = {}
  const claimed = new Set<string>()
  for (const [name, list] of Object.entries(value as Record<string, unknown>)) {
    if (!Array.isArray(list)) continue
    const members: string[] = []
    for (const item of list) {
      if (typeof item !== 'string' || !(item in nodes) || claimed.has(item)) continue
      claimed.add(item)
      members.push(item)
    }
    if (!members.length) continue
    out[name] = members
  }
  return Object.keys(out).length ? out : undefined
}

function normalizeExplode(value: unknown): ExplodeSpec {
  if (!value || typeof value !== 'object') return { mode: 'radial', distance: 0.55 }
  const record = value as Record<string, unknown>
  const explode: ExplodeSpec = {}
  if (
    record.mode === 'radial' ||
    record.mode === 'axis' ||
    record.mode === 'custom' ||
    record.mode === 'stack'
  ) {
    explode.mode = record.mode
  }
  if (typeof record.direction === 'string' || isVec3(record.direction)) {
    explode.direction = record.direction as AxisSpec
  }
  if (typeof record.distance === 'number' && Number.isFinite(record.distance) && record.distance >= 0) {
    explode.distance = record.distance
  }
  if (Array.isArray(record.order)) {
    explode.order = record.order.filter((item): item is string => typeof item === 'string')
  }
  if (typeof record.gap === 'number' && Number.isFinite(record.gap) && record.gap >= 0) {
    explode.gap = record.gap
  }
  if (isVec3(record.stagger)) explode.stagger = record.stagger as Vec3
  if (typeof record.staggerStep === 'number' && Number.isFinite(record.staggerStep)) {
    explode.staggerStep = record.staggerStep
  }
  if (record.nodes && typeof record.nodes === 'object') {
    const nodes: Record<string, ExplodeCustomPart> = {}
    for (const [name, part] of Object.entries(record.nodes as Record<string, unknown>)) {
      if (!part || typeof part !== 'object') continue
      const info = part as Record<string, unknown>
      if (!isVec3(info.direction)) continue
      nodes[name] = { direction: info.direction as Vec3 }
      if (typeof info.distance === 'number' && Number.isFinite(info.distance)) {
        nodes[name].distance = info.distance
      }
    }
    explode.nodes = nodes
  }
  if (!explode.mode) explode.mode = explode.direction ? 'axis' : 'radial'
  if (typeof explode.distance !== 'number') explode.distance = 0.55
  return explode
}

/**
 * 解析 manifest。接受对象、JSON 字符串或 null。
 *
 * 解析失败抛 ``ManifestError``（带可读原因）；调用方负责显示错误而不是白屏。
 */
export function parseManifest(raw: unknown): AssemblyManifest {
  if (raw == null || raw === '') {
    return emptyManifest()
  }
  let data: unknown = raw
  if (typeof raw === 'string') {
    try {
      data = JSON.parse(raw)
    } catch (error) {
      throw new ManifestError(`manifest 不是合法 JSON：${(error as Error).message}`)
    }
  }
  if (!data || typeof data !== 'object' || Array.isArray(data)) {
    throw new ManifestError('manifest 必须是 JSON 对象')
  }
  const record = data as Record<string, unknown>
  const nodes: Record<string, ManifestNode> = {}
  if (Array.isArray(record.nodes)) {
    // 兼容历史草稿 ``{"nodes": []}`` 与字符串数组
    for (const item of record.nodes) {
      if (typeof item === 'string') nodes[item] = {}
    }
  } else if (record.nodes && typeof record.nodes === 'object') {
    for (const [name, value] of Object.entries(record.nodes as Record<string, unknown>)) {
      nodes[name] = normalizeNodeEntry(value)
    }
  }

  const assemblySteps = Array.isArray(record.assembly_steps)
    ? record.assembly_steps.filter((item): item is string => typeof item === 'string')
    : []

  // 参数化图元与运动学：只做结构校验，深拷贝避免调用方改动原始 manifest
  const primitive = isPlainObject(record.primitive)
    ? (JSON.parse(JSON.stringify(record.primitive)) as PrimitiveModel)
    : undefined
  const kinematics = isPlainObject(record.kinematics)
    ? (JSON.parse(JSON.stringify(record.kinematics)) as MechanismSpec)
    : undefined
  const geometry = isPlainObject(record.geometry)
    ? (JSON.parse(JSON.stringify(record.geometry)) as GeometrySpec)
    : undefined

  return {
    dimensions_mm: isVec3(record.dimensions_mm) ? (record.dimensions_mm as Vec3) : undefined,
    scale_to_unit:
      typeof record.scale_to_unit === 'number' && record.scale_to_unit > 0
        ? record.scale_to_unit
        : undefined,
    nodes,
    groups: normalizeGroups(record.groups, nodes),
    motions: normalizeMotions(record.motions),
    explode: normalizeExplode(record.explode),
    assembly_steps: assemblySteps,
    primitive,
    kinematics,
    geometry,
  }
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value)
}

export function emptyManifest(): AssemblyManifest {
  return {
    nodes: {},
    motions: [],
    explode: { mode: 'radial', distance: 0.55 },
    assembly_steps: [],
  }
}

/** 节点显示名：manifest label → GLB 节点名。 */
export function nodeLabel(name: string, manifest: AssemblyManifest | null): string {
  const label = manifest?.nodes?.[name]?.label
  return (label && label.trim()) || name
}
