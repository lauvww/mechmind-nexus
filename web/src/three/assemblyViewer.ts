/**
 * 通用三维装配查看器内核（与 Vue 解耦）。
 *
 * 只做装配查看必需的事，不引第三方查看器库：
 * - 原样保留 GLB 节点树，零件清单从 scene graph 自动抽取；
 * - 爆炸视图 radial / axis / custom，节点原始 position 精确可还原；
 * - manifest motions（rotate / fixed + 公转补偿）、assembly_steps 装配演示；
 * - 视角预设（恒按归一化显示）；
 * - **一个** requestAnimationFrame 循环里同时算爆炸、装配 tween、运动与相机 tween。
 *
 * 运动复合（行星轮自转 + 随行星架公转）采用**矩阵补偿**而不是插人工父节点：
 * 实测改父子关系会改动 GLB 层级（节点路径变化 → manifest 按名查找失效、
 * 卸载时容易漏掉几何），而补偿只写 node.position/quaternion，层级零侵入。
 */
import * as THREE from 'three'
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js'
import { RoomEnvironment } from 'three/examples/jsm/environments/RoomEnvironment.js'
import {
  axisVector,
  isVec3,
  type AssemblyManifest,
  type MotionSpec,
  type Vec3,
} from './assemblyModel'
import {
  buildPrimitiveModel,
  type PrimitiveBuildResult,
} from './primitiveModel'
import {
  MechanismSolver,
  type KinematicPose,
  type MechanismBuild,
  type MechanismSpec,
} from './kinematics'
import {
  applyLinkTransformNormal,
  applyLinkTransformToPoint,
  linkTransform,
  solveFourBarGeometry,
} from './geometryAdapter'

export type ViewPreset = 'front' | 'side' | 'top' | 'iso'

export interface ViewerSnapshot {
  explode: number
  playing: boolean
  nodes: Array<{
    name: string
    position: Vec3
    quaternion: Vec4
    /** 欧拉角（弧度，XYZ 序），方便验收直接比对「节点在转」 */
    rotation: Vec3
  }>
}

type Vec4 = [number, number, number, number]

interface ExplodeUnit {
  node: THREE.Object3D
  name: string
  home: THREE.Vector3
  /** 世界方向（单位向量），加载时按 home 姿态算一次 */
  directionWorld: THREE.Vector3
  /** 装配姿态下的世界包围盒（爆炸取景用，不能拿当前位姿算） */
  homeBox: THREE.Box3
  /** 该零件的爆炸距离（世界单位） */
  distance: number
  /** 当前爆炸系数 0..1 */
  factor: number
  /** 装配演示已回位：不再跟随滑块（否则下一步会被重新弹开） */
  assembledDone: boolean
  /** 父空间爆炸位移（不直接写 position，统一由 applyPositions 合成） */
  explodeOffset: THREE.Vector3
  /** 装配演示的 tween：从 factor 当前值到目标 */
  tween: { from: number; to: number; start: number; duration: number } | null
}

interface PathComponentState {
  mesh: THREE.Mesh
  /** 该连通分量在原始 position 属性中的顶点索引 */
  indices: number[]
  /** 原始顶点坐标（每帧从这里重置，避免误差累积） */
  basePositions: Float32Array
  baseNormals: Float32Array | null
  center: THREE.Vector3
  /** 分量中心在闭环路径上的初始弧长与投影点（世界坐标） */
  s0: number
  /** 网格世界矩阵的逆，用于把世界路径换算回该网格的局部坐标 */
  worldToLocal: THREE.Matrix4
  path0Local: THREE.Vector3
  tangent0Local: THREE.Vector3
  /** 路径所在平面的法线（局部坐标），处理 180° 对跖翻转时用 */
  planeNormalLocal: THREE.Vector3
}

interface PathMotionState {
  path: THREE.Vector3[]
  cumulative: number[]
  length: number
  components: PathComponentState[]
  speed: number
  direction: number
}

interface MotionState {
  spec: MotionSpec
  node: THREE.Object3D
  homeQuaternion: THREE.Quaternion
  /** 父空间下的旋转轴 */
  axis: THREE.Vector3
  /** 节点本地坐标下的旋转中心；null 表示绕节点原点 */
  pivotLocal: THREE.Vector3 | null
  /** 为了让 pivotLocal 保持不动而叠加到父空间 position 上的补偿 */
  pivotOffset: THREE.Vector3
  rpm: number
  /** 公转补偿：载体当前世界矩阵相对装配姿态的增量，作用在节点装配世界位置上 */
  orbit: {
    carrier: THREE.Object3D
    carrierHomeInverse: THREE.Matrix4
    /** 显式圆心（给了就按圆心旋转，而不是跟随载体） */
    center: THREE.Vector3 | null
    axis: THREE.Vector3
    rpm: number
  } | null
  /** 该节点在装配姿态下的世界位置（取几何中心，不是节点原点） */
  homeWorld: THREE.Vector3
  /** 该几何中心在父空间的位置（公转偏移的基准） */
  homeLocalCenter: THREE.Vector3
  /** 该节点装配姿态的父空间位置（节点 position 原值） */
  homePosition: THREE.Vector3
  /** 公转产生的父空间位移增量（叠加到爆炸位移上，而不是覆盖 position） */
  orbitOffset: THREE.Vector3
  /** 平移动作产生的父空间位移增量 */
  translateOffset: THREE.Vector3
  /** 平移位移曲线（毫米）与毫米→场景单位换算 */
  profile: number[] | null
  unitScale: number
}

export interface ViewerOptions {
  /** 场景背景色（十六进制）；默认深色工程画布。 */
  background?: number
  onStatus?: (text: string, kind: 'info' | 'warn' | 'error') => void
  onSelection?: (name: string, label: string) => void
  /**
   * 画布上点中零件：回调带零件名、显示名和**相对画布的点击位置**（px），
   * 由 Vue 层在鼠标旁弹出小气泡；点空白处回调 null。
   */
  onPick?: (payload: { name: string; label: string; x: number; y: number } | null) => void
}

/** 统一金属色调（无贴图材质用）：中性钢灰，避免不同 CAD 的色差 */
const UNIFIED_METAL_COLOR = 0xaab2bc

const HIGHLIGHT_COLOR = new THREE.Color(0x0b8e9c)
const CAMERA_TWEEN_MS = 520
const ASSEMBLY_TWEEN_MS = 640
const DEFAULT_EXPLODE_DISTANCE = 0.55
/**
 * 「停用」状态的裁剪平面常数：平面方程是 ``n·p + c > 0`` 才保留，c 取一个大正数，
 * 任何模型点都在保留侧，等价于不裁剪，又不用增删平面（增删会触发着色器重编译）。
 */
const CLIP_DISABLED = 1e6
/** 三个基准面的颜色：X 红 / Y 绿 / Z 蓝，与 CAD 习惯一致 */
const DATUM_COLORS = { x: 0xe05252, y: 0x3f9d5a, z: 0x3b74d8 } as const

function easeInOut(t: number): number {
  return t < 0.5 ? 2 * t * t : 1 - (-2 * t + 2) ** 2 / 2
}

function isZero(vector: THREE.Vector3): boolean {
  return vector.lengthSq() < 1e-12
}

/** 纯坐标轴 / 网格 / 空辅助节点的名字，零件清单里过滤掉。 */
const HELPER_NAME = /^(axis|axes|grid|helper|helpers|pivot|origin|world|rootnode|scene|sketch)$/i

export class AssemblyViewer {
  private readonly host: HTMLElement
  private readonly options: ViewerOptions

  private readonly scene: THREE.Scene
  private readonly camera: THREE.PerspectiveCamera
  private readonly renderer: THREE.WebGLRenderer
  private readonly controls: OrbitControls

  private root: THREE.Object3D | null = null
  private manifest: AssemblyManifest | null = null

  private units = new Map<string, ExplodeUnit>()
  private unitList: ExplodeUnit[] = []
  private motions: MotionState[] = []
  private pathMotions: PathMotionState[] = []
  private assemblyQueue: Array<{ label: string; names: string[] }> = []
  private assembled = 0
  /** 图元资产的构建结果（含归一化 scale），运动学换算用 */
  private primitiveBuild: PrimitiveBuildResult | null = null
  /** 构件 id → 场景节点（运动学位姿写回用） */
  private kinematicsNodes = new Map<string, THREE.Object3D>()
  /** 构件节点名 → 关节在构件局部坐标系的位置（场景单位；由建模位姿反推） */
  private jointLocals = new Map<string, Map<string, THREE.Vector3>>()
  /**
   * 运动学解出的「纯净」位姿（不含爆炸偏移）。
   *
   * 必须单独存：applyPositions 若直接拿 node.position 当基准，那个值已含上一帧的
   * 爆炸偏移，每帧再叠一次就会累加——实测参数化机构爆炸位移涨到 76.7 场景单位、
   * 归零后残留 81.6，零件直接飞出画面。
   */
  private kinematicPositions = new Map<string, THREE.Vector3>()
  /** 机构的约束图声明；有它时运动走 Newton 求解而不是固定转速 */
  private kinematics: MechanismSpec | null = null
  /** 四杆 GLB 当前生效的杆件缩放/位姿（相对源点），供重新对齐与诊断用 */
  private fourBarLinks = new Map<string, {
    node: THREE.Object3D
    pivot: [number, number]
    tip: [number, number]
    sourcePivot: Vec3
    sourceTip: Vec3
  }>()
  /** 四杆 GLB 每个 mesh 的源顶点坐标（幂等重应用/多参数变更用） */
  private fourBarSourcePositions = new WeakMap<THREE.Mesh, Float32Array>()
  private fourBarSourceNormals = new WeakMap<THREE.Mesh, Float32Array>()
  /** 装配姿态下各节点的初始 TRS（运动学写回/热更新前恢复，避免旋转累积） */
  private sourceTransforms = new Map<THREE.Object3D, { position: THREE.Vector3; quaternion: THREE.Quaternion }>()
  /** 持有热启动状态的求解器；每帧复用，保证同一条装配分支 */
  private kinematicsSolver: MechanismSolver | null = null
  /** 求解器需要的 scale / home（构件 id → 根坐标系建模位置） */
  private kinematicsBuild: MechanismBuild | null = null
  /** 最近一次求解失败的原因；写进状态文案，供定位「为什么不动了」 */
  private kinematicsError: string | null = null

  private highlightedMaterials: Array<{
    material: THREE.MeshStandardMaterial
    emissive: THREE.Color
    intensity: number
  }> = []
  /** 当前被高亮的节点集合（教学观察模式可多选重点零件） */
  private sceneHighlightedNodes: string[] = []
  /** 运动播放速度倍率（教学演示用，1 为原始速度） */
  private motionSpeed = 1

  /** 用户拖动的目标值（0..1），每帧阻尼逼近 explodeCurrent。 */
  private explodeTarget = 0
  private explodeCurrent = 0
  private explodeMode: 'radial' | 'axis' | 'custom' | 'stack' = 'radial'
  private explodeDistanceRatio = DEFAULT_EXPLODE_DISTANCE
  private explodeAxis: Vec3 = [0, 1, 0]
  private explodeCustom: Record<string, { direction: Vec3; distance?: number }> = {}
  private explodeOrder: string[] = []
  private explodeGapRatio = 0.08
  private explodeStagger: Vec3 = [0, 0, 0]
  private explodeStaggerStepRatio = 0

  /**
   * 剖切用的三个基准面（法向分别是 X / Y / Z），**始终挂在每个材质上**。
   *
   * 不在启用/停用时增删数组元素：three.js 的裁剪平面数量参与着色器编译，改数量要
   * 重新编译所有材质（切一次卡一下）。改成固定三张平面，停用时把 constant 推到包围盒
   * 外——数学上等价于"不裁剪"，零重编译。
   */
  private readonly clipPlanes: THREE.Plane[] = [
    new THREE.Plane(new THREE.Vector3(1, 0, 0), CLIP_DISABLED),
    new THREE.Plane(new THREE.Vector3(0, 1, 0), CLIP_DISABLED),
    new THREE.Plane(new THREE.Vector3(0, 0, 1), CLIP_DISABLED),
  ]
  /** 当前剖切轴；null = 不剖切 */
  private sectionAxis: 'x' | 'y' | 'z' | null = null
  /** 剖切位置，0 = 包围盒最小端，1 = 最大端 */
  private sectionOffset = 0.5
  /** 反向：从另一侧切掉 */
  private sectionFlip = false
  /** 三个基准面是否常显（默认隐藏，只有剖切时显示当前那张） */
  private datumVisible = false
  private readonly datumGroup = new THREE.Group()
  private datumParts = {} as Record<'x' | 'y' | 'z', { mesh: THREE.Mesh; edge: THREE.LineSegments }>
  private readonly modelBox = new THREE.Box3()
  /** 模型材质（剖切时要统一改 side：壳体被切开后要看得到内表面） */
  private modelMaterials: THREE.MeshStandardMaterial[] = []

  private playing = false
  private motionTime = 0

  private size = { width: 1, height: 1 }
  private readonly clock = new THREE.Clock()
  private frameId = 0
  private disposed = false
  /** 加载代际：快速切换资产时，先发起的 load 不能在后者之后 adoptRoot */
  private loadToken = 0

  private camTween: {
    from: THREE.Vector3
    to: THREE.Vector3
    fromTarget: THREE.Vector3
    toTarget: THREE.Vector3
    start: number
  } | null = null

  private resizeObserver: ResizeObserver | null = null
  private readonly pmrem: THREE.PMREMGenerator
  private readonly envTexture: THREE.Texture

  /** 点击拾取：只有"按下到抬起几乎没移动"才算点选，避免拖动旋转时误弹气泡 */
  private readonly raycaster = new THREE.Raycaster()
  private readonly pointerNdc = new THREE.Vector2()
  private pointerDown: { x: number; y: number } | null = null

