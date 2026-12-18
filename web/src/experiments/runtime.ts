/**
 * 浏览器端虚拟实验运行时（确定性运动学 / 声明式传动）。
 *
 * 职责划分：
 * - 实时运动：按 requestAnimationFrame 的真实 deltaTime 积分驱动角/相位，
 *   再调用 AssemblyViewer 中已有的约束求解器或 motions 驱动节点变换；
 * - 曲线采样：用独立求解器实例完整周期逐点计算，不在动画中重算；失败点不插值；
 * - 参数更新：运动参数实时更新驱动并保持相位连续；几何参数提交后重建
 *   primitive 几何 + 约束图、重新预扫并重算曲线。
 */
import {
  parseManifest,
  type AssemblyManifest,
} from '@/three/assemblyModel'
import type { AssemblyViewer } from '@/three/assemblyViewer'
import {
  fourBarAppliedValues,
  parameterValueMap,
  rebuildGeometryManifest,
} from '@/three/geometryAdapter'
import type {
  ExperimentConfig,
  ExperimentOutputConfig,
  ExperimentParameterConfig,
} from '@/api/experiments'

export interface CurvePoint {
  x: number
  y: number
}

export interface CurveSeries {
  xKey: string
  xLabel: string
  xUnit: string
  yKey: string
  yLabel: string
  yUnit: string
  points: CurvePoint[]
  failed: { index: number; angleDeg: number; message: string } | null
  source: string
  computedAt: number
}

export interface TrajectorySeries {
  key: string
  label: string
  points: Array<{ x: number; y: number }>
}

export interface RuntimeLive {
  angleDeg: number
  inputAngleDeg: number
  simTime: number
  period: number
  inputRpm: number
  outputs: Record<string, number | null>
  outputLabels: Array<{ key: string; label: string; value: number | null; unit: string }>
  phaseTime: number
}

export interface RuntimeState {
  playing: boolean
  playable: boolean
  error: string
  scanError: string
  geometryError: string
  geometryDirty: boolean
  angleDeg: number
  simTime: number
  period: number
  params: Record<string, number>
  appliedGeometry: Record<string, number>
  pendingGeometry: Record<string, number>
  curve: CurveSeries | null
  trajectories: TrajectorySeries[]
  motionSystem: 'kinematics' | 'motions' | 'none'
  configVersion: number
  ratios: Record<string, number>
}

export interface RuntimeCallbacks {
  onLive?: (live: RuntimeLive) => void
  onState?: (state: RuntimeState) => void
}

interface MotionNode {
  node: string
  type: string
  rpm: number
  axis: unknown
}

const WRAP = (deg: number): number => ((deg % 360) + 360) % 360

function round(value: number, digits = 4): number {
  const factor = 10 ** digits
  return Math.round(value * factor) / factor
}

function motionNodesOf(manifest: AssemblyManifest): Record<string, MotionNode> {
  const map: Record<string, MotionNode> = {}
  for (const motion of manifest.motions ?? []) {
    const raw = motion as unknown as { node: string; type: string; rpm?: number; axis?: unknown }
    if (!raw || typeof raw.node !== 'string') continue
    map[raw.node] = {
      node: raw.node,
      type: raw.type,
      rpm: typeof raw.rpm === 'number' && Number.isFinite(raw.rpm) ? raw.rpm : 0,
      axis: raw.axis,
    }
  }
  return map
}

export class ExperimentRuntime {
  private readonly viewer: AssemblyViewer
  private readonly config: ExperimentConfig
  private readonly callbacks: RuntimeCallbacks
  private readonly parameters: ExperimentParameterConfig[]
  private readonly outputs: ExperimentOutputConfig[]
  private readonly paramByKey = new Map<string, ExperimentParameterConfig>()
  private readonly paramByBinding = new Map<string, ExperimentParameterConfig>()
  private readonly motionSystem: 'kinematics' | 'motions' | 'none'

