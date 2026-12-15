/**
 * 通用平面约束图 + 增量 Newton 求解器。
 *
 * 设计目标：机构不再是「某种类型」，而是
 *   bodies（谁在动） + points（各构件的销孔在装配坐标里在哪） + constraints（谁和谁怎么连） + drivers
 * 一份 JSON 描述一个机构；新增机构只改数据，不改这里的分派逻辑。
 *
 * 为什么用「相对建模位姿的增量」做未知量：
 * - 驱动角为 0 时 q = 0 恰好就是建模位姿，初值天然为零向量，不需要为每种机构
 *   单独构造初值；
 * - 每帧以上一帧的解热启动，Newton 会沿同一条装配分支连续走，天然避开四杆机构
 *   的两个镜像分支（旧的闭式解要靠「离建模位姿最近」选交点，逼近奇异位形时不可靠）。
 *
 * 平面内每个非 ground 构件 3 个未知量 (dx, dy, dθ)：
 *   p(q) = home + (dx, dy) + R(dθ)·(u, v)
 * 其中 (u, v) 是销孔相对构件原点的局部偏移（装配坐标 − home，场景单位）。
 * 构件原点（节点 position）本身没有旋转位移，所以 p 对 (dx, dy) 的偏导是单位阵。
 *
 * 所有内部计算用场景单位（归一化后最大边 = 1）；manifest 里的毫米值乘 scale 进来。
 */
import * as THREE from 'three'
import type { Vec3 } from './assemblyModel'

// ---------------------------------------------------------------------------
// 数据模型（manifest.kinematics 的结构）
// ---------------------------------------------------------------------------

export interface BodySpec {
  /** 构件 id，manifest 内唯一；points / constraints / drivers 都引用它 */
  id: string
  /** 场景节点名（THREE.Object3D.name），位姿写回它 */
  node: string
  /** 机架构件：位姿恒定，不产生未知量 */
  ground?: boolean
}

export interface PrismaticLine {
  /** 导路上的一点（毫米，装配坐标） */
  through: Vec3
  /** 导路方向（毫米坐标下的方向，内部会归一化） */
  axis: Vec3
}

export type ConstraintSpec =
  | { type: 'revolute'; a: string; b: string }
  | {
      type: 'prismatic'
      body: string
      line: PrismaticLine
      /**
       * 可选：被约束到导线上的构件点。
       *
       * 缺省取该构件唯一的点（滑块通常只有一个销孔 C），没有唯一点时取构件原点。
       * 显式写出来可以避免「构件原点与销孔相差几毫米」时静默把导路整体挪偏。
       */
      point?: string
    }
  | { type: 'distance'; a: string; b: string; length?: number }
  | { type: 'gear'; a: string; b: string; teethA: number; teethB: number; internal?: boolean }
  | { type: 'belt'; a: string; b: string; radiusA: number; radiusB: number }
  | { type: 'screw'; body: string; axis: Vec3; lead: number }
  | {
      type: 'cam'
      follower: string
      driver: string
      profile: { theta: number[]; lift: number[] }
    }
  | { type: 'fixed'; body: string }

export type DriverSpec =
  | { type: 'angle'; body: string; rpm: number }
  | { type: 'linear'; body: string; mm_per_s: number; axis: Vec3 }

/** 构件 id → 点名 → 装配坐标（毫米） */
export type PointMap = Record<string, Record<string, Vec3>>

export interface MechanismSpec {
  bodies: BodySpec[]
  points: PointMap
  constraints: ConstraintSpec[]
  drivers: DriverSpec[]
}

/** 求解器需要的外部几何信息。 */
export interface MechanismBuild {
  /** 毫米 → 场景单位 */
  scale: number
  /** 构件 id → 建模位姿下节点原点在根坐标系里的位置（场景单位） */
  home: Map<string, THREE.Vector3>
  /** 构件 id → 建模位姿下的局部四元数（GLB 节点可能带 CAD 旋转） */
  homeQuaternion?: Map<string, THREE.Quaternion>
  /** 构件 id → 建模位姿下的世界矩阵（记录关节局部坐标用） */
  homeWorldMatrix?: Map<string, THREE.Matrix4>
}

export interface KinematicPose {
  /** 构件 id → position（场景单位，根坐标系） */
  position: Map<string, THREE.Vector3>
  /** 构件 id → 绕 Z 的旋转（弧度） */
  rotation: Map<string, number>
}

export interface DofReport {
  /** 构件总数（含 ground） */
  bodies: number
  /** 未知量个数 = 3 × 可动构件数 */
  unknowns: number
  /** 约束方程总数（含驱动） */
  equations: number
  /** unknowns − equations；>0 约束不足，<0 过约束（最小二乘可解） */
  dof: number
}

// ---------------------------------------------------------------------------
// 自由度校核（不需要几何，加载期先抓建模错误）
// ---------------------------------------------------------------------------

/** 每个约束在平面内贡献的方程数。 */
function rowsOf(constraint: ConstraintSpec): number {
  switch (constraint.type) {
    case 'revolute':
      return 2
    case 'prismatic':
      return 2
    case 'distance':
    case 'gear':
    case 'belt':
    case 'screw':
    case 'cam':
      return 1
    case 'fixed':
      return 0
    default: {
      const never: never = constraint
      throw new Error(`未知约束类型：${JSON.stringify(never)}`)
    }
  }
}

/**
 * 自由度报告。
 *
 * 注意这是**静态计数**，不是雅可比秩：把杆长再写成 distance 约束这类
 * 几何冗余会让 dof < 0，最小二乘能解；dof > 0 才是真正的「约束不足、机构会乱飘」。
 * 不要把 dof ≠ 0 当成错误——有些教学模型故意保留冗余约束。
 */
export function mechanismDof(spec: MechanismSpec): DofReport {
  const fixed = new Set<string>()
  for (const c of spec.constraints) if (c.type === 'fixed') fixed.add(c.body)
  const ground = new Set(spec.bodies.filter((b) => b.ground).map((b) => b.id))
  const movable = spec.bodies.filter((b) => !ground.has(b.id) && !fixed.has(b.id))
  const unknowns = movable.length * 3
  const equations =
    spec.constraints.reduce((sum, c) => sum + rowsOf(c), 0) + spec.drivers.length
  return {
    bodies: spec.bodies.length,
    unknowns,
    equations,
    dof: unknowns - equations,
  }
}