  constructor(host: HTMLElement, options: ViewerOptions = {}) {
    this.host = host
    this.options = options
    this.size = {
      width: host.clientWidth || 640,
      height: host.clientHeight || 460,
    }

    this.scene = new THREE.Scene()
    this.scene.background = new THREE.Color(options.background ?? 0x192630)

    this.camera = new THREE.PerspectiveCamera(45, this.size.width / this.size.height, 0.01, 5000)
    this.camera.position.set(2.1, 1.6, 2.6)

    this.renderer = new THREE.WebGLRenderer({ antialias: true, powerPreference: 'high-performance' })
    // DPR 上限 2：高分屏 3x 渲染对装配体没有可见收益，只增功耗
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2))
    this.renderer.setSize(this.size.width, this.size.height)
    this.renderer.outputColorSpace = THREE.SRGBColorSpace
    // 金属材质必须有环境反射，否则 metalness 高的表面只剩黑色（旧版就是这样：
    // 0.85 金属度 + 场景里没有任何 environment → 整机发黑）。
    // ACES 色调映射把高光压进可显示范围，避免反射处过曝成纯白块。
    this.renderer.toneMapping = THREE.ACESFilmicToneMapping
    this.renderer.toneMappingExposure = 0.92
    // 逐材质裁剪（剖切）必须先打开；关着时 material.clippingPlanes 会被忽略
    this.renderer.localClippingEnabled = true
    host.appendChild(this.renderer.domElement)

    // 程序化室内环境（不加载 HDR 文件）：给 PBR 金属一个可信的反射来源
    this.pmrem = new THREE.PMREMGenerator(this.renderer)
    this.envTexture = this.pmrem.fromScene(new RoomEnvironment(), 0.04).texture
    this.scene.environment = this.envTexture
    this.scene.environmentIntensity = 0.7

    this.controls = new OrbitControls(this.camera, this.renderer.domElement)
    this.controls.enableDamping = true
    this.controls.dampingFactor = 0.08
    this.controls.target.set(0, 0, 0)

    // 环境贴图已提供大部分漫反射与反射；灯光只负责方向感与轮廓，
    // 强度比"无环境"时低一档，否则金属表面会过曝成白片。
    this.scene.add(new THREE.HemisphereLight(0xffffff, 0x556070, 0.75))
    const key = new THREE.DirectionalLight(0xffffff, 1.15)
    key.position.set(4, 7, 5)
    this.scene.add(key)
    const fill = new THREE.DirectionalLight(0xdde6ff, 0.45)
    fill.position.set(-5, 2, -4)
    this.scene.add(fill)
    const rim = new THREE.DirectionalLight(0xffffff, 0.35)
    rim.position.set(-2, 4, -6)
    this.scene.add(rim)

    // 基准面默认隐藏；放在单独 group 里，剖切时只显示当前那张
    this.buildDatumPlanes()
    this.datumGroup.visible = false
    this.scene.add(this.datumGroup)

    this.resizeObserver = new ResizeObserver(() => this.resize())
    this.resizeObserver.observe(host)

    this.renderer.domElement.addEventListener('pointerdown', this.handlePointerDown)
    this.renderer.domElement.addEventListener('pointerup', this.handlePointerUp)

    this.loop()
  }

  // ------------------------------------------------------------------
  // 点击拾取（零件名气泡）
  // ------------------------------------------------------------------

  private readonly handlePointerDown = (event: PointerEvent): void => {
    if (event.button !== 0) return
    this.pointerDown = { x: event.clientX, y: event.clientY }
  }

  /**
   * 松开鼠标时拾取零件。
   *
   * 位移超过 6px 视为拖动旋转/平移，不弹气泡——否则每次转视角都会误触。
   * 命中空白则清掉高亮并通知上层收起气泡。
   */
  private readonly handlePointerUp = (event: PointerEvent): void => {
    const start = this.pointerDown
    this.pointerDown = null
    if (event.button !== 0 || !start) return
    if (Math.hypot(event.clientX - start.x, event.clientY - start.y) > 6) return
    if (!this.root) return

    const rect = this.renderer.domElement.getBoundingClientRect()
    if (!rect.width || !rect.height) return
    const x = event.clientX - rect.left
    const y = event.clientY - rect.top
    this.pointerNdc.set((x / rect.width) * 2 - 1, -(y / rect.height) * 2 + 1)
    this.raycaster.setFromCamera(this.pointerNdc, this.camera)

    const hit = this.raycaster
      .intersectObject(this.root, true)
      .find((item) => {
        const mesh = item.object as THREE.Mesh
        return Boolean(mesh.isMesh && mesh.visible && mesh.material)
      })
    if (!hit) {
      this.highlight(null)
      this.options.onPick?.(null)
      return
    }
    const part = this.resolvePart(hit.object)
    if (!part) {
      this.options.onPick?.(null)
      return
    }
    this.highlight(part)
    const label = this.manifest?.nodes?.[part]?.label || part
    this.options.onPick?.({ name: part, label, x, y })
  }

  /**
   * 命中的网格 → 零件级节点名。
   *
   * 优先取 manifest 声明名（零件清单与高亮都用它），其次是爆炸单元名；
   * 都没有时退回最近的具名祖先，避免点到没进清单的网格就没有反馈。
   */
  private resolvePart(object: THREE.Object3D): string | null {
    const declared = this.manifest?.nodes ?? {}
    let node: THREE.Object3D | null = object
    let fallback: string | null = null
    while (node && node !== this.root) {
      if (node.name && (declared[node.name] || this.units.has(node.name))) return node.name
      if (!fallback && node.name && !HELPER_NAME.test(node.name)) fallback = node.name
      node = node.parent
    }
    return fallback
  }

  // ------------------------------------------------------------------
  // 尺寸
  // ------------------------------------------------------------------

  private resize(): void {
    const width = this.host.clientWidth
    const height = this.host.clientHeight
    if (!width || !height) return
    this.size = { width, height }
    this.renderer.setSize(width, height)
    this.camera.aspect = width / height
    this.camera.updateProjectionMatrix()
  }

  // ------------------------------------------------------------------
  // 加载
  // ------------------------------------------------------------------

  async load(source: string, manifest: AssemblyManifest | null): Promise<void> {
    const token = ++this.loadToken
    this.disposeModel()
    this.cancelCameraTween()
    this.manifest = manifest
    this.resetLoadState()

    const buffer = await this.fetchModel(source)
    if (token !== this.loadToken) return
    const object = await this.parseGlb(buffer)
    if (this.disposed || token !== this.loadToken) {
      this.disposeObject(object)
      return
    }
    this.adoptRoot(object)
    // 四杆 GLB 的可调几何：按 manifest.geometry 对杆件做沿长度轴的缩放并重新对齐铰点。
    // 必须在 setupKinematics 之前完成（求解器读取建模位姿与点坐标）；失败不静默。
    this.applyFourBarGeometry()
    // GLB 资产也可以带 kinematics：约束图的点由源几何实测（manifest.kinematics.points），
    // 于是 GLB 与参数化图元走同一条通用约束求解器。
    if (manifest?.kinematics) this.setupKinematics()
  }

  /**
   * 从参数化图元 manifest 构建场景（不下载任何文件）。
   *
   * 与 GLB 路径共用 ``adoptRoot``，所以零件清单、爆炸、装配演示、取景、
   * 视图预设全部原样可用；差别只在几何来源与运动求解（见 ``kinematics``）。
   */
  loadPrimitive(manifest: AssemblyManifest | null): void {
    // 抬起代际：正在下载的 GLB 请求回来时会被 token 校验丢弃
    this.loadToken += 1
    this.disposeModel()
    this.cancelCameraTween()
    this.manifest = manifest
    this.resetLoadState()

    const spec = manifest?.primitive
    if (!spec) throw new Error('manifest 缺少 primitive 定义')
    const build = buildPrimitiveModel(spec)
    if (this.disposed) {
      this.disposeObject(build.root)
      return
    }
    this.primitiveBuild = build
    this.adoptRoot(build.root)
    this.setupKinematics()
  }

  /**
   * 热更新 primitive 几何（同一 Viewer / 同一 canvas）：实验工作区调曲柄滑块或
   * 平行四边形尺寸时调用。按新 manifest.primitive 生成毫米几何并写回现有节点的
   * 几何与 TRS，保留材质/剖切/相机/爆炸状态，然后按新 kinematics 重新 setup。
   * 不换 root 对象（kinematicsNodes 等外部引用仍指向同一批 Object3D）。
   */
  updatePrimitive(manifest: AssemblyManifest | null): void {
    if (!manifest?.primitive || !this.root) throw new Error('manifest 缺少 primitive 定义')
    const oldManifest = this.manifest
    const build = buildPrimitiveModel(manifest.primitive)
    // 与 GLB 路径一致：保留新 primitive 的归一化几何，再把 prim 的节点树写回当前根。
    // 这里直接以新 build.root 为几何来源；旧节点保留材质，不做 destroy。
    if (this.disposed) {
      this.disposeObject(build.root)
      return
    }
    const targets = new Map<string, THREE.Object3D>()
    this.root.traverse((child) => {
      if (child.name) targets.set(child.name, child)
    })
    const sources = new Map<string, THREE.Object3D>()
    build.root.traverse((child) => {
      if (child.name) sources.set(child.name, child)
    })
    // 逐节点写回：节点 position/quaternion/scale + mesh 的 BufferGeometry
    for (const [name, source] of sources) {
      const target = targets.get(name)
      if (!target) continue
      target.position.copy(source.position)
      target.quaternion.copy(source.quaternion)
      target.scale.copy(source.scale)
      const sm = source as THREE.Mesh
      const tm = target as THREE.Mesh
      if (sm.isMesh && tm.isMesh && tm.geometry) {
        tm.geometry.dispose()
        tm.geometry = sm.geometry.clone()
        tm.geometry.computeBoundingBox()
        tm.geometry.computeBoundingSphere()
      }
    }
    // 释放临时重建树里没有被转移的几何（已被 clone，避免内存泄漏）
    build.root.traverse((child) => {
      const mesh = child as THREE.Mesh
      if (mesh.isMesh && mesh.geometry) mesh.geometry.dispose()
    })
    this.manifest = manifest
    // 归一化 scale 随新几何变化，kinematics 的 mm→scene 换算取自 primitiveBuild.scale。
    this.primitiveBuild = {
      root: this.root,
      scale: build.scale,
    }
    // 新几何可能改变节点位置（杆长变了）；清掉上一位姿的求解缓存后重设求解器。
    this.kinematicsError = null
    this.kinematicsSolver = null
    this.kinematicsBuild = null
    this.kinematics = null
    this.kinematicsNodes.clear()
    this.jointLocals.clear()
    this.kinematicPositions.clear()
    for (const [object, source] of this.sourceTransforms) {
      void object
      void source
    }
    this.updateSourceTransformsFromRoot()
    this.root.updateMatrixWorld(true)
    this.applyExplodeConfig()
    this.collectUnits()
    this.collectMotions()
    this.buildAssemblyQueue()
    this.modelBox.setFromObject(this.root)
    this.layoutDatumPlanes()
    if (manifest.kinematics) this.setupKinematics()
    void oldManifest
  }

  /** primitive 热更新后，节点 TRS 已改变：重新记录源 TRS 并同步爆炸基准。 */
  private updateSourceTransformsFromRoot(): void {
    if (!this.root) return
    this.sourceTransforms.clear()
    this.root.traverse((child) => {
      if (child.name) {
        this.sourceTransforms.set(child, {
          position: child.position.clone(),
          quaternion: child.quaternion.clone(),
        })
      }
    })
  }

  /**
   * 把 manifest.kinematics 的毫米坐标 / scale / 各节点建模位姿整理成求解器输入。
   *
   * 两个来源共用一条路径：
   * - 参数化图元：scale 来自 ``buildPrimitiveModel``（不是 1！最大边归一化到 1）；
   * - GLB：scale = 1 / max(dimensions_mm)，节点位置直接取自场景。
   *
   * home 必须换算到**根节点坐标系**：GLB 常在场景根与零件之间夹一层包装 group，
   * 直接拿 node.position 在包装层有缩放/平移时会把位姿算错。求解器内部统一用
   * 根坐标系（场景单位），写回时再换回节点父空间。
   */
  private buildKinematics(): MechanismBuild | null {
    const spec = this.manifest?.kinematics
    if (!spec || !this.root) return null
    if (!Array.isArray(spec.bodies) || !spec.bodies.length) {
      throw new Error('kinematics.bodies 必须是非空数组')
    }
    const dims = this.manifest?.dimensions_mm
    // 归一化系数来源：primitive 构建结果 → dimensions_mm 的倒数 → manifest.scale_to_unit。
    // 最后一项是老 manifest 自带的系数（没有 dimensions_mm 时用）。
    const scale =
      this.primitiveBuild?.scale ??
      (dims && dims.length ? 1 / Math.max(...dims) : null) ??
      this.manifest?.scale_to_unit ??
      null
    if (!scale || !Number.isFinite(scale) || scale <= 0) {
      throw new Error(
        '运动学缺少毫米 → 场景单位的换算：参数化资产需要 primitive，'
        + 'GLB 资产需要 dimensions_mm 或 scale_to_unit',
      )
    }

    this.root.updateMatrixWorld(true)
    const home = new Map<string, THREE.Vector3>()
    const homeQuaternion = new Map<string, THREE.Quaternion>()
    const homeWorldMatrix = new Map<string, THREE.Matrix4>()
    this.kinematicsNodes.clear()
    for (const body of spec.bodies) {
      const node = this.root.getObjectByName(body.node)
      if (!node) {
        throw new Error(`运动学构件「${body.id}」的节点「${body.node}」不在场景里`)
      }
      // getWorldPosition → root.worldToLocal：自动穿过包装 group，得到根坐标系位置
      const world = node.getWorldPosition(new THREE.Vector3())
      home.set(body.id, this.root.worldToLocal(world))
      // GLB 节点可能带 CAD 建模旋转（例如锥齿轮 90°）；求解器的 dθ 是相对
      // 建模位姿的增量，写回时必须乘回原始四元数，否则加载即把姿态清零。
      homeQuaternion.set(body.id, node.quaternion.clone())
      homeWorldMatrix.set(body.id, node.matrixWorld.clone())
      this.kinematicsNodes.set(body.id, node)
    }
    return { scale, home, homeQuaternion, homeWorldMatrix }
  }

  /**
   * 四杆 GLB 几何参数化：沿杆长轴非等比拉伸并旋转/平移对齐到新铰点。
   *
   * 源 GLB 实测（两款 trimesh 导出）：节点无 TRS，网格顶点烘焙在根坐标系里，
   * 杆件端点就在 `manifest.kinematics.points` 的源坐标（mm × scale）。节点原点
   * 不在铰点上（双曲柄）或原点在节点矩阵平移里（另一类导出），所以不能靠改
   * node.position/scale（那会绕节点原点缩放、截面一起变胖、还会和求解器写回冲突）。
   *
   * 做法：对每个杆件节点下的 mesh，在其**局部顶点坐标**里应用「以源固定铰为
   * 基点、沿杆长方向乘 axialScale、截面不缩放、再旋转平移到新铰点」的映射；mesh
   * 的局部矩阵（无旋转缩放时）把映射原样带到根坐标系。每次都从保存的源顶点
   * 重算，保证重复提交参数幂等。法线按余切（1/axialScale）同样映射后归一化。
   */
  private applyFourBarGeometry(): void {
    const spec = this.manifest?.geometry
    if (!spec || spec.adapter !== 'four_bar' || !this.root || !this.manifest?.kinematics) return
    if (this.primitiveBuild) return
    const dims = this.manifest.dimensions_mm
    const scale = dims && dims.length ? 1 / Math.max(...dims) : (this.manifest.scale_to_unit ?? 0)
    if (!scale || !Number.isFinite(scale) || scale <= 0) {
      throw new Error('四杆 GLB 缺少 dimensions_mm / scale_to_unit，无法换算杆长轴')
    }
    const values: Record<string, number> = {}
    for (const parameter of spec.parameters ?? []) {
      const link = (spec.links ?? []).find((item) => item.parameter === parameter.key)
      values[parameter.key] = link?.length ?? parameter.default
    }
    const solved = solveFourBarGeometry(spec, this.manifest.kinematics, values, true)
    if (!solved.ok) throw new Error(`四杆几何与 manifest 不一致：${solved.error}`)
    // 约束图点坐标必须与视觉几何同步到同一目标姿态：把求解出的新铰点写回 viewer
    // 使用的 kinematics.points（manifest.geometry 的 target_* 同步记录）。
    this.manifest.kinematics = { ...this.manifest.kinematics, points: solved.solved.points }
    this.root.updateMatrixWorld(true)
    const rootInverse = this.root.matrixWorld.clone().invert()
    for (const link of solved.solved.links) {
      const node = this.root.getObjectByName(link.node)
      if (!node) throw new Error(`几何声明里的节点「${link.node}」不在场景里`)
      const transform = linkTransform(
        link.sourcePivot,
        link.sourceTip,
        link.pivot,
        link.tip,
        scale,
      )
      if (!transform) throw new Error(`杆件「${link.node}」源/目标铰点退化`)
      const meshes: THREE.Mesh[] = []
      node.traverse((child) => {
        if ((child as THREE.Mesh).isMesh) meshes.push(child as THREE.Mesh)
      })
      if (!this.sourceTransforms.has(node)) {
        this.sourceTransforms.set(node, {
          position: node.position.clone(),
          quaternion: node.quaternion.clone(),
        })
      }
      for (const mesh of meshes) {
        if (!this.sourceTransforms.has(mesh)) {
          this.sourceTransforms.set(mesh, {
            position: mesh.position.clone(),
            quaternion: mesh.quaternion.clone(),
          })
        }
        const geometry = mesh.geometry
        const position = geometry.getAttribute('position') as THREE.BufferAttribute | undefined
        if (!position) continue
        mesh.updateMatrixWorld(true)
        const localToRoot = rootInverse.clone().multiply(mesh.matrixWorld)
        // mesh 局部矩阵无旋转/缩放（实测 GLB）时，局部坐标 == 根坐标系；一般情况
        // 下把顶点转到根坐标系应用映射再转回局部。
        const rootToLocal = localToRoot.clone().invert()
        let source = this.fourBarSourcePositions.get(mesh)
        if (!source) {
          source = new Float32Array(position.array as Float32Array)
          this.fourBarSourcePositions.set(mesh, source)
        }
        const out = position.array as Float32Array
        const v = new THREE.Vector3()
        for (let i = 0; i < position.count; i += 1) {
          v.set(source[i * 3], source[i * 3 + 1], source[i * 3 + 2])
          v.applyMatrix4(localToRoot)
          const moved = applyLinkTransformToPoint([v.x, v.y, v.z], transform)
          v.set(moved[0], moved[1], moved[2])
          v.applyMatrix4(rootToLocal)
          out[i * 3] = v.x
          out[i * 3 + 1] = v.y
          out[i * 3 + 2] = v.z
        }
        position.needsUpdate = true
        geometry.computeBoundingBox()
        geometry.computeBoundingSphere()

        const normal = geometry.getAttribute('normal') as THREE.BufferAttribute | undefined
        if (!normal) continue
        let sourceNormal = this.fourBarSourceNormals.get(mesh)
        if (!sourceNormal) {
          sourceNormal = new Float32Array(normal.array as Float32Array)
          this.fourBarSourceNormals.set(mesh, sourceNormal)
        }
        const normalToRoot = new THREE.Matrix4().extractRotation(localToRoot)
        const rootToNormal = normalToRoot.clone().invert()
        const outN = normal.array as Float32Array
        for (let i = 0; i < normal.count; i += 1) {
          v.set(sourceNormal[i * 3], sourceNormal[i * 3 + 1], sourceNormal[i * 3 + 2])
          v.applyMatrix4(normalToRoot)
          const moved = applyLinkTransformNormal([v.x, v.y, v.z], transform)
          v.set(moved[0], moved[1], moved[2])
          v.applyMatrix4(rootToNormal)
          v.normalize()
          outN[i * 3] = v.x
          outN[i * 3 + 1] = v.y
          outN[i * 3 + 2] = v.z
        }
        normal.needsUpdate = true
      }
      this.fourBarLinks.set(link.node, {
        node,
        pivot: link.pivot,
        tip: link.tip,
        sourcePivot: link.sourcePivot,
        sourceTip: link.sourceTip,
      })
    }
    this.root.updateMatrixWorld(true)
  }

  /**
   * 运动学初始化：编译约束图、自由度校核、360° 可解性预扫，并按建模位姿摆好机构。
   *
   * 失败不静默：缺节点、点引用写错、预扫无解都会抛异常让上层显示可读原因。
   */
  private setupKinematics(): void {
    const spec = this.manifest?.kinematics
    if (!spec) return
    const build = this.buildKinematics()
    if (!build) return

    const solver = new MechanismSolver(spec, build)
    const dof = solver.dof()

    // 自由度只做提示，不抛错：过约束（dof < 0）是正常建模；
    // dof > 0 说明少约束，机构会乱飘，但有些教学模型故意保留冗余/欠约束。
    if (dof.dof > 0) {
      this.emit(
        `机构自由度 ${dof.dof}（约束不足：${dof.unknowns} 个未知量 / ${dof.equations} 个方程）：`
        + '运动可能不唯一，请检查 kinematics.constraints',
        'warn',
      )
    }

    const bad = solver.scan()
    if (bad) {
      throw new Error(
        `机构 360° 预扫在 ${bad.angleDeg}°（第 ${bad.index} 个采样）失败：${bad.message}`,
      )
    }

    // 预扫通过后才挂到查看器：失败时不应留下一个半可用的求解器
    this.kinematics = spec
    this.kinematicsBuild = build
    this.kinematicsSolver = solver
    this.applyPose(solver.restPose())
    this.recordJointLocals()
    this.expandFitForMotion(solver)
  }

  /**
   * 把取景范围扩到「机构整周扫过的区域」。
   *
   * 装配姿态的包围盒只覆盖一个相位：双曲柄的曲柄长 100 mm、机架只有 45 mm，
   * 转到下方时曲柄会甩到装配包围盒外近 80 mm，播放时零件直接跑出画面
   * （实测正视视角下模型被画布下沿截断）。GLB 与参数化机构走同一条路径。
   *
   * 做法：每 15° 解一次位姿、把根节点包围盒并起来，再把结果并进 ``fitBox`` 与
   * ``fitSamples``（取景只关心极值，追加 8 个角点即可），最后重算相机。
   * 24 次求解 × 4 个零件，加载期一次，实测 < 10 ms。
   */
  private expandFitForMotion(solver: MechanismSolver): void {
    if (!this.root || !solver.hasAngleDriver) return
    const swept = new THREE.Box3()
    const tmp = new THREE.Box3()
    for (let angle = 0; angle < 360; angle += 15) {
      let pose: KinematicPose
      try {
        pose = solver.solveAt((angle * Math.PI) / 180)
      } catch {
        continue
      }
      this.applyPose(pose)
      tmp.setFromObject(this.root)
      if (!tmp.isEmpty()) swept.union(tmp)
    }
    this.applyPose(solver.restPose())
    if (swept.isEmpty()) return

    const scale = this.root.scale.x || 1
    const extra: number[] = []
    for (const x of [swept.min.x, swept.max.x]) {
      for (const y of [swept.min.y, swept.max.y]) {
        for (const z of [swept.min.z, swept.max.z]) {
          extra.push(x / scale, y / scale, z / scale)
        }
      }
    }
    const merged = new Float32Array((this.fitSamples?.length ?? 0) + extra.length)
    if (this.fitSamples) merged.set(this.fitSamples, 0)
    merged.set(extra, this.fitSamples?.length ?? 0)
    this.fitSamples = merged
    this.fitBox.union(swept)

    // 重算取景与「复位」目标
    this.modelCenter.copy(this.fitBox.getCenter(new THREE.Vector3()))
    this.fitDistance = this.fitForPoints(
      this.presetDirection('iso'), this.root.scale.x, this.modelCenter,
    ).distance
    this.setView('iso', false)
    this.homeCameraPosition.copy(this.camera.position)
    this.homeCameraTarget.copy(this.controls.target)
  }

  /**
   * 记录各关节在构件局部坐标系里的位置（场景单位）。
   *
   * 建模位姿下没有旋转，故 ``jointLocal = pointScene − home``。有了它就能在任意
   * 时刻反算关节的世界坐标：``world = node.matrixWorld · jointLocal``——用于浏览器端
   * 核对两构件同名铰点是否重合。注意这不是运动学的输入：求解器直接读 manifest.points。
   */
  private recordJointLocals(): void {
    const spec = this.kinematics
    const build = this.kinematicsBuild
    if (!spec || !build || !this.root) return
    this.root.updateMatrixWorld(true)
    this.jointLocals.clear()
    for (const body of spec.bodies) {
      const node = this.kinematicsNodes.get(body.id)
      const raw = spec.points[body.id]
      if (!node || !raw) continue
      const map = new Map<string, THREE.Vector3>()
      for (const [key, p] of Object.entries(raw)) {
        const world = this.root.localToWorld(
          new THREE.Vector3(p[0] * build.scale, p[1] * build.scale, (p[2] ?? 0) * build.scale),
        )
        // 用建模位姿的逆矩阵，而不是当前播放位姿的逆矩阵：关节局部坐标
        // 必须在 home 姿态下固定，否则带旋转的节点会随驱动角漂移。
        const homeMatrix = build.homeWorldMatrix?.get(body.id)
        const local = homeMatrix
          ? world.applyMatrix4(homeMatrix.clone().invert())
          : node.worldToLocal(world)
        map.set(key, local)
      }
      if (map.size) this.jointLocals.set(body.node, map)
    }
  }

  /** 把根坐标系的目标位姿写到节点父空间（穿过 GLB 包装 group / 父级缩放）。 */
  private writeRootPose(
    bodyId: string,
    node: THREE.Object3D,
    target: THREE.Vector3,
    rotation: number,
  ): void {
    const root = this.root
    if (!root) return
    const world = root.localToWorld(target.clone())
    const local = node.parent ? node.parent.worldToLocal(world) : world
    node.position.copy(local)

    // dθ 是相对建模位姿的增量：世界姿态 = Rz(dθ) · homeWorldQuat。
    // 不能直接 node.rotation.set(0,0,dθ)，否则带建模旋转的 GLB 会被清零。
    const homeQuat = this.kinematicsBuild?.homeQuaternion?.get(bodyId)
    if (homeQuat) {
      const homeWorldQuat = (node.parent?.getWorldQuaternion(new THREE.Quaternion())
        ?? new THREE.Quaternion()).multiply(homeQuat)
      const targetWorldQuat = new THREE.Quaternion()
        .setFromAxisAngle(new THREE.Vector3(0, 0, 1), rotation)
        .multiply(homeWorldQuat)
      const parentWorldQuat = node.parent
        ? node.parent.getWorldQuaternion(new THREE.Quaternion())
        : new THREE.Quaternion()
      node.quaternion.copy(parentWorldQuat.invert().multiply(targetWorldQuat))
    } else {
      // 兼容外部直接构造的 MechanismBuild（只给 home/scale 的测试代码）。
      node.rotation.set(0, 0, Math.atan2(Math.sin(rotation), Math.cos(rotation)))
    }
  }

  /**
   * 各构件关节的当前世界坐标（诊断/验收用）。
   *
   * 返回 ``{ 节点名: { A: [x,y,z], ... }, ... }``；没有运动学的资产返回 {}。
   *
   * 用 ``applyMatrix4(node.matrixWorld)`` 而不是 ``quaternion + position``：后者
   * 会漏掉父级缩放与嵌套变换，铰点读数会系统性偏大。
   *
   * **这个接口验证的是「节点变换被正确写进场景图」**（例如爆炸偏移有没有污染
   * position、父级缩放有没有跟上），它**不能**独立验证运动学解是否正确——它与
   * 求解器的点定义共用同一套局部偏移，代数上会恒返回求解器的目标。要核对运动学，
   * 请用与求解器无关的几何基准（例如比对两个构件上同名铰点的 mesh 世界坐标）。
   */
  jointWorldPositions(): Record<string, Record<string, [number, number, number]>> {
    if (!this.root || !this.jointLocals.size) return {}
    const out: Record<string, Record<string, [number, number, number]>> = {}
    for (const [id, joints] of this.jointLocals) {
      const node = this.root.getObjectByName(id)
      if (!node) continue
      const map: Record<string, [number, number, number]> = {}
      for (const [key, local] of joints) {
        const world = local.clone().applyMatrix4(node.matrixWorld)
        map[key] = [world.x, world.y, world.z]
      }
      out[id] = map
    }
    return out
  }

  /**
   * 把求解出的位姿写到节点上。
   *
   * 求解器输出的是根坐标系里的节点 position（home + 增量）和绕 Z 的 dθ；
   * 这里只做坐标系换算。旧实现还要用「目标 − R·(关节偏移)」反算节点位置，
   * 是因为它直接解关节坐标；增量式未知量已经把关节偏移吸收进 p(q) 了。
   */
  private applyPose(pose: KinematicPose): void {
    if (!this.root) return
    this.root.updateMatrixWorld(true)
    for (const [bodyId, pos] of pose.position) {
      const node = this.kinematicsNodes.get(bodyId)
      if (!node) throw new Error(`运动学找不到构件「${bodyId}」对应的节点`)
      this.writeRootPose(bodyId, node, pos, pose.rotation.get(bodyId) ?? 0)
      // 记下纯净位姿供 applyPositions 做爆炸基准（见 kinematicPositions 注释）
      this.kinematicPositions.set(node.name, node.position.clone())
    }
    this.root.updateMatrixWorld(true)
  }

  /** 当前驱动角（度，归一化到 0..360）；没有角度驱动返回 null */
  driverAngleDeg(): number | null {
    return this.kinematicsSolver?.driverAngleDeg() ?? null
  }

  // ------------------------------------------------------------------
  // 虚拟实验运行时接口（不重建场景 / 不重新加载 GLB）
  // ------------------------------------------------------------------

  /** 当前运动学系统是否就绪，以及毫米→场景单位换算系数。 */
  experimentKinematicsInfo(): { ready: boolean; scale: number | null; error: string | null } {
    return {
      ready: Boolean(this.kinematicsSolver && this.kinematicsBuild),
      scale: this.kinematicsBuild?.scale ?? null,
      error: this.kinematicsError,
    }
  }

  /** 将求解器复位到建模位姿（驱动角 0）。 */
  resetExperimentKinematics(): boolean {
    const solver = this.kinematicsSolver
    if (!solver) return false
    try {
      solver.reset()
      this.applyPose(solver.restPose())
      this.kinematicsError = null
      return true
    } catch (error) {
      this.kinematicsError = (error as Error).message
      this.emit(`机构复位失败：${this.kinematicsError}`, 'error')
      return false
    }
  }

  /** 直接求解指定驱动角（度）并写回节点位姿，保持热启动分支连续。 */
  solveExperimentAngle(angleDeg: number): boolean {
    const solver = this.kinematicsSolver
    if (!solver) return false
    if (!Number.isFinite(angleDeg)) return false
    try {
      const pose = solver.solveAt((angleDeg * Math.PI) / 180)
      this.applyPose(pose)
      this.kinematicsError = null
      return true
    } catch (error) {
      this.kinematicsError = (error as Error).message
      this.emit(`机构求解失败：${this.kinematicsError}`, 'error')
      return false
    }
  }

  /**
   * 一次性完整周期采样：用**独立的求解器实例**逐点求解，不干扰实时播放的
   * 热启动状态；每一点都来自约束图真实求解，失败立即停止并返回失败角度，
   * 不插值、不虚构。
   */
  sampleExperimentKinematics(anglesDeg: number[]): {
    ok: boolean
    error?: string
    failedIndex?: number
    failedAngleDeg?: number
    samples: Array<{
      angleDeg: number
      points: Record<string, [number, number, number]>
      rotations: Record<string, number>
    }>
  } {
    const spec = this.kinematics
    const build = this.kinematicsBuild
    const samples: Array<{
      angleDeg: number
      points: Record<string, [number, number, number]>
      rotations: Record<string, number>
    }> = []
    if (!spec || !build) {
      return { ok: false, error: '机构运动学求解器未就绪', samples }
    }
    let solver: MechanismSolver
    try {
      solver = new MechanismSolver(spec, build)
      solver.reset()
    } catch (error) {
      return { ok: false, error: (error as Error).message, samples }
    }
    const scale = build.scale
    const pointMap = spec.points ?? {}
    for (let index = 0; index < anglesDeg.length; index += 1) {
      const angleDeg = anglesDeg[index]
      try {
        solver.solveAt((angleDeg * Math.PI) / 180)
      } catch (error) {
        return {
          ok: false,
          error: (error as Error).message,
          failedIndex: index,
          failedAngleDeg: angleDeg,
          samples,
        }
      }
      const points: Record<string, [number, number, number]> = {}
      for (const [bodyId, named] of Object.entries(pointMap)) {
        if (!named || typeof named !== 'object') continue
        for (const name of Object.keys(named)) {
          const world = solver.pointWorld(bodyId, name)
          points[`${bodyId}.${name}`] = [world.x / scale, world.y / scale, world.z / scale]
        }
      }
      const rotations: Record<string, number> = {}
      for (const body of spec.bodies) rotations[body.id] = solver.bodyRotationDeg(body.id) ?? 0
      samples.push({ angleDeg, points, rotations })
    }
    return { ok: true, samples }
  }

  /** 实时读取当前求解位姿（各运动学点 mm 与构件转角 deg），供数据面板读取。 */
  liveExperimentKinematics():
    | {
        ok: boolean
        points: Record<string, [number, number, number]>
        rotations: Record<string, number>
        error: string | null
      }
    | null {
    const spec = this.kinematics
    const build = this.kinematicsBuild
    const solver = this.kinematicsSolver
    if (!spec || !build || !solver) return null
    const scale = build.scale
    const points: Record<string, [number, number, number]> = {}
    for (const [bodyId, named] of Object.entries(spec.points ?? {})) {
      if (!named || typeof named !== 'object') continue
      for (const name of Object.keys(named)) {
        const world = solver.pointWorld(bodyId, name)
        points[`${bodyId}.${name}`] = [world.x / scale, world.y / scale, world.z / scale]
      }
    }
    const rotations: Record<string, number> = {}
    for (const body of spec.bodies) rotations[body.id] = solver.bodyRotationDeg(body.id) ?? 0
    return { ok: !this.kinematicsError, points, rotations, error: this.kinematicsError }
  }

  /** 按仿真时间更新声明式 motions 节点（实验运行时按真实 deltaTime 推进后调用）。 */
  setExperimentMotionTime(seconds: number): void {
    if (!Number.isFinite(seconds)) return
    this.motionTime = seconds
    if (!this.kinematicsSolver) this.applyMotions()
  }

  /**
   * 当前驱动角（弧度，不取模）。
   *
   * 不取模是热启动的需要：整圈播放到 360° 时若把角度折回 0，求解器要一步跨过
   * −2π，虽然物理位姿相同，但 dθ 会跳到另一个 2π 等价根；保持累加角度让 Newton
   * 始终从上一帧附近出发。显示层（driverAngleDeg）再归一化到 0..360。
   */
  private driverAngleRad(): number | null {
    // 角度换算只放在求解器里（``MechanismSolver.angleAt``），这里不再重算一遍——
    // 曾经两处各写一份 ωt，一处改了另一处没改就会静默错位。
    return this.kinematicsSolver?.angleAt(this.motionTime) ?? null
  }

  private resetLoadState(): void {
    this.fourBarLinks.clear()
    this.fourBarSourcePositions = new WeakMap()
    this.fourBarSourceNormals = new WeakMap()
    this.sourceTransforms.clear()
    this.explodeTarget = 0
    this.explodeCurrent = 0
    this.playing = false
    this.motionTime = 0
    this.motionSpeed = 1
    this.assembled = 0
    this.primitiveBuild = null
    this.kinematicsNodes.clear()
    this.kinematics = null
    this.kinematicsSolver = null
    this.kinematicsBuild = null
    this.kinematicPositions.clear()
    this.jointLocals.clear()
    this.kinematicsError = null
    this.applyExplodeConfig()
  }

  /**
   * 统一表面材质为金属。
   *
   * 背景：源 GLB 来自不同 CAD 导出，材质五花八门——SolidWorks 的 STL 派生件带
   * PBR 贴图色、IGES 派生的带每个零件一种灰、还有的只有 POSITION 没法线。
   * 学生在一门课里翻不同机构时，观感是"几个不同软件做的东西拼在一起"。
   *
   * 做法：只改 **MeshStandardMaterial 的 PBR 参数**（metalness/roughness/color），
   * 不动拓扑、不换 Material 类型、不动贴图引用——这样高亮（靠 emissive）与
   * dispose 逻辑都原样工作。gltf 侧若给了贴图（map/normalMap），保留贴图只改参数，
   * 否则纯色金属。
   */
  private unifyMaterials(): void {
    if (!this.root) return
    this.modelMaterials = []
    const originals = new Set<THREE.Material>()
    const droppedTextures = new Set<THREE.Texture>()
    // 不变量：**每个 mesh 独占自己的材质实例**。
    //
    // 高亮是写 ``material.emissive``，只要有两个网格共用材质，点一个零件就会连带点亮另一个；
    // 而 GLB 完全可能让多个 primitive 共用一个 material（本库实测：无材质表时 GLTFLoader
    // 会给所有 primitive 复用同一个 DefaultMaterial；从 CAD 导出的圆锥齿轮也有两件
    // 共用一个 index）。所以这里不判断"是否共享"，一律 clone —— 建立不变量比逐例判断可靠。
    this.root.traverse((child) => {
      const mesh = child as THREE.Mesh
      if (!mesh.isMesh || !mesh.material) return
      const list = Array.isArray(mesh.material) ? mesh.material : [mesh.material]
      // 几何没有 uv 时贴图采样点恒为 (0,0)：GLB 若"声明了 baseColorTexture 却没写 TEXCOORD_0"
      // （本库实测：曲柄摇杆机构 6 张贴图、4 个 primitive 全无 uv），采样到的是那一颗黑色texel，
      // 整个模型渲染成纯黑。这类贴图必须丢掉，按无贴图走统一金属色。
      const hasUv = Boolean(mesh.geometry.getAttribute('uv'))
      const owned = list.map((material) => {
        originals.add(material)
        const standard = material.clone() as THREE.MeshStandardMaterial
        if (!standard.isMeshStandardMaterial) return standard
        // 有环境贴图后 0.72 / 0.3 更接近"机加工铝件"：金属度太高会把暗部压死，
        // 粗糙度太低则只剩一个刺眼高光点。
        standard.metalness = 0.72
        standard.roughness = 0.3
        if (!hasUv) {
          // 无 UV 时所有贴图采样都会落到同一颗 texel；把这些贴图槽清空，
          // 并把“只被这个原始材质引用”的贴图记下来，换完材质后统一释放。
          const slots = [
            'map', 'normalMap', 'metalnessMap', 'roughnessMap', 'aoMap',
            'emissiveMap', 'alphaMap', 'bumpMap', 'displacementMap', 'lightMap',
            'specularMap',
          ] as const
          for (const slot of slots) {
            const texture = (standard as unknown as Record<string, THREE.Texture | null>)[slot]
            if (texture && texture.isTexture) droppedTextures.add(texture)
            ;(standard as unknown as Record<string, THREE.Texture | null>)[slot] = null
          }
        }
        // 只对"没有可用贴图"的材质统一色调：有贴图的保留原贴图（那是真实表面信息）
        if (!standard.map && !standard.normalMap) {
          standard.color.setHex(UNIFIED_METAL_COLOR)
        }
        // 剖切：三个平面常驻，停用时靠 constant 推到模型外（见 clipPlanes 注释）
        standard.clippingPlanes = this.clipPlanes
        standard.needsUpdate = true
        this.modelMaterials.push(standard)
        return standard
      })
      mesh.material = Array.isArray(mesh.material) ? owned : owned[0]
    })
    // 原始材质已从场景替换掉：释放它们本身；贴图只在没有任何新材质仍引用时释放。
    const usedTextures = new Set<THREE.Texture>()
    this.root.traverse((child) => {
      const mesh = child as THREE.Mesh
      if (!mesh.isMesh || !mesh.material) return
      const materials = Array.isArray(mesh.material) ? mesh.material : [mesh.material]
      for (const material of materials) {
        for (const value of Object.values(material as unknown as Record<string, unknown>)) {
          if (value && typeof value === 'object' && 'isTexture' in value) {
            usedTextures.add(value as THREE.Texture)
          }
        }
      }
    })
    for (const texture of droppedTextures) {
      if (!usedTextures.has(texture)) texture.dispose()
    }
    for (const material of originals) material.dispose()
  }

  private adoptRoot(object: THREE.Object3D): void {
    this.root = object
    object.scale.setScalar(1)
    this.scene.add(object)
    object.updateMatrixWorld(true)
    // 记录所有带名字节点的初始 TRS（当前 adoptRoot 是在任何运动学写回前调用）
    this.sourceTransforms.clear()
    object.traverse((child) => {
      if (child.name) {
        this.sourceTransforms.set(child, {
          position: child.position.clone(),
          quaternion: child.quaternion.clone(),
        })
      }
    })

    this.unifyMaterials()
    this.collectUnits()
    this.collectMotions()
    this.buildAssemblyQueue()
    // 基准面与剖切都按包围盒定位；换资产时剖切状态归零，避免上一件的偏移套到新件上
    this.modelBox.setFromObject(object)
    this.sectionAxis = null
    this.sectionOffset = 0.5
    this.sectionFlip = false
    this.layoutDatumPlanes()
    this.applySection()
    this.frameObject()
    this.setView('iso', false)
    // 记录首次取景，作为「复位」的目标（OrbitControls.reset 只回构造时的位置，不适用）
    this.homeCameraPosition.copy(this.camera.position)
    this.homeCameraTarget.copy(this.controls.target)
    this.emit(
      this.units.size ? `已加载模型：${this.units.size} 个零件` : '模型已加载（未识别到零件节点）',
      'info',
    )
  }

  private async fetchModel(path: string): Promise<ArrayBuffer> {
    // Authorization 只发给同源请求：
    // - blob:/data: 是本地预览，带了反而被拒；
    // - manifest 允许外部 https:// 地址，绝不能把本站 JWT 发给第三方域。
    const local = /^(blob:|data:)/i.test(path)
    const sameOrigin = local || new URL(path, window.location.href).origin === window.location.origin
    const token = local || !sameOrigin ? null : localStorage.getItem('mechmind_token')
    const response = await fetch(path, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    })
    if (!response.ok) throw new Error(`HTTP ${response.status} ${response.statusText}`.trim())
    return await response.arrayBuffer()
  }

  private async parseGlb(buffer: ArrayBuffer): Promise<THREE.Object3D> {
    // 动态 import：GLTFLoader 只在真正加载模型时才进主线程代码路径
    const { GLTFLoader } = await import('three/examples/jsm/loaders/GLTFLoader.js')
    const loader = new GLTFLoader()
    return await new Promise<THREE.Object3D>((resolve, reject) => {
      loader.parse(
        buffer,
        '',
        (gltf) => resolve(gltf.scene),
        (error) => reject(new Error(`GLB 解析失败：${String(error?.message ?? error)}`)),
      )
    })
  }

  // ------------------------------------------------------------------
  // 节点 / 清单
  // ------------------------------------------------------------------

  /** 是否属于"零件"（子树里有网格；空 group / 坐标轴 / 辅助体剔除）。 */
  private isPartNode(node: THREE.Object3D): boolean {
    let meshes = 0
    node.traverse((child) => {
      if ((child as THREE.Mesh).isMesh) meshes += 1
    })
    if (meshes === 0) return false
    // 名字就是坐标轴/网格，且只挂了一个网格：当辅助体过滤，不进零件清单
    if (HELPER_NAME.test(node.name) && meshes === 1 && node.children.every((c) => !c.children.length)) {
      return false
    }
    return true
  }

  /**
   * 零件清单：**只列顶层零件，且与爆炸 / 高亮用同一套单位**。
   *
   * 统一解析路径很重要——清单、爆炸、点击高亮三者必须认同一批节点，
   * 否则会出现「清单里有、点不到」或「只炸开一半」。GLB 与参数化资产都走
   * ``collectUnits``（见该方法的注释），所以这里不区分来源。
   *
   * 返回的就是场景节点名；中文名由界面用 manifest 的 label 查表显示，
   * 这里不重复携带（否则两边不一致时该听谁的会成为隐患）。
   */
  partList(): string[] {
    if (!this.root) return []
    return this.unitList.map((unit) => unit.name)
  }

  /** GLB 里所有带 mesh 的节点名：编辑器下拉用，不受 manifest.nodes 限制。 */
  allNodeNames(): string[] {
    if (!this.root) return []
    const names = new Set<string>()
    this.root.traverse((object) => {
      const mesh = object as THREE.Mesh
      if (mesh.isMesh && mesh.name && !HELPER_NAME.test(mesh.name)) names.add(mesh.name)
    })
    return [...names]
  }

  /**
   * 爆炸单位：
   * 1. manifest.nodes 里点名且真实存在的节点（推荐，精确到零件）；
   * 2. 否则取根节点下"去掉单子节点包装"后的直接子节点。
   */
  private collectUnits(): void {
    this.units.clear()
    this.unitList = []
    if (!this.root) return

    const declared = Object.keys(this.manifest?.nodes ?? {})
    const groups: THREE.Object3D[] = []
    const missing: string[] = []

    if (declared.length) {
      for (const name of declared) {
        const node = this.root.getObjectByName(name)
        if (node) groups.push(node)
        else missing.push(name)
      }
    }
    if (missing.length) {
      // 合并成一条：一个 manifest 写错会有十几个警告，逐条弹 toast 会盖住画面
      this.emit(`manifest.nodes 里 ${missing.length} 个节点在 GLB 中不存在：${missing.slice(0, 5).join('、')}${missing.length > 5 ? ' 等' : ''}`, 'warn')
    }

    if (!groups.length) {
      let current: THREE.Object3D = this.root
      // 导出器常有一层无意义包装，逐层下探到真正有多个子节点的位置
      while (current.children.length === 1) current = current.children[0]
      for (const child of current.children) {
        if (this.isPartNode(child)) groups.push(child)
      }
      if (!groups.length && this.isPartNode(current)) groups.push(current)
    }

    const box = new THREE.Box3().setFromObject(this.root)
    const modelCenter = box.getCenter(new THREE.Vector3())
    const maxDim = Math.max(...box.getSize(new THREE.Vector3()).toArray()) || 1
    const familyAxis = this.explodeAxis

    const centers = groups.map((node) => {
      const nodeBox = new THREE.Box3().setFromObject(node)
      return nodeBox.isEmpty()
        ? node.getWorldPosition(new THREE.Vector3())
        : nodeBox.getCenter(new THREE.Vector3())
    })

    // 分组：同一组的零件在树里同父级、爆炸时同方向同距离，作为一个装配单元移动。
    const groupOf = new Map<string, string>()
    const memberCenters = new Map<string, THREE.Vector3[]>()
    for (const [groupName, members] of Object.entries(this.manifest?.groups ?? {})) {
      for (const member of members) {
        groupOf.set(member, groupName)
        const index = groups.findIndex((node) => node.name === member)
        if (index >= 0) {
          const list = memberCenters.get(groupName) ?? []
          list.push(centers[index])
          memberCenters.set(groupName, list)
        }
      }
    }
    const groupCenters = new Map<string, THREE.Vector3>()
    for (const [groupName, list] of memberCenters) {
      const sum = list.reduce((acc, item) => acc.add(item), new THREE.Vector3())
      groupCenters.set(groupName, sum.multiplyScalar(1 / list.length))
    }
    const unitKey = (name: string) => this.resolveUnitKey(name, groupOf)
    const unitCenters = new Map<string, THREE.Vector3>()
    groups.forEach((node, index) => {
      const key = unitKey(node.name)
      if (!unitCenters.has(key)) {
        unitCenters.set(key, groupOf.get(node.name) ? groupCenters.get(groupOf.get(node.name)!)! : centers[index])
      }
    })

    // 轴向爆炸：按装配单元中心在轴上的投影排名，沿轴"层层排开"。
    // 只用正负号会出现"共面装配体全都往同一边飞、互相重叠"的问题（实测复现），
    // 排名法对同轴叠放与共面排布都成立；同组零件共用一个排名。
    const axisRanks = new Map<string, number>()
    if (this.explodeMode === 'axis' && unitCenters.size > 1) {
      const axis = new THREE.Vector3(...familyAxis)
      const order = [...unitCenters.entries()]
        .map(([key, center]) => ({ key, projection: center.dot(axis) }))
        .sort((a, b) => a.projection - b.projection)
      order.forEach((item, rank) => axisRanks.set(item.key, rank))
    }

    const missingDirection: string[] = []
    groups.forEach((node, index) => {
      const groupName = groupOf.get(node.name)
      const center = groupName ? groupCenters.get(groupName)! : centers[index]
      const radial = center.clone().sub(modelCenter)
      let direction: THREE.Vector3
      let distance = maxDim * this.explodeDistanceRatio
      let pinned = false

      if (this.explodeMode === 'custom') {
        const custom = this.explodeCustom[groupName ?? node.name] ?? this.explodeCustom[node.name]
        if (custom) {
          direction = new THREE.Vector3(...custom.direction)
          if (isZero(direction)) {
            // 显式给 0,0,0 = 这个零件不参与爆炸（箱体/底板常这么配）
            pinned = true
            direction = radial.clone()
            distance = 0
          }
          if (custom.distance != null) distance = maxDim * custom.distance
        } else {
          direction = radial.clone()
          missingDirection.push(node.name)
        }
      } else if (this.explodeMode === 'axis' && axisRanks.size > 1) {
        // rank 归一化到 [-0.5, 0.5]：符号决定方向，绝对值决定距离。
        // 下限 0.55 保证"共面装配体"（轴向投影几乎相同）也能明显排开，
        // 否则中间几件的 rank≈0，看起来像没爆炸。
        const rank = axisRanks.get(unitKey(node.name)) ?? 0
        const normalized = rank / (axisRanks.size - 1) - 0.5
        const magnitude = 0.55 + 1.1 * Math.abs(normalized) * 2
        direction = new THREE.Vector3(...familyAxis).multiplyScalar(normalized >= 0 ? 1 : -1)
        distance = maxDim * this.explodeDistanceRatio * magnitude
      } else if (this.explodeMode === 'axis') {
        direction = new THREE.Vector3(...familyAxis)
      } else {
        direction = radial.clone()
      }

      if (!pinned && (isZero(direction) || distance <= 0)) {
        // 只有一个零件 / 正好在中心：沿装配长轴推出，避免原地不动
        direction.set(...familyAxis).multiplyScalar(index % 2 === 0 ? 1 : -1)
        distance = maxDim * this.explodeDistanceRatio
      }
      direction.normalize()

      const home = node.position.clone()
      this.units.set(node.name, {
        node,
        name: node.name,
        home,
        homeBox: new THREE.Box3().setFromObject(node),
        directionWorld: direction,
        distance,
        factor: 0,
        assembledDone: false,
        explodeOffset: new THREE.Vector3(),
        tween: null,
      })
    })
    if (missingDirection.length) {
      this.emit(
        `custom 爆炸模式缺少 ${missingDirection.length} 个零件的方向，已按径向处理：${missingDirection.slice(0, 4).join('、')}${missingDirection.length > 4 ? ' 等' : ''}`,
        'warn',
      )
    }
    this.unitList = [...this.units.values()]
    const groupNames = new Set(groupOf.values())
    for (const name of Object.keys(this.manifest?.explode?.nodes ?? {})) {
      if (!this.units.has(name) && !groupNames.has(name)) {
        this.emit(`爆炸方向里的「${name}」对不上任何零件或组`, 'warn')
      }
    }
    if (this.explodeMode === 'stack') {
      this.layoutStackExplosion(groupOf, modelCenter, maxDim)
    }
  }

  /**
   * 分层爆炸：按从外到内的顺序，把每个装配单元沿指定轴依次排开。
   * 层间距按该单元在轴上的真实投影宽度计算，因此不会互相穿模；secondary
   * 方向只做左右错位，不参与防重叠判定。
   */
  /** 统一解析爆炸/装配单元键：组名本身和组成员都归到同一个组键。 */
  private resolveUnitKey(name: string, groupOf: Map<string, string>): string {
    const groupName = groupOf.get(name)
    if (groupName) return `group:${groupName}`
    // order/assembly_steps 里写的是组名本身（如「钢球组」），不是组成员
    for (const candidate of new Set(groupOf.values())) {
      if (candidate === name) return `group:${candidate}`
    }
    return `node:${name}`
  }

  private layoutStackExplosion(
    groupOf: Map<string, string>,
    modelCenter: THREE.Vector3,
    maxDim: number,
  ): void {
    const keyOf = (name: string) => this.resolveUnitKey(name, groupOf)
    const boxes = new Map<string, THREE.Box3>()
    const members = new Map<string, string[]>()
    for (const unit of this.unitList) {
      const key = keyOf(unit.name)
      const box = boxes.get(key) ?? new THREE.Box3()
      box.union(unit.homeBox)
      boxes.set(key, box)
      const list = members.get(key) ?? []
      list.push(unit.name)
      members.set(key, list)
    }

    const requested = this.explodeOrder.length
      ? this.explodeOrder
      : [...(this.manifest?.assembly_steps ?? [])].reverse()
    const orderedKeys: string[] = []
    for (const name of requested) {
      const key = keyOf(name)
      if (boxes.has(key)) {
        if (!orderedKeys.includes(key)) orderedKeys.push(key)
      } else {
        this.emit(`爆炸顺序里的「${name}」对不上任何零件或组`, 'warn')
      }
    }
    for (const key of boxes.keys()) {
      if (!orderedKeys.includes(key)) orderedKeys.push(key)
    }

    const axis = new THREE.Vector3(...this.explodeAxis).normalize()
    const gap = maxDim * this.explodeGapRatio
    const widths = new Map<string, number>()
    let total = 0
    for (const key of orderedKeys) {
      const size = boxes.get(key)!.getSize(new THREE.Vector3())
      const width =
        Math.abs(axis.x) * size.x + Math.abs(axis.y) * size.y + Math.abs(axis.z) * size.z
      widths.set(key, width)
      total += width + gap
    }
    if (orderedKeys.length) total -= gap
    let cursor = modelCenter.dot(axis) - total / 2
    const stagger = new THREE.Vector3(...this.explodeStagger)
    orderedKeys.forEach((key, index) => {
      const box = boxes.get(key)!
      const width = widths.get(key)!
      const desiredCenter = cursor + width / 2
      const currentCenter = box.getCenter(new THREE.Vector3()).dot(axis)
      const offset = axis
        .clone()
        .multiplyScalar(desiredCenter - currentCenter)
        .addScaledVector(stagger, (index - (orderedKeys.length - 1) / 2) * this.explodeStaggerStepRatio * maxDim)
      const distance = offset.length()
      const direction = distance > 1e-9 ? offset.clone().normalize() : axis.clone()
      for (const name of members.get(key) ?? []) {
        const unit = this.units.get(name)
        if (!unit) continue
        unit.directionWorld.copy(direction)
        unit.distance = distance
      }
      cursor += width + gap
    })
  }

  private applyExplodeConfig(): void {
    const explode = this.manifest?.explode
    this.explodeMode = explode?.mode ?? 'radial'
    this.explodeDistanceRatio = explode?.distance ?? DEFAULT_EXPLODE_DISTANCE
    this.explodeAxis = explode?.direction ? axisVector(explode.direction, [0, 1, 0]) : [0, 1, 0]
    this.explodeCustom = explode?.nodes ?? {}
    this.explodeOrder = explode?.order ?? []
    this.explodeGapRatio = explode?.gap ?? 0.08
    this.explodeStagger = explode?.stagger ?? [0, 0, 0]
    this.explodeStaggerStepRatio = explode?.staggerStep ?? 0
  }

  /** 装配步骤：manifest 顺序 → 只保留能对上爆炸单位的。 */
  private buildAssemblyQueue(): void {
    const steps = this.manifest?.assembly_steps ?? []
    const groups = this.manifest?.groups ?? {}
    this.assemblyQueue = []
    for (const step of steps) {
      const grouped = (groups[step] ?? []).filter((name) => this.units.has(name))
      if (grouped.length) {
        this.assemblyQueue.push({ label: step, names: grouped })
        continue
      }
      if (this.units.has(step)) {
        this.assemblyQueue.push({ label: this.manifest?.nodes?.[step]?.label || step, names: [step] })
        continue
      }
      // 步骤可能指向一个 GLB 父节点：回退时收集它下面的全部爆炸单位，
      // 不能只取第一个，否则同一父节点下的其余零件不会归位。
      const node = this.root?.getObjectByName(step)
      if (!node) {
        this.emit(`未找到节点「${step}」（assembly_steps 声明）`, 'warn')
        continue
      }
      const mapped: string[] = []
      for (const unit of this.unitList) {
        let parent: THREE.Object3D | null = unit.node
        while (parent) {
          if (parent === node) {
            mapped.push(unit.name)
            break
          }
          parent = parent.parent
        }
      }
      if (mapped.length) this.assemblyQueue.push({ label: step, names: mapped })
      else this.emit(`装配步骤「${step}」对不上任何零件`, 'warn')
    }
    this.assembled = 0
    // 装配演示按组回位；步骤没覆盖的零件会一直停在爆炸位置，装载期就报出来。
    const covered = new Set(this.assemblyQueue.flatMap((item) => item.names))
    const uncovered =
      this.assemblyQueue.length === 0
        ? []
        : this.unitList.map((unit) => unit.name).filter((name) => !covered.has(name))
    if (uncovered.length) {
      this.emit(
        `assembly_steps 未覆盖 ${uncovered.length} 个零件（${uncovered.join('、')}），` +
          '它们不会在装配演示中归位',
        'warn',
      )
    }
  }

  // ------------------------------------------------------------------
  // 运动
  // ------------------------------------------------------------------

  private collectMotions(): void {
    this.motions = []
    this.pathMotions = []
    if (!this.root || !this.manifest) return
    this.root.updateMatrixWorld(true)

    const dims = this.manifest.dimensions_mm
    const unitScale = dims && dims.length ? 1 / Math.max(...dims) : (this.manifest.scale_to_unit ?? 1)
    for (const spec of this.manifest.motions) {
      if (spec.type === 'fixed') continue
      const node = this.root.getObjectByName(spec.node)
      if (!node) {
        this.emit(`未找到节点「${spec.node}」（motions 声明）`, 'warn')
        continue
      }
      if (spec.type === 'path') {
        if (!spec.path || spec.path.length < 3) {
          this.emit(`节点「${spec.node}」的路径动作缺少 path（至少 3 个点）`, 'warn')
          continue
        }
        const state = this.buildPathMotion(spec, node)
        if (state) this.pathMotions.push(state)
        continue
      }
      if (spec.type === 'translate' && (!spec.profile || spec.profile.length < 2)) {
        this.emit(`节点「${spec.node}」的平移动作缺少 profile（位移曲线）`, 'warn')
        continue
      }
      const axis = new THREE.Vector3(...axisVector(spec.axis ?? 'z', [0, 0, 1]))
      const rpm = (spec.rpm ?? 0) * (spec.scale ?? 1)
      const pivotLocal = isVec3(spec.origin) ? new THREE.Vector3(...spec.origin) : null

      let orbit: MotionState['orbit'] = null
      const orbitSpec = spec.orbit
      const carrierName = orbitSpec?.node ?? spec.parent
      if (carrierName) {
        const carrier = this.root.getObjectByName(carrierName)
        if (!carrier) {
          this.emit(`未找到节点「${carrierName}」（motions 公转载体）`, 'warn')
        } else if (!this.isDescendantOf(node, carrier)) {
          // 层级上没有父子关系：用载体世界矩阵的增量做补偿，零侵入 GLB 层级
          const carrierRpm =
            orbitSpec?.rpm ??
            this.manifest.motions.find((item) => item.node === carrierName)?.rpm ??
            0
          orbit = {
            carrier,
            carrierHomeInverse: carrier.matrixWorld.clone().invert(),
            center: orbitSpec?.center ? new THREE.Vector3(...orbitSpec.center) : null,
            axis: new THREE.Vector3(
              ...axisVector(orbitSpec?.axis ?? spec.axis ?? 'z', [0, 0, 1]),
            ),
            rpm: carrierRpm,
          }
        }
      }

      if (orbit?.center && !this.modelBox.clone().expandByScalar(0.25).containsPoint(orbit.center)) {
        this.emit(
          `节点「${spec.node}」的公转圆心 ${orbit.center.toArray().map((v) => v.toFixed(2)).join(',')} ` +
            '超出当前模型范围，可能对应旧版 GLB',
          'warn',
        )
      }
      const visualCenter = this.visualCenterWorld(node)
      this.motions.push({
        spec,
        node,
        homeQuaternion: node.quaternion.clone(),
        axis,
        pivotLocal,
        pivotOffset: new THREE.Vector3(),
        rpm,
        orbit,
        homeWorld: visualCenter.clone(),
        homeLocalCenter: node.parent
          ? node.parent.worldToLocal(visualCenter.clone())
          : visualCenter.clone(),
        homePosition: node.position.clone(),
        orbitOffset: new THREE.Vector3(),
        translateOffset: new THREE.Vector3(),
        profile: spec.type === 'translate' ? spec.profile ?? null : null,
        unitScale,
      })
    }
  }

  /** 估计闭环路径所在平面法线；路径退化时退回 Z。 */
  private pathPlaneNormal(path: THREE.Vector3[]): THREE.Vector3 {
    const a = path[0] ?? new THREE.Vector3()
    const b = path[1] ?? a
    const first = b.clone().sub(a)
    for (let i = 2; i < path.length; i += 1) {
      const second = path[i].clone().sub(a)
      const normal = new THREE.Vector3().crossVectors(first, second)
      if (normal.lengthSq() > 1e-12) return normal.normalize()
    }
    return new THREE.Vector3(0, 0, 1)
  }

  /** 把闭环路径动作拆成网格连通分量：链节、同步带齿都是同节点下的多个刚体。 */
  private buildPathMotion(spec: MotionSpec, node: THREE.Object3D): PathMotionState | null {
    const path = (spec.path ?? []).map((point) => new THREE.Vector3(...point))
    const cumulative = [0]
    for (let i = 0; i < path.length; i += 1) {
      cumulative.push(cumulative[i] + path[i].distanceTo(path[(i + 1) % path.length]))
    }
    const length = cumulative[cumulative.length - 1]
    if (!Number.isFinite(length) || length < 1e-6) {
      this.emit(`节点「${spec.node}」的路径长度为 0`, 'warn')
      return null
    }

    const planeNormal = this.pathPlaneNormal(path)
    const components: PathComponentState[] = []
    node.traverse((object) => {
      const mesh = object as THREE.Mesh
      if (!mesh.isMesh || !mesh.geometry?.attributes?.position) return
      mesh.frustumCulled = false
      // 同一个 BufferGeometry 可能被多个 mesh 共用（同步带 36+36 个齿）；
      // 路径动画会写顶点，必须让每个 mesh 拥有独立几何。
      mesh.geometry = mesh.geometry.clone()
      mesh.updateMatrixWorld(true)
      components.push(...this.splitPathComponents(mesh))
    })
    if (!components.length) {
      this.emit(`节点「${spec.node}」没有可用于路径动画的网格`, 'warn')
      return null
    }

    let worstDistance = 0
    for (const component of components) {
      const worldCenter = component.mesh.localToWorld(component.center.clone())
      const projected = this.projectOnPath(worldCenter, path, cumulative, length)
      worstDistance = Math.max(worstDistance, worldCenter.distanceTo(projected.position))
      component.s0 = projected.s
      component.worldToLocal = component.mesh.matrixWorld.clone().invert()
      component.path0Local = projected.position.clone().applyMatrix4(component.worldToLocal)
      component.tangent0Local = projected.tangent
        .clone()
        .transformDirection(component.worldToLocal)
        .normalize()
      component.planeNormalLocal = planeNormal
        .clone()
        .transformDirection(component.worldToLocal)
        .normalize()
    }
    const boxSize = this.modelBox.getSize(new THREE.Vector3())
    const tolerance = Math.max(Math.max(boxSize.x, boxSize.y, boxSize.z) * 0.12, 0.01)
    if (worstDistance > tolerance) {
      this.emit(
        `节点「${spec.node}」的 path 与当前 GLB 偏差 ${worstDistance.toFixed(3)}，` +
          '可能对应旧版模型，请重新生成路径',
        'warn',
      )
    }
    return {
      path,
      cumulative,
      length,
      components,
      speed: spec.speed ?? 0,
      direction: spec.direction ?? 1,
    }
  }

  /** 按共享顶点把 mesh 拆成连通分量；不改写原 geometry，只缓存每帧需要的原始坐标。 */
  private splitPathComponents(mesh: THREE.Mesh): PathComponentState[] {
    const geometry = mesh.geometry
    const position = geometry.attributes.position
    const normal = geometry.attributes.normal as THREE.BufferAttribute | THREE.InterleavedBufferAttribute | undefined
    const sourceIndex = geometry.index
      ? Array.from(geometry.index.array)
      : Array.from({ length: position.count }, (_, index) => index)
    if (sourceIndex.length < 3 || sourceIndex.length % 3 !== 0) return []

    // CAD 导出的 GLB 往往不焊接面壳：同一个链节/带齿的 11 个面各自有顶点副本。
    // 先按位置量化焊接，再按焊接后的索引做连通分量，才能把一个刚体当一个分量。
    const welded = new Int32Array(position.count)
    const weldMap = new Map<string, number>()
    for (let i = 0; i < position.count; i += 1) {
      const key = `${Math.round(position.getX(i) * 1e4)},${Math.round(position.getY(i) * 1e4)},${Math.round(position.getZ(i) * 1e4)}`
      const existing = weldMap.get(key)
      if (existing === undefined) {
        weldMap.set(key, i)
        welded[i] = i
      } else {
        welded[i] = existing
      }
    }

    const parent = new Int32Array(position.count)
    for (let i = 0; i < parent.length; i += 1) parent[i] = i
    const find = (value: number): number => {
      let root = value
      while (parent[root] !== root) root = parent[root]
      while (parent[value] !== value) {
        const next = parent[value]
        parent[value] = root
        value = next
      }
      return root
    }
    const union = (a: number, b: number): void => {
      const ra = find(a)
      const rb = find(b)
      if (ra !== rb) parent[rb] = ra
    }
    for (let i = 0; i < sourceIndex.length; i += 3) {
      union(welded[sourceIndex[i]], welded[sourceIndex[i + 1]])
      union(welded[sourceIndex[i]], welded[sourceIndex[i + 2]])
    }

    const triangles = new Map<number, number[]>()
    for (let i = 0; i < sourceIndex.length; i += 3) {
      const root = find(welded[sourceIndex[i]])
      const list = triangles.get(root) ?? []
      list.push(i)
      triangles.set(root, list)
    }

    const point = new THREE.Vector3()
    const result: PathComponentState[] = []
    for (const triangleStarts of triangles.values()) {
      const unique = new Set<number>()
      for (const start of triangleStarts) {
        unique.add(sourceIndex[start])
        unique.add(sourceIndex[start + 1])
        unique.add(sourceIndex[start + 2])
      }
      const indices = [...unique]
      const basePositions = new Float32Array(indices.length * 3)
      const baseNormals = normal ? new Float32Array(indices.length * 3) : null
      const box = new THREE.Box3()
      indices.forEach((vertexIndex, offset) => {
        point.fromBufferAttribute(position, vertexIndex)
        basePositions[offset * 3] = point.x
        basePositions[offset * 3 + 1] = point.y
        basePositions[offset * 3 + 2] = point.z
        box.expandByPoint(point)
        if (normal && baseNormals) {
          point.fromBufferAttribute(normal, vertexIndex)
          baseNormals[offset * 3] = point.x
          baseNormals[offset * 3 + 1] = point.y
          baseNormals[offset * 3 + 2] = point.z
        }
      })
      result.push({
        mesh,
        indices,
        basePositions,
        baseNormals,
        center: box.getCenter(new THREE.Vector3()),
        s0: 0,
        worldToLocal: new THREE.Matrix4(),
        path0Local: new THREE.Vector3(),
        tangent0Local: new THREE.Vector3(1, 0, 0),
        planeNormalLocal: new THREE.Vector3(0, 0, 1),
      })
    }
    return result
  }

  /** 点上路径的最近投影，返回弧长、投影点与切向。 */
  private projectOnPath(
    point: THREE.Vector3,
    path: THREE.Vector3[],
    cumulative: number[],
    length: number,
  ): { s: number; position: THREE.Vector3; tangent: THREE.Vector3 } {
    let bestDistance = Infinity
    let bestS = 0
    let bestPosition = path[0].clone()
    let bestTangent = new THREE.Vector3(1, 0, 0)
    const segment = new THREE.Vector3()
    const relative = new THREE.Vector3()
    const projected = new THREE.Vector3()
    for (let i = 0; i < path.length; i += 1) {
      const a = path[i]
      const b = path[(i + 1) % path.length]
      segment.subVectors(b, a)
      const segmentLength = segment.length()
      if (segmentLength < 1e-9) continue
      relative.subVectors(point, a)
      const t = THREE.MathUtils.clamp(relative.dot(segment) / (segmentLength * segmentLength), 0, 1)
      projected.copy(a).addScaledVector(segment, t)
      const distance = projected.distanceToSquared(point)
      if (distance < bestDistance) {
        bestDistance = distance
        bestS = (cumulative[i] + segmentLength * t) % length
        bestPosition = projected.clone()
        bestTangent = segment.clone().normalize()
      }
    }
    return { s: bestS, position: bestPosition, tangent: bestTangent }
  }

  /** 闭环路径按弧长采样，自动绕回起点。 */
  private samplePath(
    s: number,
    path: THREE.Vector3[],
    cumulative: number[],
    length: number,
  ): { position: THREE.Vector3; tangent: THREE.Vector3 } {
    const wrapped = ((s % length) + length) % length
    let index = 0
    while (index < path.length - 1 && cumulative[index + 1] <= wrapped) index += 1
    const a = path[index]
    const b = path[(index + 1) % path.length]
    const segmentLength = cumulative[index + 1] - cumulative[index]
    const t = segmentLength > 1e-9 ? (wrapped - cumulative[index]) / segmentLength : 0
    return {
      position: a.clone().lerp(b, t),
      tangent: b.clone().sub(a).normalize(),
    }
  }

  /** 每个连通分量沿闭环路径移动，并绕自身中心转向，保持链节/带齿的姿态。 */
  private applyPathMotions(seconds: number): void {
    for (const state of this.pathMotions) {
      const phase = state.speed * seconds * state.direction
      for (const component of state.components) {
        const sample = this.samplePath(
          component.s0 + phase,
          state.path,
          state.cumulative,
          state.length,
        )
        const localTangent = sample.tangent
          .clone()
          .transformDirection(component.worldToLocal)
          .normalize()
        const dot = component.tangent0Local.dot(localTangent)
        const rotation =
          dot < -0.999999
            ? new THREE.Quaternion().setFromAxisAngle(component.planeNormalLocal, Math.PI)
            : new THREE.Quaternion().setFromUnitVectors(component.tangent0Local, localTangent)
        const delta = sample.position.clone().applyMatrix4(component.worldToLocal).sub(component.path0Local)
        const position = component.mesh.geometry.attributes.position
        const normal = component.mesh.geometry.attributes.normal as
          | THREE.BufferAttribute
          | THREE.InterleavedBufferAttribute
          | undefined
        const point = new THREE.Vector3()
        for (let i = 0; i < component.indices.length; i += 1) {
          point.fromArray(component.basePositions, i * 3)
          point.sub(component.center).applyQuaternion(rotation).add(component.center).add(delta)
          position.setXYZ(component.indices[i], point.x, point.y, point.z)
          if (normal && component.baseNormals) {
            point.fromArray(component.baseNormals, i * 3).applyQuaternion(rotation)
            normal.setXYZ(component.indices[i], point.x, point.y, point.z)
          }
        }
        position.needsUpdate = true
        if (normal) normal.needsUpdate = true
      }
    }
  }

  /** 把 path 动画写过的顶点还原到加载时的原始位置，供 manifest 热更新重新计算。 */
  private restorePathMotions(): void {
    for (const state of this.pathMotions) {
      for (const component of state.components) {
        const position = component.mesh.geometry.attributes.position
        const normal = component.mesh.geometry.attributes.normal as
          | THREE.BufferAttribute
          | THREE.InterleavedBufferAttribute
          | undefined
        for (let i = 0; i < component.indices.length; i += 1) {
          const vertexIndex = component.indices[i]
          position.setXYZ(
            vertexIndex,
            component.basePositions[i * 3],
            component.basePositions[i * 3 + 1],
            component.basePositions[i * 3 + 2],
          )
          if (normal && component.baseNormals) {
            normal.setXYZ(
              vertexIndex,
              component.baseNormals[i * 3],
              component.baseNormals[i * 3 + 1],
              component.baseNormals[i * 3 + 2],
            )
          }
        }
        position.needsUpdate = true
        if (normal) normal.needsUpdate = true
      }
    }
    this.pathMotions = []
  }

  /** 节点可见几何的世界中心（无几何时退回节点原点）。 */
  private visualCenterWorld(node: THREE.Object3D): THREE.Vector3 {
    const box = new THREE.Box3().setFromObject(node)
    if (box.isEmpty()) return node.getWorldPosition(new THREE.Vector3())
    return box.getCenter(new THREE.Vector3())
  }

  private isDescendantOf(node: THREE.Object3D, ancestor: THREE.Object3D): boolean {
    let current: THREE.Object3D | null = node
    while (current) {
      if (current === ancestor) return true
      current = current.parent
    }
    return false
  }

  // ------------------------------------------------------------------
  // 相机
  // ------------------------------------------------------------------

  /** 把模型摆到视野中央：根节点保持归一化缩放，只移动相机。 */
  private frameObject(): void {
    if (!this.root) return
    const box = new THREE.Box3().setFromObject(this.root)
    const center = box.getCenter(new THREE.Vector3())
    this.controls.target.copy(center)
    this.fitBox.copy(box)
    this.collectFitSamples()
    const initialFit = this.fitForPoints(this.presetDirection('iso'), this.root.scale.x, center)
    this.fitDistance = initialFit.distance
    this.modelCenter.copy(center)
  }

  private readonly homeCameraPosition = new THREE.Vector3()
  private readonly homeCameraTarget = new THREE.Vector3()
  private fitDistance = 4
  private modelCenter = new THREE.Vector3()
  /** 取景用包围盒；细长装配体不能用包围球估距离（会小 1.7 倍）。 */
  private fitBox = new THREE.Box3()
  /** 取景用顶点采样（根节点局部坐标）：包围盒的 8 个角点对齿轮这类圆盘全是空的。 */
  private fitSamples: Float32Array | null = null

  /**
   * 采样各网格的顶点（根节点局部坐标系），用于精确取景。
   *
   * 为什么不用包围盒角点：齿轮是圆盘，包围盒的 8 个角点全在实体之外，
   * 按角点贴合会让模型只占画面 1/3。按真实顶点投影才不会留大片空白。
   * 每 400 个顶点取 1 个，上限约 3–4 千点，加载时算一次。
   */
  private collectFitSamples(): void {
    if (!this.root) return
    this.root.updateMatrixWorld(true)
    const inverse = new THREE.Matrix4().copy(this.root.matrixWorld).invert()
    const toLocal = new THREE.Matrix4()
    const v = new THREE.Vector3()
    const points: number[] = []
    this.root.traverse((obj) => {
      const mesh = obj as THREE.Mesh
      if (!mesh.isMesh || !mesh.geometry) return
      const position = mesh.geometry.getAttribute('position')
      if (!position) return
      toLocal.multiplyMatrices(inverse, mesh.matrixWorld)
      const stride = Math.max(1, Math.floor(position.count / 400))
      for (let i = 0; i < position.count; i += stride) {
        v.fromBufferAttribute(position, i).applyMatrix4(toLocal)
        points.push(v.x, v.y, v.z)
      }
    })
    this.fitSamples = points.length >= 9 ? new Float32Array(points) : null
  }

  /**
   * 按「顶点投影进视锥」算相机距离与需要补的居中偏移。
   *
   * 约束：点相对模型中心的深度 + 该点在相机竖直/水平方向的偏移 / tan(半视角) ≤ 距离。
   * 同时统计投影上下左右极值，把视线中心挪到投影包围框正中——否则像齿轮系这种
   * 一侧大一侧小的装配，包围盒中心并不等于画面中心，模型会整体偏右下。
   *
   * 相比旧的包围球公式 `r / sin(fov/2) * 1.25`：既不因细长形状放大球半径，
   * 也不像包围盒角点那样把空角落算进去。
   */
  private fitForPoints(
    direction: THREE.Vector3,
    scale: number,
    center: THREE.Vector3,
    margin = 1.16,
  ): { distance: number; offset: THREE.Vector3 } {
    const forward = direction.clone().normalize()
    const right = new THREE.Vector3().crossVectors(new THREE.Vector3(0, 1, 0), forward)
    if (right.lengthSq() < 1e-8) right.set(1, 0, 0)
    right.normalize()
    const camUp = new THREE.Vector3().crossVectors(forward, right).normalize()

    const samples = this.fitSamples
    if (!samples || samples.length < 9) {
      return { distance: this.fitDistanceForBox(this.fitBox, direction, margin), offset: new THREE.Vector3() }
    }

    const tanY = Math.tan((this.camera.fov * Math.PI) / 360)
    const tanX = tanY * Math.max(this.camera.aspect, 1e-3)

    // 物体空间的初值：半对角线 / tan(较小半视角)，一定装得下
    let minX = Infinity
    let maxX = -Infinity
    let minY = Infinity
    let maxY = -Infinity
    let minZ = Infinity
    let maxZ = -Infinity
    for (let i = 0; i < samples.length; i += 3) {
      const x = samples[i] * scale
      const y = samples[i + 1] * scale
      const z = samples[i + 2] * scale
      if (x < minX) minX = x
      if (x > maxX) maxX = x
      if (y < minY) minY = y
      if (y > maxY) maxY = y
      if (z < minZ) minZ = z
      if (z > maxZ) maxZ = z
    }
    const halfDiag =
      0.5 *
      Math.hypot(maxX - minX, maxY - minY, maxZ - minZ)
    let distance = Math.max(halfDiag / Math.min(tanY, tanX), 1e-4)

    // 透视下近处放大、远处缩小：物体空间的对称不等于画面上的对称。
    // 因此按**投影到 NDC** 的包围框迭代：把画面中心挪到投影框中心，
    // 并把投影尺寸收敛到 1/margin（既不留大片空白，也不切边）。
    const target = 1 / margin
    const offset = new THREE.Vector3()
    for (let pass = 0; pass < 10; pass += 1) {
      let ndcMinX = Infinity
      let ndcMaxX = -Infinity
      let ndcMinY = Infinity
      let ndcMaxY = -Infinity
      for (let i = 0; i < samples.length; i += 3) {
        const x = samples[i] * scale - center.x - offset.x
        const y = samples[i + 1] * scale - center.y - offset.y
        const z = samples[i + 2] * scale - center.z - offset.z
        const depth = x * forward.x + y * forward.y + z * forward.z
        const denom = Math.max(distance - depth, 1e-5)
        const ndcX = (x * right.x + y * right.y + z * right.z) / (denom * tanX)
        const ndcY = (x * camUp.x + y * camUp.y + z * camUp.z) / (denom * tanY)
        if (ndcX < ndcMinX) ndcMinX = ndcX
        if (ndcX > ndcMaxX) ndcMaxX = ndcX
        if (ndcY < ndcMinY) ndcMinY = ndcY
        if (ndcY > ndcMaxY) ndcMaxY = ndcY
      }
      const ndcCx = (ndcMinX + ndcMaxX) / 2
      const ndcCy = (ndcMinY + ndcMaxY) / 2
      const reach = Math.max((ndcMaxX - ndcMinX) / 2, (ndcMaxY - ndcMinY) / 2)
      if (!Number.isFinite(reach) || reach < 1e-6) break
      // 投影尺寸 ≈ 常数 / 距离，按比例一次收敛
      const scaleFactor = reach / target
      const converged = Math.abs(scaleFactor - 1) < 0.01 && Math.abs(ndcCx) < 0.005 && Math.abs(ndcCy) < 0.005
      if (converged) break
      // 先缩放再重新居中（居中量随距离同比缩放）
      distance *= Math.min(Math.max(scaleFactor, 0.5), 2)
      offset.add(right.clone().multiplyScalar(ndcCx * tanX * distance))
      offset.add(camUp.clone().multiplyScalar(ndcCy * tanY * distance))
    }
    return { distance, offset }
  }

  /**
   * 按包围盒 8 个角点到视锥的贴合距离算相机距离。
   *
   * 旧实现用包围球半径 `r / sin(fov/2) * 1.25`：球半径取半对角线，细长装配体
   * （如 289 × 168 × 96 mm 的齿轮系）的球远大于投影轮廓，模型只占画面 1/3。
   * 改为逐角点求「投影半宽 / tan(halfFov) + 朝向相机的深度」，取最大值。
   */
  private fitDistanceForBox(box: THREE.Box3, direction: THREE.Vector3, margin = 1.06): number {
    if (box.isEmpty()) return 4
    const center = box.getCenter(new THREE.Vector3())
    const forward = direction.clone().normalize()
    const right = new THREE.Vector3().crossVectors(new THREE.Vector3(0, 1, 0), forward)
    if (right.lengthSq() < 1e-8) right.set(1, 0, 0)
    right.normalize()
    const camUp = new THREE.Vector3().crossVectors(forward, right).normalize()
    const tanY = Math.tan((this.camera.fov * Math.PI) / 360)
    const tanX = tanY * Math.max(this.camera.aspect, 1e-3)
    const corner = new THREE.Vector3()
    let need = 0
    for (let i = 0; i < 8; i += 1) {
      corner
        .set(
          i & 1 ? box.max.x : box.min.x,
          i & 2 ? box.max.y : box.min.y,
          i & 4 ? box.max.z : box.min.z,
        )
        .sub(center)
      const depth = corner.dot(forward)
      need = Math.max(
        need,
        depth + Math.abs(corner.dot(camUp)) / tanY,
        depth + Math.abs(corner.dot(right)) / tanX,
      )
    }
    return Math.max(need * margin, 1e-4)
  }

  private presetDirection(preset: ViewPreset): THREE.Vector3 {
    switch (preset) {
      case 'front':
        return new THREE.Vector3(0, 0, 1)
      case 'side':
        return new THREE.Vector3(1, 0, 0)
      case 'top':
        return new THREE.Vector3(0, 1, 0.001)
      default:
        return new THREE.Vector3(0.8, 0.55, 0.9).normalize()
    }
  }

  setView(preset: ViewPreset, animate = true): void {
    if (!this.root) return
    const direction = this.presetDirection(preset)
    // 每个预设方向重新算距离与居中偏移：正视/俯视的投影轮廓与等轴视角不同，
    // 沿用同一个距离会在一部分视角下留大片空白或切边。
    const fit = this.fitForPoints(direction, this.root.scale.x, this.modelCenter)
    this.fitDistance = fit.distance
    const target = this.modelCenter.clone().add(fit.offset)
    const position = target.clone().add(direction.multiplyScalar(this.fitDistance))
    if (!animate) {
      this.camera.position.copy(position)
      this.controls.target.copy(target)
      this.controls.update()
      return
    }
    this.camTween = {
      from: this.camera.position.clone(),
      to: position,
      fromTarget: this.controls.target.clone(),
      toTarget: target,
      start: performance.now(),
    }
  }

  /** 复位：回到加载完成时的取景（不是 OrbitControls 的初始位置）。 */
  resetView(): void {
    if (!this.root) return
    this.camTween = {
      from: this.camera.position.clone(),
      to: this.homeCameraPosition.clone(),
      fromTarget: this.controls.target.clone(),
      toTarget: this.homeCameraTarget.clone(),
      start: performance.now(),
    }
  }

  private cancelCameraTween(): void {
    this.camTween = null
  }

  // ------------------------------------------------------------------
  // 爆炸 / 装配
  // ------------------------------------------------------------------

  /** 全部散开后按爆炸范围重新取景，避免零件飞出画面（尤其轴向很长的装配体）。 */
  private fitExplodedView(): void {
    if (!this.root || !this.unitList.length) return
    const box = new THREE.Box3()
    for (const unit of this.unitList) {
      const part = unit.homeBox.clone().translate(unit.directionWorld.clone().multiplyScalar(unit.distance))
      box.union(part)
    }
    const center = box.getCenter(new THREE.Vector3())
    const direction = this.camera.position.clone().sub(this.controls.target).normalize()
    const distance = this.fitDistanceForBox(box, direction, 1.16)
    this.camTween = {
      from: this.camera.position.clone(),
      to: center.clone().add(direction.multiplyScalar(distance)),
      fromTarget: this.controls.target.clone(),
      toTarget: center,
      start: performance.now(),
    }
  }

  setExplode(value: number): void {
    this.explodeTarget = THREE.MathUtils.clamp(value, 0, 1)
    if (this.explodeTarget >= 0.99) this.fitExplodedView()
    // 手动拖滑块即退出装配演示的"已装好"状态，避免两个来源打架
    for (const unit of this.unitList) {
      unit.tween = null
      unit.assembledDone = false
    }
    this.assembled = 0
  }

  startAssembly(): void {
    this.assembled = 0
    this.explodeTarget = 1
    for (const unit of this.unitList) {
      unit.tween = null
      unit.assembledDone = false
      unit.factor = 0
      unit.explodeOffset.set(0, 0, 0)
    }
    this.emit('装配演示开始：用「逐件回位」装配下一个零件', 'info')
  }

  nextAssemblyStep(): { node: string; label: string } | null {
    if (!this.assemblyQueue.length) {
      this.emit('manifest 未提供 assembly_steps，无法演示装配', 'warn')
      return null
    }
    if (this.assembled >= this.assemblyQueue.length) {
      this.emit('全部零件已装配完成', 'info')
      return null
    }
    const step = this.assemblyQueue[this.assembled]
    const units = step.names.map((name) => this.units.get(name)).filter((unit) => unit !== undefined)
    if (!units.length) {
      this.emit(`未找到节点「${step.names[0]}」`, 'warn')
      return null
    }
    for (const unit of units) {
      unit.tween = {
        from: unit.factor,
        to: 0,
        start: performance.now(),
        duration: ASSEMBLY_TWEEN_MS,
      }
    }
    this.assembled += 1
    this.highlight(step.names[0])
    this.emit(`装配：${step.label}`, 'info')
    return { node: step.names[0], label: step.label }
  }

  assemblyProgress(): { done: number; total: number } {
    return { done: this.assembled, total: this.assemblyQueue.length }
  }

  // ------------------------------------------------------------------
  // 基准面与剖切
  // ------------------------------------------------------------------

  /** 三个基准面：中心过模型包围盒中心，尺寸略大于模型。 */
  private buildDatumPlanes(): void {
    const geometry = new THREE.PlaneGeometry(1, 1)
    const rotations: Record<'x' | 'y' | 'z', THREE.Euler> = {
      // PlaneGeometry 默认在 XY 平面（法向 +Z）：转到对应法向
      x: new THREE.Euler(0, Math.PI / 2, 0),
      y: new THREE.Euler(-Math.PI / 2, 0, 0),
      z: new THREE.Euler(0, 0, 0),
    }
    for (const axis of ['x', 'y', 'z'] as const) {
      const color = DATUM_COLORS[axis]
      const mesh = new THREE.Mesh(
        geometry,
        new THREE.MeshBasicMaterial({
          color,
          transparent: true,
          opacity: 0.1,
          side: THREE.DoubleSide,
          depthWrite: false,
        }),
      )
      const edge = new THREE.LineSegments(
        new THREE.EdgesGeometry(geometry),
        new THREE.LineBasicMaterial({ color, transparent: true, opacity: 0.55 }),
      )
      const holder = new THREE.Group()
      holder.rotation.copy(rotations[axis])
      holder.add(mesh)
      holder.add(edge)
      holder.visible = false
      this.datumGroup.add(holder)
      this.datumParts[axis] = { mesh, edge }
    }
  }

  /** 按当前模型包围盒摆放三个基准面（中心对齐）。 */
  private layoutDatumPlanes(): void {
    if (!this.root) return
    const box = this.modelBox
    const size = box.getSize(new THREE.Vector3())
    const center = box.getCenter(new THREE.Vector3())
    // 每张面按**该轴的截面尺寸**铺（X 面铺 Y×Z，Y 面铺 X×Z，Z 面铺 X×Y）：
    // 用统一的正方形会让薄件（如 220×220×50 的齿轮系）的基准面大出一圈，
    // 半透明填充把模型整体染色，看不出是"切面"。
    const spans: Record<'x' | 'y' | 'z', [number, number]> = {
      x: [size.z, size.y],
      y: [size.x, size.z],
      z: [size.x, size.y],
    }
    for (const axis of ['x', 'y', 'z'] as const) {
      const part = this.datumParts[axis]
      const holder = part.mesh.parent as THREE.Group | null
      if (!holder) continue
      const [w, h] = spans[axis]
      holder.scale.set(Math.max(w, 1e-3), Math.max(h, 1e-3), 1)
      holder.position.copy(center)
    }
  }

  /**
   * 应用剖切：把三个平面里的"当前轴"放到指定位置，其余推到包围盒外。
   *
   * ``offset`` 是 0..1 的相对位置（0 = 包围盒最小端），这样与模型实际尺寸无关，
   * 换个资产不用改数值。``flip`` 让平面法向取反，从另一侧切掉。
   */
  private applySection(): void {
    const box = this.modelBox
    const min = box.min
    const max = box.max
    const center = box.getCenter(new THREE.Vector3())
    const axes = ['x', 'y', 'z'] as const

    for (let index = 0; index < axes.length; index += 1) {
      const axis = axes[index]
      const plane = this.clipPlanes[index]
      const active = this.sectionAxis === axis
      if (!active) {
        plane.normal.set(axis === 'x' ? 1 : 0, axis === 'y' ? 1 : 0, axis === 'z' ? 1 : 0)
        plane.constant = CLIP_DISABLED
        continue
      }
      const low = min[axis]
      const high = max[axis]
      const position = low + (high - low) * THREE.MathUtils.clamp(this.sectionOffset, 0, 1)
      const point = center.clone()
      point[axis] = position
      const normal = new THREE.Vector3(
        axis === 'x' ? 1 : 0,
        axis === 'y' ? 1 : 0,
        axis === 'z' ? 1 : 0,
      )
      if (this.sectionFlip) normal.negate()
      plane.setFromNormalAndCoplanarPoint(normal, point)
    }

    // 壳体（薄壁/封闭网格）被切开后，背面默认被剔除 → 看上去是个空洞。
    // 剖切期间改成双面渲染，才能看到内壁；关掉再改回单面，正常显示不受影响。
    const side = this.sectionAxis ? THREE.DoubleSide : THREE.FrontSide
    for (const material of this.modelMaterials) {
      if (material.side !== side) {
        material.side = side
        // side 参与着色器缓存键（DOUBLE_SIDED 宏），必须标记重编译
        material.needsUpdate = true
      }
    }

    // 基准面可见性：勾了"基准面"就三张都显示；否则只显示当前剖切的那张
    for (const axis of axes) {
      const part = this.datumParts[axis]
      const holder = part.mesh.parent as THREE.Group | null
      if (!holder) continue
      const isActive = this.sectionAxis === axis
      holder.visible = this.datumVisible || isActive
      const fill = part.mesh.material as THREE.MeshBasicMaterial
      const line = part.edge.material as THREE.LineBasicMaterial
      fill.opacity = isActive ? 0.1 : 0.05
      line.opacity = isActive ? 0.8 : 0.4
      if (isActive) {
        const position =
          min[axis] + (max[axis] - min[axis]) * THREE.MathUtils.clamp(this.sectionOffset, 0, 1)
        holder.position[axis] = position
      } else {
        holder.position[axis] = center[axis]
      }
    }
    this.datumGroup.visible = this.datumVisible || this.sectionAxis !== null
  }

  /** 选择剖切轴（``null`` 关闭）。 */
  setSectionAxis(axis: 'x' | 'y' | 'z' | null): void {
    this.sectionAxis = axis
    if (axis) this.datumVisible = this.datumVisible || false
    this.applySection()
  }

  /** 移动剖切面（0 = 包围盒最小端，1 = 最大端）。 */
  setSectionOffset(offset: number): void {
    this.sectionOffset = THREE.MathUtils.clamp(offset, 0, 1)
    this.applySection()
  }

  /** 反向：切掉另一半。 */
  setSectionFlip(flip: boolean): void {
    this.sectionFlip = flip
    this.applySection()
  }

  /** 三个基准面常显/隐藏（默认隐藏）。 */
  setDatumPlanesVisible(visible: boolean): void {
    this.datumVisible = visible
    this.applySection()
  }

  /** 剖切状态（界面同步与验收用）。 */
  sectionState(): {
    axis: 'x' | 'y' | 'z' | null
    offset: number
    flip: boolean
    planesVisible: boolean
    enabled: boolean
  } {
    return {
      axis: this.sectionAxis,
      offset: this.sectionOffset,
      flip: this.sectionFlip,
      planesVisible: this.datumVisible,
      enabled: this.sectionAxis !== null,
    }
  }

  // ------------------------------------------------------------------
  // 运动播放
  // ------------------------------------------------------------------

  setPlaying(playing: boolean): void {
    this.playing = playing
    if (!playing) this.applyMotions() // 暂停时不是零角度，保留当前姿态
  }

  /** 教学演示速度倍率（0.5 / 1 / 2...），只影响运动时间推进。 */
  setMotionSpeed(multiplier: number): void {
    if (!Number.isFinite(multiplier) || multiplier <= 0) return
    this.motionSpeed = multiplier
  }

  /** 运动复位：暂停并把机构/演示回到初始姿态（不改变爆炸与视角）。 */
  resetMotions(): void {
    this.playing = false
    this.motionTime = 0
    this.applyMotions()
  }

  private applyMotions(): void {
    if (!this.root) return
    this.root.updateMatrixWorld(true)

    // 约束图资产：按 Newton 解实时求位姿，而不是给每个零件拍一个转速
    const solver = this.kinematicsSolver
    if (solver) {
      try {
        const angle = this.driverAngleRad()
        const pose = angle === null ? solver.solveTime(this.motionTime) : solver.solveAt(angle)
        this.applyPose(pose)
      } catch (error) {
        // 不置 this.kinematicsSolver = null：那会让驱动角读数消失、机构冻结在最后有效位姿，
        // 用户看到的是「突然不动了」而不是「杆长配错了」。这里只报错并保留上次位姿。
        this.kinematicsError = (error as Error).message
        this.emit(`机构求解失败：${this.kinematicsError}`, 'error')
      }
      return
    }

    const seconds = this.motionTime
    this.applyPathMotions(seconds)
    if (!this.motions.length) return
    // 先写所有自转；公转补偿读的是载体 matrixWorld，必须等载体本帧的
    // quaternion 已经刷新到矩阵，否则行星轮会比行星架慢一帧（掉帧时更明显）。
    for (const state of this.motions) {
      if (state.spec.type === 'translate') {
        const profile = state.profile
        if (!profile) continue
        const cycles = (state.rpm / 60) * seconds + (state.spec.phase ?? 0)
        const wrapped = ((cycles % 1) + 1) % 1
        const at = wrapped * profile.length
        const i0 = Math.floor(at) % profile.length
        const i1 = (i0 + 1) % profile.length
        const value = profile[i0] + (profile[i1] - profile[i0]) * (at - Math.floor(at))
        state.translateOffset.copy(state.axis).multiplyScalar(value * state.unitScale)
        continue
      }
      const angle = (state.rpm / 60) * Math.PI * 2 * seconds
      const quaternion = new THREE.Quaternion().setFromAxisAngle(state.axis, angle)
      // 父空间轴：premultiply，零件绕"装配上的轴"转，而不是绕自身局部轴
      state.node.quaternion.copy(quaternion).multiply(state.homeQuaternion)
      if (state.pivotLocal) {
        // 绕装配位姿下的铰点/轴孔旋转：把同一本地点在转前/转后的父空间位置差
        // 补偿到 node.position，避免 CAD 节点原点不在轴上时零件整体漂移。
        const before = state.pivotLocal.clone().applyQuaternion(state.homeQuaternion)
        const after = state.pivotLocal.clone().applyQuaternion(state.node.quaternion)
        state.pivotOffset.copy(before.sub(after))
      } else {
        state.pivotOffset.set(0, 0, 0)
      }
    }
    if (this.motions.some((state) => state.orbit && state.node.parent)) {
      this.root.updateMatrixWorld(true)
    }
    for (const state of this.motions) {
      // 公转补偿：载体世界矩阵相对装配姿态的增量，作用在节点的装配世界位置上，
      // 再换算回父空间作为位移偏移。只写 position，不改 GLB 层级。
      if (state.orbit && state.node.parent) {
        const delta = new THREE.Matrix4().multiplyMatrices(
          state.orbit.carrier.matrixWorld,
          state.orbit.carrierHomeInverse,
        )
        const target = state.homeWorld.clone().applyMatrix4(delta)
        if (state.orbit.center) {
          // 显式圆心：直接绕轴旋转（载体本身可能不转）
          const spinAngle = (state.orbit.rpm / 60) * Math.PI * 2 * seconds
          const relative = target.sub(state.orbit.center)
          relative.applyAxisAngle(state.orbit.axis, spinAngle)
          target.copy(state.orbit.center).add(relative)
        }
        const local = state.node.parent.worldToLocal(target)
        // 用"几何中心的父空间位置"作基准：GLB 可能把平移烘进顶点（节点原点在 0），
        // 也可能放在节点 position 上，两种都要能公转。
        state.orbitOffset.copy(local).sub(state.homeLocalCenter)
      } else {
        state.orbitOffset.set(0, 0, 0)
      }
    }
    this.applyPositions()
  }

  /** 统一写 position：装配原位 + 爆炸位移 + 公转偏移。 */
  private applyPositions(): void {
    const written = new Set<THREE.Object3D>()
    const orbitByNode = new Map<THREE.Object3D, THREE.Vector3>()
    for (const state of this.motions) {
      const current = orbitByNode.get(state.node) ?? new THREE.Vector3()
      current.add(state.orbitOffset).add(state.translateOffset).add(state.pivotOffset)
      orbitByNode.set(state.node, current)
    }
    for (const unit of this.unitList) {
      const offset = orbitByNode.get(unit.node)
      // 基准位置：有运动学的机构取解出的纯净位姿，其余资产取加载时的 home。
      // 一律用 home 会让爆炸一旦触发就把机构弹回初始姿态（实测滑块 Y 偏 0.31 场景单位）；
      // 而用 node.position 会把上一帧的爆炸偏移反复累加（实测位移涨到 76.7）。
      const solved = this.kinematicPositions.get(unit.node.name)
      const base = solved ?? unit.home
      unit.node.position.set(
        base.x + unit.explodeOffset.x + (offset?.x ?? 0),
        base.y + unit.explodeOffset.y + (offset?.y ?? 0),
        base.z + unit.explodeOffset.z + (offset?.z ?? 0),
      )
      written.add(unit.node)
    }
    // 只参与运动、不在爆炸单位里的节点（如运动节点本身是组）
    const writtenMotions = new Set<THREE.Object3D>()
    for (const state of this.motions) {
      if (written.has(state.node) || writtenMotions.has(state.node)) continue
      writtenMotions.add(state.node)
      const home = state.homePosition
      const offset = orbitByNode.get(state.node) ?? new THREE.Vector3()
      state.node.position.set(home.x + offset.x, home.y + offset.y, home.z + offset.z)
    }
  }

  // ------------------------------------------------------------------
  // 缩放
  // ------------------------------------------------------------------

  /**
   * manifest 热更新（编辑 label / 爆炸方向 / 运动时不必重新下载 GLB）。
   *
   * 会把爆炸状态归零：节点 position 先还原到原始值，再按新配置重新采集，
   * 避免"当前已散开的位置"被误当成 home。
   */
  updateManifest(manifest: AssemblyManifest | null): void {
    if (!this.root) {
      this.manifest = manifest
      return
    }
    // 四杆 GLB 几何热更新：先校验新几何与源 manifest 自洽（不合法直接保留旧模型，
    // 不能把场景改到一半抛出）。校验在还原任何 TRS 之前完成，失败时旧模型保持原状。
    if (manifest?.geometry?.adapter === 'four_bar' && !this.primitiveBuild) {
      if (!manifest.kinematics) throw new Error('四杆几何更新缺少 kinematics')
      const values: Record<string, number> = {}
      for (const parameter of manifest.geometry.parameters ?? []) {
        const link = (manifest.geometry.links ?? []).find((item) => item.parameter === parameter.key)
        values[parameter.key] = link?.length ?? parameter.default
      }
      const dims = manifest.dimensions_mm
      const scale = dims && dims.length ? 1 / Math.max(...dims) : (manifest.scale_to_unit ?? 0)
      if (!scale || !Number.isFinite(scale) || scale <= 0) {
        throw new Error('四杆 GLB 缺少 dimensions_mm / scale_to_unit，无法换算杆长轴')
      }
      const precheck = solveFourBarGeometry(manifest.geometry, manifest.kinematics, values, true)
      if (!precheck.ok) throw new Error(precheck.error)
      for (const link of precheck.solved.links) {
        if (!this.root.getObjectByName(link.node)) {
          throw new Error(`几何声明里的节点「${link.node}」不在场景里`)
        }
      }
    }
    this.restorePathMotions()
    this.manifest = manifest
    // 编辑器删掉某个节点后，旧高亮和旧关节缓存不能继续指向已不在清单里的对象。
    this.clearHighlight()
    this.jointLocals.clear()
    this.explodeTarget = 0
    this.explodeCurrent = 0
    this.playing = false
    this.motionTime = 0
    this.assembled = 0
    for (const unit of this.unitList) {
      unit.node.position.copy(unit.home)
      unit.factor = 0
      unit.assembledDone = false
      unit.explodeOffset.set(0, 0, 0)
      unit.tween = null
    }
    for (const state of this.motions) {
      state.node.quaternion.copy(state.homeQuaternion)
      state.node.position.copy(state.homePosition)
    }
    // S6：运动学状态也要复位。原来不清 kinematicPositions / 求解器，
    // 残留的「纯净位姿」会被 applyPositions 当基准，机构跳到上一次的求解位姿而不是
    // 装配形位。热更新可能改了 constraints / points，必须重新编译求解器。
    this.kinematicsError = null
    this.kinematicsSolver = null
    this.kinematicsBuild = null
    this.kinematics = null
    this.kinematicsNodes.clear()
    this.kinematicPositions.clear()
    // 先把矩阵刷新到装配姿态，再重新采集：否则 collectUnits 用到的包围盒还是
    // 上一次爆炸后的世界矩阵，爆炸方向会算错。缩放模式保持不变（不重置 root.scale）。
    // 把上次求解/爆炸写进节点的位姿还原成源 GLB TRS，再按新 manifest 应用几何与求解。
    // 否则 applyFourBarGeometry 读取的 mesh.matrixWorld 是上一姿态（转动过），拉伸轴会偏。
    for (const [object, source] of this.sourceTransforms) {
      object.position.copy(source.position)
      object.quaternion.copy(source.quaternion)
    }
    // 四杆 GLB 的热几何更新：新 manifest 的 kinematics/geometry 变了就重新应用杆长缩放与铰点对齐。
    // 必须在 collectUnits / setupKinematics 之前，这样包围盒与求解器 home 都对应新几何。
    try {
      this.applyFourBarGeometry()
    } catch (error) {
      this.kinematicsError = (error as Error).message
      this.emit(`四杆几何更新失败：${this.kinematicsError}`, 'error')
    }
    this.root.updateMatrixWorld(true)
    this.applyExplodeConfig()
    this.collectUnits()
    this.collectMotions()
    this.buildAssemblyQueue()
    if (manifest?.kinematics) {
      try {
        this.setupKinematics()
      } catch (error) {
        this.kinematicsError = (error as Error).message
        this.emit(`运动学热更新失败：${this.kinematicsError}`, 'error')
      }
    }
  }

  // ------------------------------------------------------------------
  // 高亮
  // ------------------------------------------------------------------

  highlight(name: string | null): void {
    this.clearHighlight()
    if (!name) return
    const lit = this.applyHighlightNodes([name], true)
    if (!lit.length) return
    this.sceneHighlighted = lit[0]
    this.sceneHighlightedNodes = lit
    const label = this.manifest?.nodes?.[name]?.label || name
    this.options.onSelection?.(name, label)
  }

  /**
   * 教学观察模式：一次点亮多个重点零件，不改变模型原始 transform / 材质参数，
   * 清除时按记录的原始 emissive 精确还原；不影响爆炸、装配与运动状态。
   */
  highlightMany(names: string[]): string[] {
    this.clearHighlight()
    const unique = [...new Set(names.filter((name) => typeof name === 'string' && name))]
    if (!unique.length) return []
    const lit = this.applyHighlightNodes(unique, false)
    this.sceneHighlighted = lit[0] ?? null
    this.sceneHighlightedNodes = lit
    return lit
  }

  /** 供几何参数化热更新 / 诊断：四杆 GLB 当前生效杆长（mm）。 */
  fourBarAppliedValues(): Record<string, number> {
    const spec = this.manifest?.geometry
    if (!spec || spec.adapter !== 'four_bar') return {}
    const out: Record<string, number> = {}
    for (const link of spec.links ?? []) {
      if (link.parameter) out[link.parameter] = link.length
    }
    return out
  }

  /** 当前被高亮（含教学多节点）的全部节点名。 */
  highlightedNodes(): string[] {
    return [...this.sceneHighlightedNodes]
  }

  /** 诊断：四杆 GLB 当前各杆件 mesh 根坐标系包围盒（mm）与目标铰点（mm）。 */
  fourBarGeometryProbe(scale: number): Record<string, {
    pivot: [number, number]
    tip: [number, number]
    bbox: { x: [number, number]; y: [number, number] } | null
    sourceLength: number
    length: number
  }> {
    const out: Record<string, {
      pivot: [number, number]
      tip: [number, number]
      bbox: { x: [number, number]; y: [number, number] } | null
      sourceLength: number
      length: number
    }> = {}
    if (!this.root || !scale) return out
    this.root.updateMatrixWorld(true)
    const rootInverse = this.root.matrixWorld.clone().invert()
    for (const [name, link] of this.fourBarLinks) {
      const box = new THREE.Box3()
      const localToRoot = rootInverse.clone().multiply(link.node.matrixWorld)
      link.node.traverse((child) => {
        const mesh = child as THREE.Mesh
        if (!mesh.isMesh) return
        const pos = mesh.geometry.getAttribute('position')
        if (!pos) return
        const toRoot = rootInverse.clone().multiply(mesh.matrixWorld)
        const v = new THREE.Vector3()
        for (let i = 0; i < pos.count; i += 1) {
          v.set(pos.getX(i), pos.getY(i), pos.getZ(i)).applyMatrix4(toRoot)
          box.expandByPoint(v)
        }
      })
      void localToRoot
      out[name] = {
        pivot: link.pivot,
        tip: link.tip,
        bbox: box.isEmpty()
          ? null
          : {
              x: [box.min.x / scale, box.max.x / scale],
              y: [box.min.y / scale, box.max.y / scale],
            },
        sourceLength: Math.hypot(
          link.sourceTip[0] - link.sourcePivot[0],
          link.sourceTip[1] - link.sourcePivot[1],
        ),
        length: Math.hypot(link.tip[0] - link.pivot[0], link.tip[1] - link.pivot[1]),
      }
    }
    return out
  }

  /** 统一高亮实现：多节点共享同一材质时只记一次原始 emissive。 */
  private applyHighlightNodes(names: string[], warnMissing: boolean): string[] {
    if (!this.root) return []
    const touched = new Set<THREE.Material>()
    const lit: string[] = []
    for (const name of names) {
      const node: THREE.Object3D | undefined = this.root.getObjectByName(name)
      if (!node) {
        if (warnMissing) this.emit(`未找到节点「${name}」`, 'warn')
        continue
      }
      if (node === this.root) {
        if (warnMissing) this.emit(`高亮目标「${name}」是整个模型，已忽略`, 'warn')
        continue
      }
      node.traverse((child: THREE.Object3D) => {
        const mesh = child as THREE.Mesh
        if (!mesh.isMesh || !mesh.material) return
        const materials = Array.isArray(mesh.material) ? mesh.material : [mesh.material]
        for (const material of materials) {
          const standard = material as THREE.MeshStandardMaterial
          if (!standard.isMeshStandardMaterial || touched.has(standard)) continue
          touched.add(standard)
          this.highlightedMaterials.push({
            material: standard,
            emissive: standard.emissive.clone(),
            intensity: standard.emissiveIntensity,
          })
          standard.emissive.copy(HIGHLIGHT_COLOR)
          standard.emissiveIntensity = 0.55
        }
      })
      lit.push(name)
    }
    return lit
  }

  /**
   * 高亮覆盖范围（只读，供验收"点一个零件只亮一个零件"）。
   *
   * 返回被点亮的网格数、网格总数，以及被点亮的顶层零件名——若该数组长度 > 1，
   * 说明有材质被多个零件共用（``unifyMaterials`` 的材质隔离没生效）。
   */
  highlightStats(): { litMeshes: number; totalMeshes: number; litParts: string[] } {
    let litMeshes = 0
    let totalMeshes = 0
    const litParts = new Set<string>()
    if (!this.root) return { litMeshes, totalMeshes, litParts: [] }
    this.root.traverse((child) => {
      const mesh = child as THREE.Mesh
      if (!mesh.isMesh || !mesh.material) return
      totalMeshes += 1
      const materials = Array.isArray(mesh.material) ? mesh.material : [mesh.material]
      const lit = materials.some(
        (m) => (m as THREE.MeshStandardMaterial).emissive
          && (m as THREE.MeshStandardMaterial).emissive.getHex() !== 0,
      )
      if (!lit) return
      litMeshes += 1
      let owner: THREE.Object3D | null = mesh
      while (owner.parent && owner.parent !== this.root) owner = owner.parent
      litParts.add(owner.name || '(未命名)')
    })
    return { litMeshes, totalMeshes, litParts: [...litParts] }
  }

  private sceneHighlighted: string | null = null

  private clearHighlight(): void {
    for (const entry of this.highlightedMaterials) {
      entry.material.emissive.copy(entry.emissive)
      entry.material.emissiveIntensity = entry.intensity
    }
    this.highlightedMaterials = []
    this.sceneHighlighted = null
    this.sceneHighlightedNodes = []
  }

  get highlightedNode(): string | null {
    return this.sceneHighlighted
  }

  // ------------------------------------------------------------------
  // 循环
  // ------------------------------------------------------------------

  private loop = (): void => {
    if (this.disposed) return
    this.frameId = requestAnimationFrame(this.loop)
    const delta = Math.min(this.clock.getDelta(), 0.1)
    const now = performance.now()

    // 1) 爆炸值阻尼（滑块的观感，不用开第二个动画循环）
    if (Math.abs(this.explodeCurrent - this.explodeTarget) > 0.0005) {
      this.explodeCurrent += (this.explodeTarget - this.explodeCurrent) * Math.min(1, delta * 12)
    } else {
      this.explodeCurrent = this.explodeTarget
    }

    // 2) 运动时间推进
    if (this.playing) {
      this.motionTime += delta * this.motionSpeed
      this.applyMotions()
    }

    // 3) 每个零件的爆炸系数（含装配 tween）
    let needsExplode = false
    for (const unit of this.unitList) {
      if (unit.tween) {
        const progress = Math.min(1, (now - unit.tween.start) / unit.tween.duration)
        unit.factor = unit.tween.from + (unit.tween.to - unit.tween.from) * easeInOut(progress)
        if (progress >= 1) {
          unit.factor = unit.tween.to
          unit.tween = null
          // 回位到 0 的零件锁定在原位，不再被滑块重新弹开
          if (unit.factor === 0) unit.assembledDone = true
        }
        needsExplode = true
      } else if (!unit.assembledDone && unit.factor !== this.explodeCurrent) {
        unit.factor = this.explodeCurrent
        needsExplode = true
      }
    }
    if (needsExplode) this.applyExplode()

    // 4) 相机 tween
    if (this.camTween) {
      const progress = Math.min(1, (now - this.camTween.start) / CAMERA_TWEEN_MS)
      const eased = easeInOut(progress)
      this.camera.position.lerpVectors(this.camTween.from, this.camTween.to, eased)
      this.controls.target.lerpVectors(this.camTween.fromTarget, this.camTween.toTarget, eased)
      if (progress >= 1) this.camTween = null
    }

    this.controls.update()
    this.renderer.render(this.scene, this.camera)
  }

  /**
   * 把爆炸位移写进节点 position（与公转偏移合成）。
   *
   * 位移方向是世界方向，必须转到节点**父空间**才能直接加到 position 上
   * （否则父级旋转后零件会跑偏）。系数为 0 时 position 精确等于原始值。
   */
  private applyExplode(): void {
    if (!this.root) return
    this.root.updateMatrixWorld(true)
    const parentQuaternion = new THREE.Quaternion()

    for (const unit of this.unitList) {
      const parent = unit.node.parent
      unit.explodeOffset.set(0, 0, 0)
      if (unit.factor > 0 && parent) {
        // distance 是模型局部单位；方向从世界转到父空间，父级缩放会自然带动它，
        // 所以爆炸间距始终与模型同比例。
        parent.getWorldQuaternion(parentQuaternion)
        const direction = unit.directionWorld
          .clone()
          .applyQuaternion(parentQuaternion.clone().invert())
        direction.multiplyScalar(unit.distance * unit.factor)
        unit.explodeOffset.copy(direction)
      }
    }
    this.applyPositions()
  }

  // ------------------------------------------------------------------
  // 快照（验收 / 调试用）
  // ------------------------------------------------------------------

  snapshot(): ViewerSnapshot {
    const nodes: ViewerSnapshot['nodes'] = []
    for (const unit of this.unitList) {
      nodes.push({
        name: unit.name,
        position: unit.node.position.toArray() as Vec3,
        quaternion: unit.node.quaternion.toArray() as Vec4,
        rotation: [unit.node.rotation.x, unit.node.rotation.y, unit.node.rotation.z],
      })
    }
    return {
      explode: this.explodeCurrent,
      playing: this.playing,
      nodes,
    }
  }

  /**
   * 当前场景里各材质的 PBR 参数（只读，供验收"材质是否统一"）。
   *
   * 与 ``unifyMaterials`` 配套：那个方法负责统一，这个负责让人核。
   */
  materialInfo(): Array<{ type: string; metalness: number; roughness: number; color: string; hasMap: boolean }> {
    const out: Array<{ type: string; metalness: number; roughness: number; color: string; hasMap: boolean }> = []
    if (!this.root) return out
    const seen = new Set<THREE.Material>()
    this.root.traverse((child) => {
      const mesh = child as THREE.Mesh
      if (!mesh.isMesh || !mesh.material) return
      const materials = Array.isArray(mesh.material) ? mesh.material : [mesh.material]
      for (const material of materials) {
        if (!material || seen.has(material)) continue
        seen.add(material)
        const standard = material as THREE.MeshStandardMaterial
        out.push({
          type: material.type,
          metalness: standard.metalness ?? -1,
          roughness: standard.roughness ?? -1,
          color: standard.color ? `#${standard.color.getHexString()}` : '',
          hasMap: Boolean(standard.map),
        })
      }
    })
    return out
  }

  /** 供验收/诊断：Three.js 侧当前占用的 GPU 资源计数（切换模型后应回落）。 */
  memoryInfo(): { geometries: number; textures: number; programs: number } {
    return {
      geometries: this.renderer.info.memory.geometries,
      textures: this.renderer.info.memory.textures,
      programs: this.renderer.info.programs?.length ?? 0,
    }
  }

  homeSnapshot(): Array<{ name: string; position: Vec3 }> {
    return this.unitList.map((unit) => ({
      name: unit.name,
      position: unit.home.toArray() as Vec3,
    }))
  }

  // ------------------------------------------------------------------
  // 资源释放
  // ------------------------------------------------------------------

  private emit(text: string, kind: 'info' | 'warn' | 'error'): void {
    this.options.onStatus?.(text, kind)
  }

  private disposeObject(root: THREE.Object3D): void {
    root.traverse((node) => {
      const mesh = node as THREE.Mesh
      if (mesh.geometry) mesh.geometry.dispose()
      const materials = Array.isArray(mesh.material) ? mesh.material : [mesh.material]
      for (const material of materials) {
        if (!material) continue
        for (const value of Object.values(material as unknown as Record<string, unknown>)) {
          if (value && typeof value === 'object' && 'isTexture' in value) {
            ;(value as THREE.Texture).dispose()
          }
        }
        material.dispose()
      }
    })
  }

  private disposeModel(): void {
    this.clearHighlight()
    this.motions = []
    this.pathMotions = []
    this.units.clear()
    this.unitList = []
    this.assemblyQueue = []
    if (this.root) {
      this.scene.remove(this.root)
      this.disposeObject(this.root)
      this.root = null
    }
  }

  dispose(): void {
    this.disposed = true
    cancelAnimationFrame(this.frameId)
    this.renderer.domElement.removeEventListener('pointerdown', this.handlePointerDown)
    this.renderer.domElement.removeEventListener('pointerup', this.handlePointerUp)
    this.resizeObserver?.disconnect()
    this.resizeObserver = null
    this.scene.environment = null
    this.envTexture.dispose()
    this.pmrem.dispose()
    this.disposeModel()
    for (const axis of ['x', 'y', 'z'] as const) {
      const part = this.datumParts[axis]
      if (!part) continue
      part.mesh.geometry.dispose()
      ;(part.mesh.material as THREE.Material).dispose()
      part.edge.geometry.dispose()
      ;(part.edge.material as THREE.Material).dispose()
    }
    this.controls.dispose()
    this.renderer.dispose()
    this.renderer.forceContextLoss()
    if (this.renderer.domElement.parentNode) {
      this.renderer.domElement.parentNode.removeChild(this.renderer.domElement)
    }
  }
}