  private manifestRaw: Record<string, unknown>
  private manifest: AssemblyManifest
  private motionNodes: Record<string, MotionNode>

  private params: Record<string, number> = {}
  private appliedGeometry: Record<string, number> = {}
  private pendingGeometry: Record<string, number> = {}
  /** 当前几何适配器（manifest.geometry.adapter，优先） */
  private geometryAdapter: string | null = null

  private playing = false
  private playable = true
  private error = ''
  private scanError = ''
  private geometryError = ''
  private geometryDirty = false

  private angleDeg = 0
  private phaseTime = 0
  private simTime = 0
  private rpm = 60
  private speed = 1
  private direction = 1
  private baseDriverRpm = 60

  private curve: CurveSeries | null = null
  private trajectories: TrajectorySeries[] = []
  private ratios: Record<string, number> = {}

  private rafId = 0
  private lastTs = 0
  private lastLive: RuntimeLive | null = null
  private destroyed = false

  constructor(options: {
    viewer: AssemblyViewer
    manifest: Record<string, unknown>
    config: ExperimentConfig
    callbacks?: RuntimeCallbacks
  }) {
    this.viewer = options.viewer
    this.config = options.config
    this.callbacks = options.callbacks ?? {}
    this.manifestRaw = JSON.parse(JSON.stringify(options.manifest ?? {})) as Record<string, unknown>
    this.manifest = parseManifest(this.manifestRaw)
    this.motionNodes = motionNodesOf(this.manifest)
    this.parameters = (options.config.parameters ?? []).filter(
      (item) => item && typeof item.key === 'string',
    )
    this.outputs = (options.config.outputs ?? []).filter(
      (item) => item && typeof item.key === 'string',
    )
    for (const param of this.parameters) {
      this.paramByKey.set(param.key, param)
      this.paramByBinding.set(param.binding, param)
      this.params[param.key] = Number(param.default)
    }
    this.motionSystem = options.config.model_binding?.motion_system ?? 'none'
    if (this.paramByBinding.has('driver.rpm')) {
      this.rpm = Number(this.paramByBinding.get('driver.rpm')!.default)
    }
    if (this.paramByBinding.has('playback.speed')) {
      this.speed = Number(this.paramByBinding.get('playback.speed')!.default)
    }
    if (this.paramByBinding.has('driver.direction')) {
      this.direction = Number(this.paramByBinding.get('driver.direction')!.default)
    }
    const geometrySpec = this.manifestRaw.geometry as { adapter?: string } | undefined
    this.geometryAdapter =
      options.config.model_binding?.geometry_adapter ?? geometrySpec?.adapter ?? null
    this.appliedGeometry = this.initialGeometryValues()
    this.pendingGeometry = { ...this.appliedGeometry }
    if (this.geometryAdapter) {
      // 默认参数与种子资产一致；primitive 资产按默认几何重建一次，
      // 四杆 GLB 由 viewer 在 load/adoptRoot 时按 manifest.geometry 应用顶点映射。
      const result = rebuildGeometryManifest(this.manifestRaw, this.geometryAdapter, this.params)
      if (result.ok) {
        this.manifestRaw = result.manifest
        this.manifest = parseManifest(result.manifest)
        this.motionNodes = motionNodesOf(this.manifest)
      }
    }
  }

  // ------------------------------------------------------------------
  // 初始化 / 状态
  // ------------------------------------------------------------------