// ---------------------------------------------------------------------------
// 编译后的运行时结构
// ---------------------------------------------------------------------------

interface BodyRuntime {
  id: string
  node: string
  ground: boolean
  fixed: boolean
  /** 未知量起始下标；ground / fixed 为 -1 */
  index: number
  home: THREE.Vector3
}

interface PointRuntime {
  body: BodyRuntime
  name: string
  /** 装配坐标（场景单位），用于建模位姿 / ground 常量 */
  x: number
  y: number
  z: number
  /** 相对构件原点的局部偏移（场景单位） */
  u: number
  v: number
}

interface RevoluteRuntime {
  type: 'revolute'
  row: number
  a: PointRuntime
  b: PointRuntime
}
interface PrismaticRuntime {
  type: 'prismatic'
  row: number
  point: PointRuntime
  throughX: number
  throughY: number
  axisX: number
  axisY: number
}
interface DistanceRuntime {
  type: 'distance'
  row: number
  a: PointRuntime
  b: PointRuntime
  lengthSq: number
}
interface GearRuntime {
  type: 'gear'
  row: number
  a: BodyRuntime
  b: BodyRuntime
  teethA: number
  teethB: number
  internal: boolean
}
interface BeltRuntime {
  type: 'belt'
  row: number
  a: BodyRuntime
  b: BodyRuntime
  radiusA: number
  radiusB: number
}
interface ScrewRuntime {
  type: 'screw'
  row: number
  point: PointRuntime
  axisX: number
  axisY: number
  leadScene: number
}
interface CamRuntime {
  type: 'cam'
  row: number
  follower: PointRuntime
  driver: BodyRuntime
  /** 角度（度）升序 */
  theta: number[]
  /** 升程（场景单位） */
  lift: number[]
  /** follower 的升程方向（单位向量） */
  dirX: number
  dirY: number
}
type ConstraintRuntime =
  | RevoluteRuntime
  | PrismaticRuntime
  | DistanceRuntime
  | GearRuntime
  | BeltRuntime
  | ScrewRuntime
  | CamRuntime

interface AngleDriverRuntime {
  type: 'angle'
  body: BodyRuntime
  omega: number
  rpm: number
}
interface LinearDriverRuntime {
  type: 'linear'
  body: BodyRuntime
  point: PointRuntime
  axisX: number
  axisY: number
  /** 场景单位 / 秒 */
  speed: number
}
type DriverRuntime = AngleDriverRuntime | LinearDriverRuntime

const TWO_PI = Math.PI * 2
const SOLVE_TOL = 1e-14
const ACCEPT_TOL = 1e-10
const MAX_ITER = 8
const LAMBDA_MIN = 1e-12
const LAMBDA_MAX = 1e-2
/**
 * 跳变失败时的二分细分深度。6 级 ≈ 全跨度 / 64：40 rpm 下 24° 的跳变细分到
 * 0.4° 一步，与实测「0.5° 步长零失败」的量级一致。
 */
const MARCH_DEPTH = 6

function vec3(value: unknown, where: string): [number, number, number] {
  if (!Array.isArray(value) || value.length < 2 || value.length > 3) {
    throw new Error(`${where} 必须是 [x, y] 或 [x, y, z]，收到 ${JSON.stringify(value)}`)
  }
  const [x, y, z = 0] = value
  if (![x, y, z].every((n) => typeof n === 'number' && Number.isFinite(n))) {
    throw new Error(`${where} 必须是有限数字，收到 ${JSON.stringify(value)}`)
  }
  return [x as number, y as number, z as number]
}

function unit2(x: number, y: number, where: string): { x: number; y: number } {
  const len = Math.hypot(x, y)
  if (len < 1e-12) {
    throw new Error(`${where} 的平面方向退化（x/y 近似为零）：平面求解器不支持沿 Z 的导路或螺旋轴`)
  }
  return { x: x / len, y: y / len }
}

function splitPointRef(ref: string, where: string): [string, string] {
  const dot = ref.indexOf('.')
  if (dot <= 0 || dot === ref.length - 1) {
    throw new Error(`${where} 的点引用「${ref}」格式应为「构件.点」，例如 frame.A`)
  }
  return [ref.slice(0, dot), ref.slice(dot + 1)]
}

function maxAbs(values: ArrayLike<number>): number {
  let max = 0
  for (let i = 0; i < values.length; i += 1) {
    const v = Math.abs(values[i])
    if (v > max) max = v
  }
  return max
}

function costOf(F: Float64Array): number {
  let sum = 0
  for (let i = 0; i < F.length; i += 1) sum += F[i] * F[i]
  return 0.5 * sum
}

const escape = (value: number): string => value.toExponential(2)
const deg = (rad: number): number => (rad * 180) / Math.PI

/**
 * 高斯消元（部分主元）解 A·x = b。
 *
 * 矩阵最大 3N×3N（本项目 4 构件 → 12×12），O(n³) 完全够用；
 * 不引入线性代数依赖，避免为了 12×12 的方程拖一个包进来。
 */
function solveLinear(A: Float64Array[], b: Float64Array): Float64Array | null {
  const n = b.length
  const M = A.map((row) => row.slice())
  const x = b.slice()
  for (let col = 0; col < n; col += 1) {
    let pivot = col
    let best = Math.abs(M[col][col])
    for (let row = col + 1; row < n; row += 1) {
      const v = Math.abs(M[row][col])
      if (v > best) {
        best = v
        pivot = row
      }
    }
    if (best < 1e-30) return null
    if (pivot !== col) {
      const tmp = M[pivot]
      M[pivot] = M[col]
      M[col] = tmp
      const t = x[pivot]
      x[pivot] = x[col]
      x[col] = t
    }
    const diag = M[col][col]
    for (let row = col + 1; row < n; row += 1) {
      const factor = M[row][col] / diag
      if (factor === 0) continue
      for (let k = col; k < n; k += 1) M[row][k] -= factor * M[col][k]
      x[row] -= factor * x[col]
    }
  }
  for (let row = n - 1; row >= 0; row -= 1) {
    let sum = x[row]
    for (let col = row + 1; col < n; col += 1) sum -= M[row][col] * x[col]
    x[row] = sum / M[row][row]
  }
  return x
}

// ---------------------------------------------------------------------------
// 求解器
// ---------------------------------------------------------------------------