  init(): void {
    if (this.motionSystem === 'kinematics') {
      if (this.geometryAdapter && this.rebuildGeometry) {
        // 按实验配置默认几何重建一次，避免配置默认值与资产默认图元/源杆长不一致
        this.rebuildGeometry(this.manifestRaw)
      }
      const info = this.viewer.experimentKinematicsInfo()
      if (!info.ready) {
        this.playable = false
        this.error = info.error || '机构运动学求解器未就绪'
        this.emitState()
        return
      }
      this.viewer.resetExperimentKinematics()
      this.angleDeg = this.initialAngle()
      if (Math.abs(this.angleDeg) > 1e-9) {
        if (!this.viewer.solveExperimentAngle(this.angleDeg)) {
          this.playable = false
          this.error = this.viewer.experimentKinematicsInfo().error || '初始姿态求解失败'
        }
      }
      this.resampleCurve()
    } else if (this.motionSystem === 'motions') {
      const driver = this.config.model_binding?.driver_node
      if (!driver || !this.motionNodes[driver]) {
        this.playable = false
        this.error = 'motions 资产的驱动节点不存在或未声明运动'
      } else if (!Number.isFinite(this.motionNodes[driver].rpm) || this.motionNodes[driver].rpm === 0) {
        this.playable = false
        this.error = '驱动节点的声明转速无效'
      } else {
        this.baseDriverRpm = Math.abs(this.motionNodes[driver].rpm) || 1
      }
      this.phaseTime = 0
      this.viewer.setExperimentMotionTime(0)
      this.computeRatios()
      this.resampleCurve()
    } else {
      this.playable = false
      this.error = '该实验未启用运动系统'
    }
    this.emitLive()
    this.emitState()
  }

  destroy(): void {
    this.destroyed = true
    this.pause()
  }

  private initialAngle(): number {
    const param = this.paramByBinding.get('driver.angle')
    if (!param) return 0
    return Number(this.params[param.key] ?? param.default) || 0
  }

  private initialGeometryValues(): Record<string, number> {
    const geometrySpec = this.manifestRaw.geometry as
      | { parameters?: Array<{ key: string; default: number }> }
      | undefined
    const out: Record<string, number> = {}
    if (geometrySpec?.parameters?.length) {
      for (const parameter of geometrySpec.parameters) out[parameter.key] = parameter.default
    } else if (this.manifestRaw.geometry && 'links' in (this.manifestRaw.geometry as object)) {
      Object.assign(out, fourBarAppliedValues(this.manifestRaw.geometry as never))
    }
    for (const param of this.parameters) {
      if (param.binding.startsWith('geometry.')) {
        const key = param.binding.slice('geometry.'.length)
        const value = Number(this.params[param.key] ?? param.default)
        if (Number.isFinite(value)) out[key] = value
      }
    }
    return out
  }

  /** 当前面板参数 → 几何适配器的原始键值表（geometry.xxx → xxx）。 */
  private geometryValuesFromParams(source: Record<string, number> = this.params): Record<string, number> {
    const geometrySpec = this.manifestRaw.geometry as
      | { parameters?: Array<{ key: string; default: number }> }
      | undefined
    const specValues = geometrySpec?.parameters?.length
      ? parameterValueMap(geometrySpec as never, source)
      : {}
    const out: Record<string, number> = {}
    for (const parameter of geometrySpec?.parameters ?? []) {
      if (out[parameter.key] === undefined) out[parameter.key] = specValues[parameter.key] ?? parameter.default
    }
    for (const param of this.parameters) {
      if (!param.binding.startsWith('geometry.')) continue
      const key = param.binding.slice('geometry.'.length)
      const value = Number(source[param.key] ?? param.default)
      if (Number.isFinite(value)) out[key] = value
    }
    return out
  }

  getState(): RuntimeState {
    return {
      playing: this.playing,
      playable: this.playable,
      error: this.error,
      scanError: this.scanError,
      geometryError: this.geometryError,
      geometryDirty: this.geometryDirty,
      angleDeg: WRAP(this.angleDeg),
      simTime: round(this.simTime, 3),
      period: this.rpm > 0 ? round(60 / this.rpm, 4) : Infinity,
      params: { ...this.params },
      appliedGeometry: { ...this.appliedGeometry },
      pendingGeometry: { ...this.pendingGeometry },
      curve: this.curve,
      trajectories: this.trajectories,
      motionSystem: this.motionSystem,
      configVersion: Number(this.config.version ?? 1),
      ratios: { ...this.ratios },
    }
  }

  getLive(): RuntimeLive | null {
    return this.lastLive
  }