export class MechanismSolver {
  readonly spec: MechanismSpec
  readonly build: MechanismBuild
  private readonly bodies: BodyRuntime[] = []
  private readonly bodyById = new Map<string, BodyRuntime>()
  private readonly points = new Map<string, PointRuntime>()
  /** 每个构件自己的点（用于 prismatic / 驱动找代表点） */
  private readonly bodyPoints = new Map<string, PointRuntime[]>()
  private readonly constraints: ConstraintRuntime[] = []
  private readonly drivers: DriverRuntime[] = []
  private angleDriver: AngleDriverRuntime | null = null
  private readonly unknownCount: number
  private readonly equationCount: number
  readonly dofReport: DofReport

  /** 上一帧的解；热启动的核心状态 */
  private q: Float64Array
  /** 前两帧的解与驱动参数：过奇异位形时用外推选分支 */
  private prevQ: Float64Array | null = null
  private prevPrevQ: Float64Array | null = null
  private prevPrevPrevQ: Float64Array | null = null
  private lastS: number | null = null
  /** 与 lastS 配套的时间（角度驱动时 lastS 存的是角度，时间为 angle/ω） */
  private lastTime: number | null = null
  private prevS: number | null = null
  private prevPrevS: number | null = null
  private prevPrevPrevS: number | null = null
  private pose: KinematicPose | null = null

  constructor(spec: MechanismSpec, build: MechanismBuild) {
    this.spec = spec
    this.build = build
    this.validateBasics(spec, build)

    const fixed = new Set<string>()
    for (const c of spec.constraints) if (c.type === 'fixed') fixed.add(c.body)

    for (const body of spec.bodies) {
      if (this.bodyById.has(body.id)) {
        throw new Error(`kinematics.bodies 的 id「${body.id}」重复`)
      }
      const home = build.home.get(body.id)
      if (!home) {
        throw new Error(`运动学构件「${body.id}」缺少建模位姿：场景里找不到节点「${body.node}」`)
      }
      const rt: BodyRuntime = {
        id: body.id,
        node: body.node,
        ground: Boolean(body.ground),
        fixed: fixed.has(body.id) && !body.ground,
        index: -1,
        home: home.clone(),
      }
      this.bodies.push(rt)
      this.bodyById.set(body.id, rt)
    }

    let index = 0
    for (const body of this.bodies) {
      if (body.ground || body.fixed) continue
      body.index = index
      index += 3
    }
    this.unknownCount = index

    this.compilePoints(spec)
    this.compileConstraints(spec)
    this.compileDrivers(spec)

    this.equationCount =
      this.constraints.reduce((sum, c) => sum + rowsOfRuntime(c), 0) + this.drivers.length
    if (this.equationCount !== mechanismDof(spec).equations) {
      throw new Error('内部错误：约束方程计数与自由度报告不一致')
    }
    this.dofReport = mechanismDof(spec)
    this.q = new Float64Array(this.unknownCount)
    this.pose = this.poseFromQ(this.q)
  }

  get hasAngleDriver(): boolean {
    return this.angleDriver !== null
  }

  /** 角度 = 角速度 × 时间（弧度，不取模；长时间播放也能保持热启动连续） */
  angleAt(timeSeconds: number): number | null {
    return this.angleDriver ? this.angleDriver.omega * timeSeconds : null
  }

  /** 当前解的自由度报告。 */
  dof(): DofReport {
    return { ...this.dofReport }
  }

  /** 复位到建模位姿（q = 0）。加载 / 重置播放时调用。 */
  reset(): void {
    this.q.fill(0)
    this.prevQ = null
    this.prevPrevQ = null
    this.prevPrevPrevQ = null
    this.lastS = null
    this.lastTime = null
    this.prevS = null
    this.prevPrevS = null
    this.prevPrevPrevS = null
    this.currentAngle = 0
    this.currentTime = 0
    this.pose = this.poseFromQ(this.q)
  }

  /**
   * 建模位姿（驱动角 0）——**不调用 Newton**。
   *
   * 数据一致时 q = 0 的残差严格为零；直接返回它既快，也避免把「加载时的装配姿态」
   * 交给迭代器去猜（一旦点表有微小不一致，Newton 会把机构挪到最近的自洽位形，
   * 看上去就像加载即错位）。
   */
  restPose(): KinematicPose {
    this.reset()
    return this.pose as KinematicPose
  }

  /**
   * 按驱动角求解（弧度）。
   *
   * 只适用于带 angle 驱动的机构；linear 驱动请用 solveTime。
   * 角度不取模：播放一整圈后 dθ 会继续累加，热启动跨越 360° 时不会突跳。
   */
  solveAt(driverAngleRad: number): KinematicPose {
    if (!this.angleDriver) {
      throw new Error('该机构没有角度驱动（angle driver），无法按驱动角求解；请改用 solveTime')
    }
    if (!Number.isFinite(driverAngleRad)) throw new Error('驱动角必须是有限数字')
    const omega = this.angleDriver.omega
    return this.solveWithMarching(
      driverAngleRad,
      omega !== 0 ? driverAngleRad / omega : 0,
    )
  }

  /**
   * 先直接解；失败则沿「上一帧角度 → 目标角度」二分逼近。
   *
   * 为什么需要：机构在分支交点（两构件共线、雅可比降秩）附近，残差会卡在
   * 1e-10 量级，收敛判定对初值极敏感。实测对平行四边形直接跳 45° → 300°
   * 时 7 次跳变有 2 次抛「未收敛」，而**连续小步长前进 18,001 个点零失败**。
   * 也就是说失败来自"初值离目标太远"，不是方程本身无解。
   *
   * 而真实播放不会总是小步长：切走标签页再回来，主循环把 delta 钳在 0.1 s，
   * 40 rpm 下就是 24° 的跳变。若正好落在 120°/300° 附近，用户看到的是
   * 「机构突然不动了」。
   *
   * 所以失败时按连续路径细分逼近——沿路径走保证不会跳到镜像分支，这与
   * 「用上一帧热启动」的分支连续性约定一致。细分深度上限 6（约 0.4° 一步）。
   */
  private solveWithMarching(angle: number, time: number): KinematicPose {
    try {
      return this.solveInternal(angle, time)
    } catch (firstError) {
      const from = this.lastS
      const fromTime = this.lastTime
      // 没有上一帧（首次求解）或没有位移，细分无从下手，直接抛原始错误
      if (from === null || fromTime === null) throw firstError
      const span = angle - from
      if (!Number.isFinite(span) || Math.abs(span) < 1e-9) throw firstError
      try {
        this.marchTo(from, fromTime, angle, time, 1, MARCH_DEPTH)
      } catch {
        throw firstError
      }
      return this.pose as KinematicPose
    }
  }

  /** 递归二分：先解中点，再解目标；每级步长减半。 */
  private marchTo(
    fromAngle: number,
    fromTime: number,
    toAngle: number,
    toTime: number,
    depth: number,
    maxDepth: number,
  ): void {
    const midAngle = (fromAngle + toAngle) / 2
    const midTime = (fromTime + toTime) / 2
    // 先试中点；中点也失败就继续细分（直到 maxDepth 用尽）
    try {
      this.solveInternal(midAngle, midTime)
    } catch (error) {
      if (depth >= maxDepth) throw error
      this.marchTo(fromAngle, fromTime, midAngle, midTime, depth + 1, maxDepth)
      this.marchTo(midAngle, midTime, toAngle, toTime, depth + 1, maxDepth)
      return
    }
    try {
      this.solveInternal(toAngle, toTime)
    } catch (error) {
      if (depth >= maxDepth) throw error
      this.marchTo(midAngle, midTime, toAngle, toTime, depth + 1, maxDepth)
    }
  }

  /** 按时间求解（秒）：角度驱动用 ωt，线性驱动用 v·t。 */
  solveTime(timeSeconds: number): KinematicPose {
    if (!Number.isFinite(timeSeconds)) throw new Error('时间必须是有限数字')
    const angle = this.angleDriver ? this.angleDriver.omega * timeSeconds : null
    return this.solveInternal(angle, timeSeconds)
  }

  /**
   * 加载期 360° 预扫：0..359°，每 1° 解一次，第一个失败的角度返回给调用方。
   *
   * 用 solveAt 逐点推进（内部热启动），不要每次从 q=0 重新解：那会退化成
   * 「离建模位姿最近的解」，在双曲柄这类有两个装配分支的机构上可能选中镜像分支。
   * 预扫成本实测 3–5 ms；把「播放几帧后突然不动」变成加载期可读错误。
   */
  scan(): { index: number; angleDeg: number; message: string } | null {
    if (!this.angleDriver) return null
    this.reset()
    for (let i = 0; i < 360; i += 1) {
      try {
        this.solveAt((i * Math.PI) / 180)
      } catch (error) {
        const message = (error as Error).message
        this.reset()
        return { index: i + 1, angleDeg: i, message }
      }
    }
    return null
  }

  /** 当前解的最大残差（场景单位）。 */
  residualInfNorm(): number {
    return maxAbs(this.evalResidual(this.q))
  }

  /** 驱动构件的 dθ 换算成度并归一化到 0..360；没有 angle 驱动返回 null。 */
  driverAngleDeg(): number | null {
    if (!this.angleDriver || !this.pose) return null
    const raw = deg(this.pose.rotation.get(this.angleDriver.body.id) ?? 0)
    const wrapped = ((raw % 360) + 360) % 360
    // 二进制浮点在整圈处会给出 359.99999999999994，显示成 360.0°；落到 0 更直观
    return wrapped >= 360 - 1e-9 ? 0 : wrapped
  }

  /** 构件相对建模位姿的转角（度）；ground/fixed 为 0，未知构件返回 null。 */
  bodyRotationDeg(bodyId: string): number | null {
    const body = this.bodyById.get(bodyId)
    if (!body) return null
    if (body.index < 0 || !this.pose) return 0
    return (deg(this.pose.rotation.get(bodyId) ?? 0))
  }

  /** 构件的点在世界里的当前位置（场景单位，根坐标系）。 */
  pointWorld(bodyId: string, pointName: string): THREE.Vector3 {
    const ref = this.points.get(`${bodyId}.${pointName}`)
    if (!ref) throw new Error(`运动学没有点「${bodyId}.${pointName}」`)
    const body = ref.body
    let x = ref.x
    let y = ref.y
    if (body.index >= 0) {
      const th = this.q[body.index + 2]
      const c = Math.cos(th)
      const s = Math.sin(th)
      x = body.home.x + this.q[body.index] + c * ref.u - s * ref.v
      y = body.home.y + this.q[body.index + 1] + s * ref.u + c * ref.v
    }
    return new THREE.Vector3(x, y, ref.z)
  }

  /** 代表点（prismatic / 线性驱动 / 螺旋 / 凸轮从动件用）。 */
  private representativePoint(body: BodyRuntime): PointRuntime {
    const list = this.bodyPoints.get(body.id) ?? []
    if (list.length === 1) return list[0]
    // 没有点、或点不唯一：退回构件原点。此时「点位置」就是 home + 平移。
    return {
      body,
      name: '',
      x: body.home.x,
      y: body.home.y,
      z: body.home.z,
      u: 0,
      v: 0,
    }
  }

  private validateBasics(spec: MechanismSpec, build: MechanismBuild): void {
    if (!build || !Number.isFinite(build.scale) || build.scale <= 0) {
      throw new Error(`运动学 scale 必须是正数，收到 ${JSON.stringify(build?.scale)}`)
    }
    if (!Array.isArray(spec.bodies) || !spec.bodies.length) {
      throw new Error('kinematics.bodies 不能为空')
    }
    if (!Array.isArray(spec.constraints)) throw new Error('kinematics.constraints 必须是数组')
    if (!Array.isArray(spec.drivers)) throw new Error('kinematics.drivers 必须是数组')
    if (!spec.points || typeof spec.points !== 'object') {
      throw new Error('kinematics.points 必须是「构件 → 点 → 坐标」对象')
    }
    const ids = new Set<string>()
    for (const body of spec.bodies) {
      if (typeof body.id !== 'string' || !body.id) throw new Error('kinematics.bodies[].id 必须是非空字符串')
      if (typeof body.node !== 'string' || !body.node) {
        throw new Error(`构件「${body.id}」的 node 必须是非空字符串`)
      }
      if (ids.has(body.id)) throw new Error(`kinematics.bodies 的 id「${body.id}」重复`)
      ids.add(body.id)
    }
    const driverBodies = new Set<string>()
    for (const driver of spec.drivers) {
      if (!ids.has(driver.body)) throw new Error(`驱动引用了不存在的构件「${driver.body}」`)
      if (driverBodies.has(driver.body)) throw new Error(`构件「${driver.body}」配置了多个驱动`)
      driverBodies.add(driver.body)
      if (spec.drivers.length > 1) {
        throw new Error('多驱动 / 差动机构暂不支持：kinematics.drivers 目前只能有一个')
      }
      if (driver.type === 'angle') {
        if (!Number.isFinite(driver.rpm) || driver.rpm <= 0) {
          throw new Error(`角度驱动「${driver.body}」的 rpm 必须是正数`)
        }
      } else if (driver.type === 'linear') {
        if (!Number.isFinite(driver.mm_per_s) || driver.mm_per_s === 0) {
          throw new Error(`线性驱动「${driver.body}」的 mm_per_s 必须是非零有限数`)
        }
      } else {
        throw new Error(`未知驱动类型：${JSON.stringify(driver)}`)
      }
    }
  }