  getCurve(): CurveSeries | null {
    return this.curve
  }

  private emitState(): void {
    this.callbacks.onState?.(this.getState())
  }

  private emitLive(): void {
    const live = this.computeLive()
    if (!live) return
    this.lastLive = live
    this.callbacks.onLive?.(live)
  }

  // ------------------------------------------------------------------
  // 播放控制
  // ------------------------------------------------------------------

  start(): void {
    if (this.destroyed) return
    if (!this.playable) {
      this.error = this.scanError || this.error || '当前实验不可播放'
      this.emitState()
      return
    }
    if (this.playing) return
    this.playing = true
    this.lastTs = performance.now()
    this.schedule()
    this.emitState()
  }

  pause(): void {
    if (this.rafId) cancelAnimationFrame(this.rafId)
    this.rafId = 0
    if (this.playing) {
      this.playing = false
      this.emitLive()
      this.emitState()
    }
  }

  toggle(): void {
    if (this.playing) this.pause()
    else this.start()
  }

  reset(): void {
    this.pause()
    this.simTime = 0
    if (this.motionSystem === 'kinematics') {
      this.viewer.resetExperimentKinematics()
      this.angleDeg = this.initialAngle()
      if (Math.abs(this.angleDeg) > 1e-9) {
        this.viewer.solveExperimentAngle(this.angleDeg)
      }
      this.error = ''
    } else if (this.motionSystem === 'motions') {
      this.phaseTime = 0
      this.viewer.setExperimentMotionTime(0)
      this.error = ''
    }
    this.emitLive()
    this.emitState()
  }

  private schedule(): void {
    if (this.rafId || this.destroyed) return
    this.rafId = requestAnimationFrame(this.onFrame)
  }

  private readonly onFrame = (now: number): void => {
    this.rafId = 0
    if (!this.playing || this.destroyed) return
    const delta = Math.min(Math.max((now - this.lastTs) / 1000, 0), 0.1)
    this.lastTs = now
    this.advance(delta)
    this.emitLive()
    if (this.playing) this.schedule()
  }

  private advance(delta: number): void {
    if (delta <= 0) return
    this.simTime += delta * this.speed
    if (this.motionSystem === 'kinematics') {
      this.angleDeg += this.rpm * 6 * delta * this.speed * this.direction
      if (!this.viewer.solveExperimentAngle(this.angleDeg)) {
        this.playing = false
        this.error = this.viewer.experimentKinematicsInfo().error || '机构求解失败'
        this.emitState()
        return
      }
    } else if (this.motionSystem === 'motions') {
      this.phaseTime +=
        delta * this.speed * this.direction * (this.rpm / this.baseDriverRpm)
      this.viewer.setExperimentMotionTime(this.phaseTime)
    }
  }

  /** 拖动转角：直接求解该角度对应机构位置（自动暂停播放）。 */
  setAngle(deg: number): void {
    if (!Number.isFinite(deg)) return
    if (this.motionSystem !== 'kinematics') return
    this.pause()
    const target = deg + 360 * Math.round((this.angleDeg - deg) / 360)
    const delta = target - this.angleDeg
    // 约束求解器按当前位姿热启动；拖动转角或点击曲线跨越较大角度时，
    // 分成小步沿连续分支推进，避免一次跳到远离初值的角度而误判无解。
    const steps = Math.max(1, Math.ceil(Math.abs(delta) / 10))
    let reached = this.angleDeg
    for (let index = 1; index <= steps; index += 1) {
      const next = this.angleDeg + (delta * index) / steps
      if (!this.viewer.solveExperimentAngle(next)) {
        this.angleDeg = reached
        this.error = this.viewer.experimentKinematicsInfo().error || '机构求解失败'
        this.emitLive()
        this.emitState()
        return
      }
      reached = next
    }
    this.angleDeg = target
    this.error = ''
    this.emitLive()
    this.emitState()
  }

  step(direction: 1 | -1 = 1, stepDeg = 2): void {
    if (!Number.isFinite(stepDeg) || stepDeg <= 0) stepDeg = 2
    this.setAngle(this.angleDeg + direction * stepDeg)
  }

  // ------------------------------------------------------------------
  // 参数更新
  // ------------------------------------------------------------------

  setParameter(key: string, value: number): void {
    const param = this.paramByKey.get(key)
    if (!param) throw new Error(`未知实验参数：${key}`)
    const number = Number(value)
    if (!Number.isFinite(number)) throw new Error(`${param.label} 必须是数字`)
    if (number < param.min - 1e-9 || number > param.max + 1e-9) {
      throw new Error(`${param.label} 超出允许范围 ${param.min}~${param.max}${param.unit || ''}`)
    }
    if (param.binding === 'driver.direction') {
      if (number !== 1 && number !== -1) throw new Error('播放方向只能为正向(1)或反向(-1)')
    }
    this.params[key] = number
    switch (param.binding) {
      case 'driver.rpm':
        this.rpm = number
        // 保持当前相位/角度连续：不重置 angleDeg / phaseTime
        break
      case 'playback.speed':
        this.speed = number
        break
      case 'driver.direction':
        this.direction = number
        break
      case 'driver.angle':
        this.setAngle(number)
        return
      default:
        if (param.binding.startsWith('geometry.')) {
          this.pendingGeometry = this.geometryValuesFromParams({ ...this.params, [key]: number })
          this.geometryDirty = true
          this.geometryError = ''
        }
    }
    this.emitLive()
    this.emitState()
  }

  /** 提交几何参数：校验 → 重建几何/约束 → 预扫 → 重初始化 → 重算曲线。 */
  commitGeometry(values?: Record<string, number>): boolean {
    const adapter = this.geometryAdapter
    if (!adapter) {
      this.geometryError = '当前资产不支持几何参数化重建'
      this.emitState()
      return false
    }
    if (values) {
      for (const [key, value] of Object.entries(values)) {
        const p = this.paramByKey.get(key)
        if (p) this.params[key] = Number(value)
        // 也接受 geometry 原始 key（crank_length 等），例如重放旧记录时
        else if (key in (this.manifestRaw.geometry as object ?? {})) this.params[key] = Number(value)
      }
    }
    const nextValues = this.geometryValuesFromParams(this.params)
    const previousRaw = this.manifestRaw
    const rebuilt = rebuildGeometryManifest(previousRaw, adapter, nextValues)
    if (!rebuilt.ok) {
      this.geometryError = rebuilt.error
      this.geometryDirty = false
      this.pendingGeometry = { ...this.appliedGeometry }
      // 回滚参数面板显示到上一次有效几何
      for (const p of this.parameters) {
        if (p.binding.startsWith('geometry.')) {
          const key = p.binding.slice('geometry.'.length)
          if (key in this.appliedGeometry) this.params[p.key] = this.appliedGeometry[key]
        }
      }
      this.emitState()
      return false
    }
    const wasPlaying = this.playing
    this.pause()
    if (!this.callbacks || !this.viewer) return false
    // Asset3DViewer wrapper 注入的 rebuildModelManifest（运行时由 workspace 回调）
    if (!this.rebuildGeometry) {
      this.geometryError = '未连接模型重建入口，无法应用几何参数'
      this.emitState()
      return false
    }
    const nextRaw = rebuilt.manifest
    if (!this.rebuildGeometry(nextRaw)) {
      this.manifestRaw = previousRaw
      this.manifest = parseManifest(previousRaw)
      this.pendingGeometry = { ...this.appliedGeometry }
      this.geometryDirty = false
      this.geometryError = '模型几何重建失败'
      this.emitState()
      return false
    }
    this.manifestRaw = nextRaw
    this.manifest = parseManifest(nextRaw)
    this.motionNodes = motionNodesOf(this.manifest)
    this.appliedGeometry = { ...nextValues }
    this.pendingGeometry = { ...nextValues }
    this.geometryDirty = false
    this.geometryError = ''
    // 重新初始化求解器并从当前有效角度验证
    if (this.motionSystem === 'kinematics') {
      const preflight = this.viewer.sampleExperimentKinematics(this.sampleAngles())
      if (!preflight.ok) {
        // 完整周期预扫失败：保留上一个有效模型（回滚 manifest 并重新应用旧几何）
        this.manifestRaw = previousRaw
        this.manifest = parseManifest(previousRaw)
        this.motionNodes = motionNodesOf(this.manifest)
        this.rebuildGeometry(previousRaw)
        this.pendingGeometry = { ...this.appliedGeometry }
        this.geometryDirty = false
        this.geometryError = `几何参数导致机构无法完成整周运动：${preflight.error ?? '求解失败'}`
        // 回滚面板显示到上一个有效几何
        for (const p of this.parameters) {
          if (!p.binding.startsWith('geometry.')) continue
          const key = p.binding.slice('geometry.'.length)
          if (key in this.appliedGeometry) this.params[p.key] = this.appliedGeometry[key]
        }
        this.resampleCurve()
        this.emitState()
        return false
      }
      this.viewer.resetExperimentKinematics()
      this.angleDeg = this.initialAngle()
      const solved =
        Math.abs(this.angleDeg) < 1e-9 || this.viewer.solveExperimentAngle(this.angleDeg)
      if (!solved) {
        this.error = this.viewer.experimentKinematicsInfo().error || '几何重建后初始姿态求解失败'
        this.scanError = this.error
        this.playable = false
        this.emitState()
        return false
      }
    }
    this.error = ''
    this.resampleCurve()
    if (wasPlaying && this.playable) this.start()
    this.emitLive()
    this.emitState()
    return this.playable
  }