  private compilePoints(spec: MechanismSpec): void {
    for (const [bodyId, rawPoints] of Object.entries(spec.points)) {
      if (!rawPoints || typeof rawPoints !== 'object') {
        throw new Error(`kinematics.points.${bodyId} 必须是「点 → 坐标」对象`)
      }
      const body = this.bodyById.get(bodyId)
      if (!body) throw new Error(`kinematics.points 引用了不存在的构件「${bodyId}」`)
      for (const [name, raw] of Object.entries(rawPoints)) {
        const [mx, my, mz] = vec3(raw, `kinematics.points.${bodyId}.${name}`)
        const x = mx * this.build.scale
        const y = my * this.build.scale
        const z = mz * this.build.scale
        const point: PointRuntime = {
          body,
          name,
          x,
          y,
          z,
          u: body.ground || body.fixed ? 0 : x - body.home.x,
          v: body.ground || body.fixed ? 0 : y - body.home.y,
        }
        const key = `${bodyId}.${name}`
        if (this.points.has(key)) throw new Error(`运动学点「${key}」重复`)
        this.points.set(key, point)
        const list = this.bodyPoints.get(bodyId) ?? []
        list.push(point)
        this.bodyPoints.set(bodyId, list)
      }
    }
  }

  private pointRef(ref: string, where: string): PointRuntime {
    // splitPointRef 同时校验「某个点引用」的格式（必须有 body.point 两段），
    // 拆出的 point 名不在此处使用——点对象本身就带着它。
    const [bodyId] = splitPointRef(ref, where)
    if (!this.bodyById.has(bodyId)) throw new Error(`${where} 引用了不存在的构件「${bodyId}」`)
    const point = this.points.get(ref)
    if (!point) throw new Error(`${where} 引用了不存在的点「${ref}」`)
    return point
  }

  private bodyRef(id: string, where: string): BodyRuntime {
    const body = this.bodyById.get(id)
    if (!body) throw new Error(`${where} 引用了不存在的构件「${id}」`)
    return body
  }

  private compileConstraints(spec: MechanismSpec): void {
    let row = 0
    for (const c of spec.constraints) {
      switch (c.type) {
        case 'revolute': {
          const a = this.pointRef(c.a, 'revolute.a')
          const b = this.pointRef(c.b, 'revolute.b')
          if (a.body === b.body && a.name === b.name) {
            throw new Error(`revolute 的两个端点相同（${c.a}），这不是有效约束`)
          }
          this.constraints.push({ type: 'revolute', row, a, b })
          row += 2
          break
        }
        case 'prismatic': {
          const body = this.bodyRef(c.body, 'prismatic.body')
          if (body.ground || body.fixed) throw new Error(`prismatic 的构件「${c.body}」不能是 ground / fixed`)
          const point = c.point
            ? this.pointRef(`${c.body}.${c.point}`, 'prismatic.point')
            : this.representativePoint(body)
          const [tx, ty] = vec3(c.line.through, `kinematics.prismatic(${c.body}).line.through`)
          const [ax, ay] = vec3(c.line.axis, `kinematics.prismatic(${c.body}).line.axis`)
          const d = unit2(ax, ay, `kinematics.prismatic(${c.body}).line.axis`)
          this.constraints.push({
            type: 'prismatic',
            row,
            point,
            throughX: tx * this.build.scale,
            throughY: ty * this.build.scale,
            axisX: d.x,
            axisY: d.y,
          })
          row += 2
          break
        }
        case 'distance': {
          const a = this.pointRef(c.a, 'distance.a')
          const b = this.pointRef(c.b, 'distance.b')
          let length = c.length
          if (length === undefined) {
            length = Math.hypot(a.x - b.x, a.y - b.y) / this.build.scale
          }
          if (!Number.isFinite(length) || length <= 0) {
            throw new Error(`distance 的长度必须是正数，收到 ${JSON.stringify(c.length)}`)
          }
          const lengthScene = length * this.build.scale
          this.constraints.push({ type: 'distance', row, a, b, lengthSq: lengthScene * lengthScene })
          row += 1
          break
        }
        case 'gear': {
          const a = this.bodyRef(c.a, 'gear.a')
          const b = this.bodyRef(c.b, 'gear.b')
          if (a === b) throw new Error('gear 的两个构件不能相同')
          if (!Number.isFinite(c.teethA) || c.teethA <= 0 || !Number.isFinite(c.teethB) || c.teethB <= 0) {
            throw new Error('gear.teethA / teethB 必须是正数')
          }
          this.constraints.push({
            type: 'gear',
            row,
            a,
            b,
            teethA: c.teethA,
            teethB: c.teethB,
            internal: Boolean(c.internal),
          })
          row += 1
          break
        }
        case 'belt': {
          const a = this.bodyRef(c.a, 'belt.a')
          const b = this.bodyRef(c.b, 'belt.b')
          if (a === b) throw new Error('belt 的两个构件不能相同')
          if (!Number.isFinite(c.radiusA) || c.radiusA <= 0 || !Number.isFinite(c.radiusB) || c.radiusB <= 0) {
            throw new Error('belt.radiusA / radiusB 必须是正数')
          }
          this.constraints.push({
            type: 'belt',
            row,
            a,
            b,
            radiusA: c.radiusA,
            radiusB: c.radiusB,
          })
          row += 1
          break
        }
        case 'screw': {
          const body = this.bodyRef(c.body, 'screw.body')
          if (body.ground || body.fixed) throw new Error(`screw 的构件「${c.body}」不能是 ground / fixed`)
          if (!Number.isFinite(c.lead) || c.lead === 0) {
            throw new Error(`screw.lead 必须是非零有限数（mm/转）`)
          }
          const [ax, ay] = vec3(c.axis, `kinematics.screw(${c.body}).axis`)
          const d = unit2(ax, ay, `kinematics.screw(${c.body}).axis`)
          this.constraints.push({
            type: 'screw',
            row,
            point: this.representativePoint(body),
            axisX: d.x,
            axisY: d.y,
            leadScene: c.lead * this.build.scale,
          })
          row += 1
          break
        }
        case 'cam': {
          const driver = this.bodyRef(c.driver, 'cam.driver')
          const follower = this.bodyRef(c.follower, 'cam.follower')
          if (driver === follower) throw new Error('cam 的 driver 与 follower 不能是同一构件')
          if (driver.ground || driver.fixed) throw new Error(`cam.driver「${c.driver}」不能是 ground / fixed`)
          if (follower.ground || follower.fixed) {
            throw new Error(`cam.follower「${c.follower}」不能是 ground / fixed`)
          }
          const theta = c.profile?.theta
          const lift = c.profile?.lift
          if (!Array.isArray(theta) || !Array.isArray(lift) || theta.length !== lift.length || theta.length < 2) {
            throw new Error('cam.profile.theta / lift 必须是等长数组且至少 2 项')
          }
          for (let i = 0; i < theta.length; i += 1) {
            if (!Number.isFinite(theta[i]) || !Number.isFinite(lift[i])) {
              throw new Error(`cam.profile 第 ${i} 项不是有限数字`)
            }
            if (i > 0 && theta[i] <= theta[i - 1]) {
              throw new Error('cam.profile.theta 必须严格递增（单位：度）')
            }
          }
          // 从动件的升程方向：优先用它自己的 prismatic 导路；没有就默认 +Y。
          const prism = spec.constraints.find(
            (item): item is Extract<ConstraintSpec, { type: 'prismatic' }> =>
              item.type === 'prismatic' && item.body === c.follower,
          )
          let dirX = 0
          let dirY = 1
          if (prism) {
            const [ax, ay] = vec3(prism.line.axis, `kinematics.cam(${c.follower}).prismatic.axis`)
            const d = unit2(ax, ay, `kinematics.cam(${c.follower}).prismatic.axis`)
            dirX = d.x
            dirY = d.y
          }
          this.constraints.push({
            type: 'cam',
            row,
            follower: this.representativePoint(follower),
            driver,
            theta: theta.slice(),
            lift: lift.map((value) => value * this.build.scale),
            dirX,
            dirY,
          })
          row += 1
          break
        }
        case 'fixed':
          this.bodyRef(c.body, 'fixed.body')
          break
        default: {
          const never: never = c
          throw new Error(`未知约束类型：${JSON.stringify(never)}`)
        }
      }
    }
  }