  /** 由 workspace 注入：用新 manifest 重建模型（primitive 重建 / GLB 四杆热更新）。 */
  rebuildGeometry: ((manifest: Record<string, unknown>) => boolean) | null = null

  // ------------------------------------------------------------------
  // 采样与输出
  // ------------------------------------------------------------------

  private samplingStep(): number {
    const step = Number(this.config.sampling?.angle_step ?? 2)
    return Number.isFinite(step) && step > 0 ? Math.min(15, Math.max(0.5, step)) : 2
  }

  private sampleAngles(): number[] {
    const step = this.samplingStep()
    const segments = Math.max(12, Math.round(360 / step))
    return Array.from({ length: segments + 1 }, (_, i) => round((360 * i) / segments, 4))
  }

  private outputValue(
    output: ExperimentOutputConfig,
    context: {
      angleDeg: number
      points: Record<string, [number, number, number]>
      rotations: Record<string, number>
    },
  ): number | null {
    if (this.motionSystem === 'kinematics') {
      switch (output.source) {
        case 'driver_angle':
          return round(WRAP(context.angleDeg), 3)
        case 'point_x':
        case 'point_y': {
          const point = context.points[`${output.body}.${output.point}`]
          if (!point) return null
          return round(output.source === 'point_x' ? point[0] : point[1], 4)
        }
        case 'body_rotation': {
          const value = context.rotations[String(output.body)]
          return value === undefined ? null : round(value, 4)
        }
        default:
          return null
      }
    }
    if (this.motionSystem === 'motions') {
      switch (output.source) {
        case 'driver_angle': {
          const driver = this.config.model_binding?.driver_node
          if (!driver || !this.motionNodes[driver]) return null
          return round(WRAP((this.phaseTime * this.motionNodes[driver].rpm * 360) / 60), 3)
        }
        case 'motion_rpm': {
          const node = output.node ? this.motionNodes[output.node] : undefined
          if (!node) return null
          return round((node.rpm * this.rpm * this.direction) / this.baseDriverRpm, 4)
        }
        case 'motion_angle': {
          const node = output.node ? this.motionNodes[output.node] : undefined
          if (!node) return null
          return round(WRAP((this.phaseTime * node.rpm * 360) / 60), 3)
        }
        default:
          return null
      }
    }
    return null
  }

  private computeLive(): RuntimeLive | null {
    const driverParam = this.paramByBinding.get('driver.angle')
    let inputAngleDeg = WRAP(this.angleDeg)
    if (this.motionSystem === 'motions') {
      const driver = this.config.model_binding?.driver_node
      if (driver && this.motionNodes[driver]) {
        inputAngleDeg = WRAP((this.phaseTime * this.motionNodes[driver].rpm * 360) / 60)
      }
    }
    let outputs: Record<string, number | null> = {}
    if (this.motionSystem === 'kinematics') {
      const live = this.viewer.liveExperimentKinematics()
      if (live && !live.ok) {
        this.error = live.error || '机构求解失败'
      }
      const context = {
        angleDeg: this.angleDeg,
        points: live?.points ?? {},
        rotations: live?.rotations ?? {},
      }
      outputs = Object.fromEntries(
        this.outputs.map((output) => [output.key, this.outputValue(output, context)]),
      )
    } else {
      outputs = Object.fromEntries(
        this.outputs.map((output) => [
          output.key,
          this.outputValue(output, { angleDeg: inputAngleDeg, points: {}, rotations: {} }),
        ]),
      )
    }
    const outputLabels = this.outputs.map((output) => ({
      key: output.key,
      label: output.label,
      value: outputs[output.key] ?? null,
      unit: output.unit || '',
    }))
    void driverParam
    return {
      angleDeg: round(inputAngleDeg, 3),
      inputAngleDeg: round(inputAngleDeg, 3),
      simTime: round(this.simTime, 3),
      period: this.rpm > 0 ? round(60 / this.rpm, 4) : Infinity,
      inputRpm: round(this.rpm, 3),
      outputs,
      outputLabels,
      phaseTime: round(this.phaseTime, 4),
    }
  }

  private curveOutput(): ExperimentOutputConfig | null {
    return (
      this.outputs.find((output) => output.source !== 'driver_angle') ??
      this.outputs.find((output) => output.source === 'driver_angle') ??
      null
    )
  }

  private computeRatios(): void {
    this.ratios = {}
    const driver = this.config.model_binding?.driver_node
    if (!driver || !this.motionNodes[driver]) return
    const base = this.motionNodes[driver].rpm || 1
    for (const output of this.outputs) {
      if (output.source === 'motion_rpm' && output.node && this.motionNodes[output.node]) {
        this.ratios[output.key] = this.motionNodes[output.node].rpm / base
      }
    }
  }

  /** 重新采样曲线（仅初始化、几何重建、显式刷新时调用，绝不每帧重算）。 */
  resampleCurve(): void {
    if (this.motionSystem === 'kinematics') this.sampleKinematicsCurve()
    else if (this.motionSystem === 'motions') this.sampleMotionsCurve()
    this.emitState()
  }