  private compileDrivers(spec: MechanismSpec): void {
    for (const driver of spec.drivers) {
      const body = this.bodyRef(driver.body, 'drivers.body')
      if (body.ground || body.fixed) throw new Error(`驱动构件「${driver.body}」不能是 ground / fixed`)
      if (driver.type === 'angle') {
        const rt: AngleDriverRuntime = {
          type: 'angle',
          body,
          omega: (driver.rpm / 60) * TWO_PI,
          rpm: driver.rpm,
        }
        this.drivers.push(rt)
        if (this.drivers.length > 1) throw new Error('一个机构只支持一个驱动（多驱动/差动机构暂不支持）')
        if (this.angleDriver) throw new Error('多个角度驱动暂不支持')
        this.angleDriver = rt
      } else {
        const [ax, ay] = vec3(driver.axis, `drivers(${driver.body}).axis`)
        const d = unit2(ax, ay, `drivers(${driver.body}).axis`)
        this.drivers.push({
          type: 'linear',
          body,
          point: this.representativePoint(body),
          axisX: d.x,
          axisY: d.y,
          speed: driver.mm_per_s * this.build.scale,
        })
        if (this.drivers.length > 1) throw new Error('一个机构只支持一个驱动（多驱动/差动机构暂不支持）')
      }
    }
  }

  // -------------------------------------------------------------------------
  // 残差 / 雅可比
  // -------------------------------------------------------------------------

  private evalResidual(q: Float64Array): Float64Array {
    const F = new Float64Array(this.equationCount)
    this.evaluate(q, F, null)
    return F
  }