  private sampleKinematicsCurve(): void {
    const angles = this.sampleAngles()
    const yOutput = this.curveOutput()
    if (!yOutput) {
      this.curve = null
      this.trajectories = []
      this.scanError = ''
      return
    }
    const result = this.viewer.sampleExperimentKinematics(angles)
    const points: CurvePoint[] = []
    const pointXOutputs = this.outputs.filter((o) => o.source === 'point_x')
    const pointYOutputs = this.outputs.filter((o) => o.source === 'point_y')
    const trajMap = new Map<string, { label: string; xKey: string; yKey: string; pts: Array<{ x: number; y: number }> }>()
    for (const xOut of pointXOutputs) {
      const yOut = pointYOutputs.find(
        (o) => o.body === xOut.body && o.point === xOut.point,
      )
      if (yOut) {
        trajMap.set(`${xOut.body}.${xOut.point}`, {
          label: `${xOut.body} 上 ${xOut.point} 点轨迹`,
          xKey: xOut.key,
          yKey: yOut.key,
          pts: [],
        })
      }
    }
    for (const sample of result.samples) {
      const context = {
        angleDeg: sample.angleDeg,
        points: sample.points,
        rotations: sample.rotations,
      }
      const y = this.outputValue(yOutput, context)
      if (y !== null) points.push({ x: sample.angleDeg, y })
      for (const entry of trajMap.values()) {
        const xOut = this.outputs.find((o) => o.key === entry.xKey)!
        const yOut = this.outputs.find((o) => o.key === entry.yKey)!
        const xv = this.outputValue(xOut, context)
        const yv = this.outputValue(yOut, context)
        if (xv !== null && yv !== null) entry.pts.push({ x: xv, y: yv })
      }
    }
    this.trajectories = [...trajMap.entries()].map(([key, entry]) => ({
      key,
      label: entry.label,
      points: entry.pts,
    }))
    this.curve = {
      xKey: 'driver_angle',
      xLabel: '曲柄转角',
      xUnit: 'deg',
      yKey: yOutput.key,
      yLabel: yOutput.label,
      yUnit: yOutput.unit || '',
      points,
      failed: result.ok
        ? null
        : {
            index: result.failedIndex ?? result.samples.length,
            angleDeg: result.failedAngleDeg ?? NaN,
            message: result.error || '求解失败',
          },
      source: 'kinematics-solver',
      computedAt: Date.now(),
    }
    if (result.ok) {
      this.scanError = ''
      if (this.playable) this.error = ''
    } else {
      this.scanError = `完整周期预扫描在 ${result.failedAngleDeg?.toFixed?.(1) ?? '?'}° 处求解失败：${result.error || '无解'}`
      this.error = this.scanError
      this.playable = false
      this.playing = false
      if (this.rafId) {
        cancelAnimationFrame(this.rafId)
        this.rafId = 0
      }
    }
  }

  private sampleMotionsCurve(): void {
    const angles = this.sampleAngles()
    const yOutput = this.outputs.find((o) => o.source === 'motion_rpm') ??
      this.outputs.find((o) => o.source === 'motion_angle')
    const driver = this.config.model_binding?.driver_node
    const base = driver && this.motionNodes[driver] ? this.motionNodes[driver].rpm || 1 : 1
    if (!yOutput || yOutput.source !== 'motion_rpm' || !yOutput.node || !this.motionNodes[yOutput.node]) {
      this.curve = null
      return
    }
    const node = this.motionNodes[yOutput.node]
    const ratio = node.rpm / base
    const points = angles.map((angle) => ({
      x: round(angle, 3),
      y: round(angle * ratio, 4),
    }))
    this.curve = {
      xKey: 'driver_angle',
      xLabel: '输入构件转角',
      xUnit: 'deg',
      yKey: yOutput.key,
      yLabel: `${yOutput.label.replace(/转速$/, '')}转角`,
      yUnit: 'deg',
      points,
      failed: null,
      source: 'motions-declared-ratio',
      computedAt: Date.now(),
    }
  }

  /** 当前结果快照（用于保存/提交，不包含逐帧画面）。 */
  snapshotForSave(): Record<string, any> {
    const live = this.lastLive ?? this.computeLive()
    const parameterValues = { ...this.params }
    if (this.geometryAdapter) {
      for (const param of this.parameters) {
        if (!param.binding.startsWith('geometry.')) continue
        const key = param.binding.slice('geometry.'.length)
        if (key in this.appliedGeometry) parameterValues[param.key] = this.appliedGeometry[key]
      }
    }
    return {
      parameter_values: parameterValues,
      outputs: live?.outputs ?? {},
      angle: live?.angleDeg ?? 0,
      simTime: live?.simTime ?? 0,
      period: live?.period ?? null,
      inputRpm: live?.inputRpm ?? this.rpm,
      appliedGeometry: { ...this.appliedGeometry },
      ratios: { ...this.ratios },
      curve: this.curve,
      trajectories: this.trajectories,
      source: this.curve?.source ?? 'none',
    }
  }
}