  /**
   * 一次遍历同时算残差与（可选）雅可比。
   *
   * J 行主序 m×n；每行只有 1–6 个非零元，但矩阵很小，直接写满即可。
   * 解析雅可比是必须的：数值差分在 1e-12 残差量级会被截断误差淹没，
   * 自适应阻尼会误判「下降失败」。
   */
  private evaluate(q: Float64Array, F: Float64Array, J: Float64Array | null): void {
    const n = this.unknownCount
    const bodyCount = this.bodies.length
    const cosT = new Float64Array(bodyCount)
    const sinT = new Float64Array(bodyCount)
    for (const body of this.bodies) {
      if (body.index < 0) continue
      const th = q[body.index + 2]
      cosT[body.index / 3] = Math.cos(th)
      sinT[body.index / 3] = Math.sin(th)
    }

    const pointAt = (pt: PointRuntime): [number, number] => {
      if (pt.body.index < 0) return [pt.x, pt.y]
      const i = pt.body.index
      const slot = i / 3
      const c = cosT[slot]
      const s = sinT[slot]
      return [
        pt.body.home.x + q[i] + c * pt.u - s * pt.v,
        pt.body.home.y + q[i + 1] + s * pt.u + c * pt.v,
      ]
    }

    /** 权重 (sx, sy) 加到某点对某行的三个偏导上。 */
    const addPoint = (row: number, pt: PointRuntime, sx: number, sy: number): void => {
      if (!J || pt.body.index < 0) return
      const i = pt.body.index
      const slot = i / 3
      const c = cosT[slot]
      const s = sinT[slot]
      const base = row * n + i
      J[base] += sx
      J[base + 1] += sy
      J[base + 2] += sx * (-s * pt.u - c * pt.v) + sy * (c * pt.u - s * pt.v)
    }

    const setThetaDeriv = (row: number, body: BodyRuntime, value: number): void => {
      if (!J || body.index < 0) return
      J[row * n + body.index + 2] += value
    }

    const bodyTheta = (body: BodyRuntime): number => {
      return body.index < 0 ? 0 : q[body.index + 2]
    }

    for (const c of this.constraints) {
      switch (c.type) {
        case 'revolute': {
          const [ax, ay] = pointAt(c.a)
          const [bx, by] = pointAt(c.b)
          F[c.row] = ax - bx
          addPoint(c.row, c.a, 1, 0)
          addPoint(c.row, c.b, -1, 0)
          F[c.row + 1] = ay - by
          addPoint(c.row + 1, c.a, 0, 1)
          addPoint(c.row + 1, c.b, 0, -1)
          break
        }
        case 'prismatic': {
          const [px, py] = pointAt(c.point)
          const dx = px - c.throughX
          const dy = py - c.throughY
          F[c.row] = dx * c.axisY - dy * c.axisX
          addPoint(c.row, c.point, c.axisY, -c.axisX)
          F[c.row + 1] = bodyTheta(c.point.body)
          setThetaDeriv(c.row + 1, c.point.body, 1)
          break
        }
        case 'distance': {
          const [ax, ay] = pointAt(c.a)
          const [bx, by] = pointAt(c.b)
          const dx = ax - bx
          const dy = ay - by
          F[c.row] = dx * dx + dy * dy - c.lengthSq
          addPoint(c.row, c.a, 2 * dx, 2 * dy)
          addPoint(c.row, c.b, -2 * dx, -2 * dy)
          break
        }
        case 'gear': {
          const slopeB = c.internal ? -c.teethB : c.teethB
          F[c.row] = c.teethA * bodyTheta(c.a) + slopeB * bodyTheta(c.b)
          setThetaDeriv(c.row, c.a, c.teethA)
          setThetaDeriv(c.row, c.b, slopeB)
          break
        }
        case 'belt': {
          F[c.row] = c.radiusA * bodyTheta(c.a) - c.radiusB * bodyTheta(c.b)
          setThetaDeriv(c.row, c.a, c.radiusA)
          setThetaDeriv(c.row, c.b, -c.radiusB)
          break
        }
        case 'screw': {
          const [px, py] = pointAt(c.point)
          const dx = px - c.point.x
          const dy = py - c.point.y
          F[c.row] = dx * c.axisX + dy * c.axisY - (c.leadScene * bodyTheta(c.point.body)) / TWO_PI
          addPoint(c.row, c.point, c.axisX, c.axisY)
          setThetaDeriv(c.row, c.point.body, -c.leadScene / TWO_PI)
          break
        }
        case 'cam': {
          const thetaDriver = bodyTheta(c.driver)
          const { value, slope } = camLift(c.theta, c.lift, thetaDriver)
          const [px, py] = pointAt(c.follower)
          const dx = px - c.follower.x
          const dy = py - c.follower.y
          F[c.row] = value - (dx * c.dirX + dy * c.dirY)
          addPoint(c.row, c.follower, -c.dirX, -c.dirY)
          setThetaDeriv(c.row, c.driver, slope)
          break
        }
      }
    }

    const rowBase = this.constraints.length ? this.equationCount - this.drivers.length : 0
    let row = rowBase
    for (const d of this.drivers) {
      if (d.type === 'angle') {
        F[row] = bodyTheta(d.body) - (this.currentAngle ?? 0)
        setThetaDeriv(row, d.body, 1)
      } else {
        const [px, py] = pointAt(d.point)
        const dx = px - d.point.x
        const dy = py - d.point.y
        F[row] = dx * d.axisX + dy * d.axisY - d.speed * (this.currentTime ?? 0)
        addPoint(row, d.point, d.axisX, d.axisY)
      }
      row += 1
    }
  }

  private currentAngle: number | null = null
  private currentTime = 0

  private solveInternal(angle: number | null, time: number): KinematicPose {
    this.currentAngle = angle
    this.currentTime = time
    const n = this.unknownCount
    const m = this.equationCount
    const s = angle === null ? time : angle
    const q = this.q.slice()
    // 预测初值：平行四边形这类机构在两曲柄共线时是分支交点（雅可比降秩，
    // 两个装配分支在此重合）；只用上一帧做初值时，Newton 的零空间方向是任意的，
    // 一步就可能跳到反对边分支。等步长时用二阶外推（3q₀ − 3q₋₁ + q₋₂），
    // 它在 cusp 处比线性外推准得多；步长不等（实时播放的帧间隔抖动）时退回线性。
    const ds = this.lastS === null ? null : s - this.lastS
    if (ds !== null && Math.abs(ds) > 1e-15 && Math.abs(ds) <= 0.5 && this.prevQ && this.lastS !== null) {
      const dsPrev = this.prevS === null ? null : this.lastS - this.prevS
      const dsPrev2 = this.prevS === null || this.prevPrevS === null ? null : this.prevS - this.prevPrevS
      const dsPrev3 = this.prevPrevS === null || this.prevPrevPrevS === null ? null : this.prevPrevS - this.prevPrevPrevS
      if (
        dsPrev !== null &&
        Math.abs(dsPrev) > 1e-12 &&
        this.prevPrevQ &&
        dsPrev2 !== null &&
        Math.abs(dsPrev2) > 1e-12 &&
        Math.abs(ds - dsPrev) < 0.2 * Math.abs(dsPrev) &&
        Math.abs(dsPrev - dsPrev2) < 0.2 * Math.abs(dsPrev2)
      ) {
        if (
          this.prevPrevPrevQ &&
          dsPrev3 !== null &&
          Math.abs(dsPrev3) > 1e-12 &&
          Math.abs(dsPrev2 - dsPrev3) < 0.2 * Math.abs(dsPrev3)
        ) {
          // 三次外推：cusp 处再降一阶误差
          for (let i = 0; i < q.length; i += 1) {
            q[i] = 4 * this.q[i] - 6 * this.prevQ[i] + 4 * this.prevPrevQ[i] - this.prevPrevPrevQ[i]
          }
        } else {
          for (let i = 0; i < q.length; i += 1) {
            q[i] = 3 * this.q[i] - 3 * this.prevQ[i] + this.prevPrevQ[i]
          }
        }
      } else if (ds !== null && dsPrev !== null && Math.abs(dsPrev) > 1e-12) {
        const factor = ds / dsPrev
        if (Math.abs(factor) <= 4) {
          for (let i = 0; i < q.length; i += 1) {
            q[i] += (this.q[i] - this.prevQ[i]) * factor
          }
        }
      }
    }
    let lambda = 1e-6
    let F = new Float64Array(m)
    this.evaluate(q, F, null)
    let lastDq = Infinity

    for (let iter = 0; iter < MAX_ITER; iter += 1) {
      const norm = maxAbs(F)
      if (!Number.isFinite(norm)) throw this.solveFailure(angle, time, Number.NaN)
      if (norm < SOLVE_TOL) break
      const J = new Float64Array(m * n)
      this.evaluate(q, F, J)

      const cost0 = costOf(F)
      let accepted = false
      let attempt = 0
      for (; attempt < 8; attempt += 1) {
        // A = JᵀJ + λ·diag(JᵀJ)；g = JᵀF。λ 在对角上加，保持尺度不变。
        const A: Float64Array[] = Array.from({ length: n }, () => new Float64Array(n))
        const g = new Float64Array(n)
        for (let r = 0; r < m; r += 1) {
          const off = r * n
          for (let i = 0; i < n; i += 1) {
            const ji = J[off + i]
            if (ji === 0) continue
            g[i] += ji * F[r]
            for (let j = 0; j < n; j += 1) A[i][j] += ji * J[off + j]
          }
        }
        for (let i = 0; i < n; i += 1) {
          // 有未知量暂时不出现在任何约束里（dof>0）时对角为 0，λ·diag 也是 0，
          // 矩阵奇异；给一个绝对下限，让 Δq 在这一维取 0 而不是让整次求解失败。
          A[i][i] += lambda * Math.max(A[i][i], 1e-9)
        }
        const rhs = new Float64Array(n)
        for (let i = 0; i < n; i += 1) rhs[i] = -g[i]
        const dq = solveLinear(A, rhs)
        if (!dq) {
          lambda = Math.min(LAMBDA_MAX, lambda * 10)
          continue
        }
        const qn = new Float64Array(q.length)
        for (let i = 0; i < q.length; i += 1) qn[i] = q[i] + dq[i]
        const Fn = new Float64Array(m)
        this.evaluate(qn, Fn, null)
        const costn = costOf(Fn)
        if (costn < cost0) {
          q.set(qn)
          F = Fn
          lastDq = maxAbs(dq)
          lambda = Math.max(LAMBDA_MIN, lambda / 3)
          accepted = true
          break
        }
        lambda = Math.min(LAMBDA_MAX, lambda * 10)
      }
      if (!accepted) {
        throw this.solveFailure(angle, time, maxAbs(F))
      }
      if (lastDq < 1e-14) {
        // 步长归零但仍未达到残差阈值：继续迭代没有意义，直接判失败（不要静默返回坏解）
        if (maxAbs(F) > ACCEPT_TOL) throw this.solveFailure(angle, time, maxAbs(F))
        break
      }
    }

    const residual = maxAbs(F)
    if (residual > ACCEPT_TOL) throw this.solveFailure(angle, time, residual)
    this.prevPrevPrevQ = this.prevPrevQ
    this.prevPrevPrevS = this.prevPrevS
    this.prevPrevQ = this.prevQ
    this.prevPrevS = this.prevS
    this.prevQ = this.q.slice()
    this.prevS = this.lastS
    this.lastS = s
    this.lastTime = time
    this.q = q
    this.pose = this.poseFromQ(q)
    return this.pose
  }

  private solveFailure(angle: number | null, time: number, residual: number): Error {
    const angleText =
      angle === null
        ? `时间 ${time.toFixed(6)} s`
        : `驱动角 ${deg(angle).toFixed(2)}°`
    return new Error(
      `约束求解未收敛（${angleText}，残差 ‖F‖∞ = ${escape(residual)} 场景单位 ≈ `
      + `${escape(residual / this.build.scale)} mm）：`
      + `请检查杆长 / 点坐标 / 导路方向是否自相矛盾`,
    )
  }

  private poseFromQ(q: Float64Array): KinematicPose {
    const position = new Map<string, THREE.Vector3>()
    const rotation = new Map<string, number>()
    for (const body of this.bodies) {
      if (body.index < 0) {
        position.set(body.id, body.home.clone())
        rotation.set(body.id, 0)
        continue
      }
      position.set(
        body.id,
        new THREE.Vector3(
          body.home.x + q[body.index],
          body.home.y + q[body.index + 1],
          body.home.z,
        ),
      )
      rotation.set(body.id, q[body.index + 2])
    }
    return { position, rotation }
  }
}

function rowsOfRuntime(c: ConstraintRuntime): number {
  switch (c.type) {
    case 'revolute':
    case 'prismatic':
      return 2
    default:
      return 1
  }
}

/**
 * 凸轮升程查表（线性插值）。
 *
 * θ 是驱动构件的**增量角**（弧度），profile 用度；归一化到 0..360。
 * 返回 value 与 d(value)/dθ（场景单位 / 弧度），后者给解析雅可比用。
 * 表不覆盖 360° 时端部取常值（斜率 0）——教学凸轮通常给整圈，这里只是兜底。
 */
function camLift(theta: number[], lift: number[], angleRad: number): { value: number; slope: number } {
  const angle = ((deg(angleRad) % 360) + 360) % 360
  if (angle <= theta[0]) {
    // 起点在凸轮轮廓的折点上：用**右邻段**的斜率，不能用 0。否则从 0° 出发时
    // 升程约束在初始线性化里没有 θ 方向，Newton 只能靠驱动行把 θ 拉过去，
    // 第一步就会因为升程残差变大而被 LM 拒绝（实测凸轮机构 90° 直接无解）。
    const span = theta[1] - theta[0]
    return {
      value: lift[0],
      slope: span > 0 ? ((lift[1] - lift[0]) / span) * (180 / Math.PI) : 0,
    }
  }
  if (angle >= theta[theta.length - 1]) return { value: lift[lift.length - 1], slope: 0 }
  let lo = 0
  let hi = theta.length - 1
  while (hi - lo > 1) {
    const mid = (lo + hi) >> 1
    if (theta[mid] <= angle) lo = mid
    else hi = mid
  }
  const span = theta[hi] - theta[lo]
  const t = span > 0 ? (angle - theta[lo]) / span : 0
  const value = lift[lo] + (lift[hi] - lift[lo]) * t
  const slopePerDegree = span > 0 ? (lift[hi] - lift[lo]) / span : 0
  // profile 的角度单位是度，而未知量 dθ 是弧度：d lift/dθ_rad = d lift/dθ_deg × 180/π
  return { value, slope: (slopePerDegree * 180) / Math.PI }
}
