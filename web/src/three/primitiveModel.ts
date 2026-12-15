/**
 * 参数化图元模型（primitive model）—— 声明式 JSON → three.js 场景。
 *
 * 为什么要有这一层：GLB 是 CAD 导出的二进制网格，不透明、不可调参、单个 MB 级；
 * 而机械原理/机械设计的教学模型（四杆机构、齿轮系、轴承、螺纹连接）全是标准件式
 * 结构，用十几行 JSON 就能描述，还自带齿数、模数、压力角这些教学参数。
 * 本模块把这段 JSON 变成与 ``parseGlb`` 同构的 ``THREE.Object3D`` 树，
 * 于是查看器已有的零件树 / 爆炸 / 装配 / 取景逻辑一行都不用改。
 *
 * 与 GLB 路径的约定保持一致：
 * - 场景单位为「归一化」：整体包围盒最大边 = 1.0（与 GLB 资产同一套）；
 * - 几何以零件自身包围盒中心为原点，装配位置写节点 position（运动绕节点原点转）；
 * - 机构平面为 XY，回转轴为 Z（与既有 STL 资产实测一致）。
 *
 * 运动学不在这里：约束图与 Newton 求解器见 ``kinematics.ts``。本文件只负责
 * 把参数化 JSON 变成场景树，几何层与求解层解耦后，新增机构不必再改几何代码。
 */

import * as THREE from 'three'
import type { Vec3 } from './assemblyModel'
import type { MechanismSpec } from './kinematics'

// ---------------------------------------------------------------------------
// 类型
// ---------------------------------------------------------------------------

export type PrimitiveAxis = 'x' | 'y' | 'z'

interface BaseGeometry {
  /** 零件自身坐标系下的中心偏移（mm） */
  center?: Vec3
}

export interface BoxGeometry extends BaseGeometry {
  type: 'box'
  size: Vec3
  chamfer?: number
}

export interface CylinderGeometry extends BaseGeometry {
  type: 'cylinder'
  radius: number
  height: number
  /** 圆柱自身轴向，默认 z（机构平面为 XY，圆盘/齿轮平放） */
  axis?: PrimitiveAxis
  segments?: number
}

export interface TubeGeometry extends BaseGeometry {
  type: 'tube'
  outer: number
  inner: number
  height: number
  axis?: PrimitiveAxis
}

/** 槽钢：web 腹板 + 两片 flange 翼缘 */
export interface ChannelGeometry extends BaseGeometry {
  type: 'channel'
  height: number
  flange: number
  web: number
  thickness: number
  length: number
  /** 长度方向，默认 x */
  axis?: PrimitiveAxis
}

/** 螺纹紧固件：杆 + 头（教学示意，不做真实螺旋） */
export interface ScrewGeometry extends BaseGeometry {
  type: 'screw'
  radius: number
  length: number
  headRadius?: number
  headHeight?: number
  axis?: PrimitiveAxis
}

/** 深沟球轴承：内外圈 + 均布滚珠 */
export interface BearingGeometry extends BaseGeometry {
  type: 'bearing'
  outer: number
  inner: number
  width: number
  balls?: number
  axis?: PrimitiveAxis
}

/** 2D 轮廓拉伸/旋转：齿轮、凸轮、不规则板件 */
export interface ProfileGeometry extends BaseGeometry {
  type: 'profile'
  /** XY 平面多边形（mm），自动闭合 */
  points: Array<[number, number]>
  extrude?: number
  /** 绕 Y 轴旋转（度） */
  revolve?: number
  segments?: number
}

export interface AssemblyGeometry extends BaseGeometry {
  type: 'assembly'
  children: PrimitivePart[]
}

export type PrimitiveGeometry =
  | BoxGeometry
  | CylinderGeometry
  | TubeGeometry
  | ChannelGeometry
  | ScrewGeometry
  | BearingGeometry
  | ProfileGeometry
  | AssemblyGeometry

export interface PrimitivePart {
  id: string
  /** 中文显示名（零件清单用） */
  name?: string
  /** 装配位置（mm，父级坐标系） */
  position?: Vec3
  /** 装配姿态（度，绕 x/y/z） */
  rotation?: Vec3
  /** 材料键，见 MATERIALS */
  material?: string
  geometry: PrimitiveGeometry
}

export interface PrimitiveModel {
  unit: 'mm'
  root: PrimitivePart
}

// ---------------------------------------------------------------------------
// 材料
// ---------------------------------------------------------------------------

export const MATERIALS: Record<string, { color: number; metallic: number; roughness: number; label: string }> = {
  q235: { color: 0x8a9099, metallic: 0.75, roughness: 0.45, label: 'Q235 碳钢' },
  q345: { color: 0x7d8590, metallic: 0.78, roughness: 0.4, label: 'Q345 低合金钢' },
  steel45: { color: 0x6f7883, metallic: 0.8, roughness: 0.35, label: '45 钢' },
  ht250: { color: 0x5b5f66, metallic: 0.6, roughness: 0.7, label: 'HT250 灰铸铁' },
  castAl: { color: 0xc3ccd6, metallic: 0.7, roughness: 0.3, label: '铸造铝合金' },
  bronze: { color: 0xb87333, metallic: 0.85, roughness: 0.28, label: '青铜' },
  nylon: { color: 0xe8e2d4, metallic: 0.05, roughness: 0.85, label: '尼龙' },
  default: { color: 0x9aa3ad, metallic: 0.5, roughness: 0.5, label: '未指定' },
}

function materialOf(key: string | undefined): THREE.MeshStandardMaterial {
  const spec = MATERIALS[key ?? ''] ?? MATERIALS.default
  return new THREE.MeshStandardMaterial({
    color: spec.color,
    metalness: spec.metallic,
    roughness: spec.roughness,
  })
}

// ---------------------------------------------------------------------------
// 几何构建
// ---------------------------------------------------------------------------

const AXIS_QUAT: Record<PrimitiveAxis, THREE.Euler> = {
  // three.js 的 Cylinder/Lathe 默认沿 Y；统一旋转到目标轴
  x: new THREE.Euler(0, 0, -Math.PI / 2),
  y: new THREE.Euler(0, 0, 0),
  z: new THREE.Euler(Math.PI / 2, 0, 0),
}

function applyAxis(geometry: THREE.BufferGeometry, axis: PrimitiveAxis | undefined): THREE.BufferGeometry {
  if (axis && axis !== 'y') {
    geometry.applyQuaternion(new THREE.Quaternion().setFromEuler(AXIS_QUAT[axis]))
  }
  return geometry
}

/** 手工合并（不引 BufferGeometryUtils，减少依赖面）。 */
function mergeSimple(parts: THREE.BufferGeometry[]): THREE.BufferGeometry {
  // Box/Cylinder/Sphere 都是 indexed geometry；直接拷 position 数组会把
  // 顶点当成“未展开的共享顶点”，三角形索引丢失。先 toNonIndexed 展开再合并。
  const expanded = parts.map((p) => (p.index ? p.toNonIndexed() : p))
  let count = 0
  for (const p of expanded) count += p.attributes.position.count
  const positions = new Float32Array(count * 3)
  const normals = new Float32Array(count * 3)
  const uvs = new Float32Array(count * 2)
  let offset = 0
  for (const p of expanded) {
    positions.set(p.attributes.position.array as Float32Array, offset * 3)
    if (p.attributes.normal) normals.set(p.attributes.normal.array as Float32Array, offset * 3)
    if (p.attributes.uv) uvs.set(p.attributes.uv.array as Float32Array, offset * 2)
    offset += p.attributes.position.count
  }
  const merged = new THREE.BufferGeometry()
  merged.setAttribute('position', new THREE.BufferAttribute(positions, 3))
  merged.setAttribute('normal', new THREE.BufferAttribute(normals, 3))
  merged.setAttribute('uv', new THREE.BufferAttribute(uvs, 2))
  for (const p of expanded) p.dispose()
  for (const p of parts) {
    if (!expanded.includes(p)) p.dispose()
  }
  return merged
}

function tubeGeometry(outer: number, inner: number, height: number, axis: PrimitiveAxis | undefined): THREE.BufferGeometry {
  const rO = outer / 2
  const rI = inner / 2
  const h = height / 2
  const pts: THREE.Vector2[] =
    rI > 1e-6
      ? [new THREE.Vector2(rI, -h), new THREE.Vector2(rO, -h), new THREE.Vector2(rO, h), new THREE.Vector2(rI, h)]
      : [new THREE.Vector2(0, -h), new THREE.Vector2(rO, -h), new THREE.Vector2(rO, h), new THREE.Vector2(0, h)]
  return applyAxis(new THREE.LatheGeometry(pts, 48), axis)
}

function channelGeometry(g: ChannelGeometry): THREE.BufferGeometry {
  const web = new THREE.BoxGeometry(g.web, g.height, g.length)
  const flangeGeo = new THREE.BoxGeometry(g.flange, g.thickness, g.length)
  const left = flangeGeo.clone().translate(-(g.web + g.flange) / 2, (g.height - g.thickness) / 2, 0)
  const right = flangeGeo.clone().translate((g.web + g.flange) / 2, (g.height - g.thickness) / 2, 0)
  return mergeSimple([web, left, right])
}

function screwGeometry(g: ScrewGeometry): THREE.BufferGeometry {
  const headR = g.headRadius ?? g.radius * 1.6
  const headH = g.headHeight ?? g.radius * 1.2
  const shank = new THREE.CylinderGeometry(g.radius, g.radius, g.length, 24)
  const head = new THREE.CylinderGeometry(headR, headR, headH, 24)
  shank.translate(0, g.length / 2, 0)
  head.translate(0, -headH / 2, 0)
  return mergeSimple([shank, head])
}

function bearingGeometry(g: BearingGeometry): THREE.BufferGeometry {
  const rO = g.outer / 2
  const rI = g.inner / 2
  const wall = Math.max(1.5, (rO - rI) * 0.35)
  const parts: THREE.BufferGeometry[] = [
    tubeGeometry(g.outer, (rO - wall) * 2, g.width, 'y'),
    tubeGeometry((rI + wall) * 2, g.inner, g.width, 'y'),
  ]
  const balls = g.balls ?? 8
  const rBall = Math.max(1.2, (rO - rI) * 0.32)
  const rPitch = (rO + rI) / 2
  for (let i = 0; i < balls; i += 1) {
    const a = (i / balls) * Math.PI * 2
    const ball = new THREE.SphereGeometry(rBall, 14, 10)
    ball.translate(Math.cos(a) * rPitch, 0, Math.sin(a) * rPitch)
    parts.push(ball)
  }
  return applyAxis(mergeSimple(parts), g.axis ?? 'z')
}

function profileGeometry(g: ProfileGeometry): THREE.BufferGeometry {
  const shape = new THREE.Shape()
  g.points.forEach(([x, y], i) => {
    if (i === 0) shape.moveTo(x, y)
    else shape.lineTo(x, y)
  })
  shape.closePath()
  if (g.revolve && g.revolve > 0) {
    return new THREE.LatheGeometry(
      g.points.map(([x, y]) => new THREE.Vector2(Math.max(x, 1e-4), y)),
      g.segments ?? 48,
      0,
      (g.revolve * Math.PI) / 180,
    )
  }
  return new THREE.ExtrudeGeometry(shape, { depth: g.extrude ?? 10, bevelEnabled: false, curveSegments: 8 })
}

function buildGeometry(g: PrimitiveGeometry): THREE.BufferGeometry {
  let geo: THREE.BufferGeometry
  switch (g.type) {
    case 'box':
      geo = new THREE.BoxGeometry(g.size[0], g.size[1], g.size[2])
      break
    case 'cylinder':
      geo = applyAxis(new THREE.CylinderGeometry(g.radius, g.radius, g.height, g.segments ?? 48), g.axis ?? 'z')
      break
    case 'tube':
      geo = tubeGeometry(g.outer, g.inner, g.height, g.axis ?? 'z')
      break
    case 'channel':
      geo = channelGeometry(g)
      break
    case 'screw':
      geo = applyAxis(screwGeometry(g), g.axis ?? 'z')
      break
    case 'bearing':
      geo = bearingGeometry(g)
      break
    case 'profile':
      geo = profileGeometry(g)
      break
    case 'assembly':
      throw new Error('assembly 不是叶子几何，不应直接构建')
    default: {
      const never: never = g
      throw new Error(`未知图元类型：${JSON.stringify(never)}`)
    }
  }
  if (g.center) geo.translate(g.center[0], g.center[1], g.center[2])
  geo.computeBoundingBox()
  return geo
}

// ---------------------------------------------------------------------------
// 树构建 + 归一化
// ---------------------------------------------------------------------------

function buildNode(part: PrimitivePart): THREE.Object3D {
  if (part.geometry.type === 'assembly') {
    // 组合件：建一个 group 节点承载子件
    const node = new THREE.Object3D()
    node.name = part.id
    if (part.position) node.position.set(part.position[0], part.position[1], part.position[2])
    if (part.rotation) {
      node.rotation.set(
        (part.rotation[0] * Math.PI) / 180,
        (part.rotation[1] * Math.PI) / 180,
        (part.rotation[2] * Math.PI) / 180,
      )
    }
    for (const child of part.geometry.children) node.add(buildNode(child))
    return node
  }
  // 叶子件：mesh 自己就是节点，不要再套一层同名包装。
  // 套了会让 partList() 把「包装节点」和「里面的 mesh」各算一次，零件清单出现重复行。
  const mesh = new THREE.Mesh(buildGeometry(part.geometry), materialOf(part.material))
  mesh.name = part.id
  if (part.position) mesh.position.set(part.position[0], part.position[1], part.position[2])
  if (part.rotation) {
    mesh.rotation.set(
      (part.rotation[0] * Math.PI) / 180,
      (part.rotation[1] * Math.PI) / 180,
      (part.rotation[2] * Math.PI) / 180,
    )
  }
  return mesh
}

export interface PrimitiveBuildResult {
  root: THREE.Object3D
  /** 归一化系数（mm → 场景单位） */
  scale: number
}

/**
 * 构建图元场景并归一化（与 GLB 同一套约定）。
 *
 * 顺序很重要：先在 mm 下建好整棵树、量出包围盒，再把几何与所有节点位置
 * 同乘 ``1/maxDim``。若先缩放几何后建树，节点位置与几何会脱钩。
 */
/**
 * manifest 结构校验（B8/S13）。
 *
 * 没有这层校验时，很多错误会**静默产出不可见模型**：根节点没有任何可渲染几何时
 * Box3 为空 → scale = 1/Infinity = 0 → 全部几何缩成 0，画面空白而 UI 报"模型已加载"。
 * 这类失败最难排查，所以在这里一次性拦掉。
 */
function validatePrimitiveModel(model: PrimitiveModel): void {
  if (model.unit !== 'mm') {
    throw new Error(
      `primitive.unit 必须是 'mm'（当前是 ${JSON.stringify(model.unit)}）：`
      + `几何尺寸与 manifest 坐标都按毫米声明，单位错了会静默错 10 倍`,
    )
  }

  let meshes = 0
  const walk = (node: PrimitivePart, path: string): void => {
    const at = path ? `${path}.${node.id}` : node.id
    for (const key of ['position', 'center', 'size'] as const) {
      const g = node.geometry as unknown as Record<string, unknown> | undefined
      const v = g?.[key] ?? (node as unknown as Record<string, unknown>)[key]
      if (v === undefined) continue
      if (!Array.isArray(v) || v.length < 3 || v.some((x) => typeof x !== 'number' || !Number.isFinite(x))) {
        throw new Error(`${at}: ${key} 必须是 3 个有限数字，收到 ${JSON.stringify(v)}`)
      }
    }
    const g = node.geometry as PrimitiveGeometry | undefined
    if (!g) throw new Error(`${at}: 缺少 geometry`)
    if (g.type === 'assembly') {
      const children = g.children
      if (!Array.isArray(children) || !children.length) {
        throw new Error(`${at}: assembly 的 children 为空——整个模型没有任何可渲染几何`)
      }
      for (const ch of children) walk(ch, at)
      return
    }
    meshes += 1
    const rec = g as unknown as Record<string, unknown>
    for (const key of ['radius', 'height'] as const) {
      const v = rec[key]
      if (v !== undefined && (typeof v !== 'number' || !Number.isFinite(v) || v <= 0)) {
        throw new Error(`${at}: ${key} 必须是正数，收到 ${JSON.stringify(v)}`)
      }
    }
    const size = rec.size as number[] | undefined
    if (size && size.some((x) => typeof x !== 'number' || !Number.isFinite(x) || x <= 0)) {
      throw new Error(`${at}: size 必须全为正数，收到 ${JSON.stringify(size)}`)
    }
    if (rec.type === 'profile') {
      const pts = rec.points as unknown[] | undefined
      if (!Array.isArray(pts) || pts.length < 3) {
        throw new Error(`${at}: profile.points 至少 3 个点，收到 ${JSON.stringify(pts)}`)
      }
    }
    if (rec.type === 'tube') {
      const inner = rec.inner as number | undefined
      const outer = rec.outer as number | undefined
      if (inner !== undefined && outer !== undefined && outer <= inner) {
        throw new Error(`${at}: tube.outer (${outer}) 必须大于 inner (${inner})`)
      }
    }
  }
  walk(model.root, '')
  if (!meshes) throw new Error('primitive 根节点下没有任何图元：请至少给一个 box/cylinder/profile 等')
}

export function buildPrimitiveModel(model: PrimitiveModel): PrimitiveBuildResult {
  validatePrimitiveModel(model)

  const root = buildNode(model.root)
  root.updateMatrixWorld(true)

  const box = new THREE.Box3().setFromObject(root)
  if (box.isEmpty()) {
    throw new Error('primitive 根节点没有可渲染几何（包围盒为空）：请检查 geometry 是否写对')
  }
  const size = box.getSize(new THREE.Vector3())
  const maxDim = Math.max(size.x, size.y, size.z) || 1
  const scale = 1 / maxDim

  // 归一化：几何与所有节点位置统一乘 scale（不平移，模型可不在原点；
  // 查看器的 frameObject() 以包围盒中心为视点目标，观感上仍是居中的）
  root.traverse((obj) => {
    const mesh = obj as THREE.Mesh
    if (mesh.isMesh && mesh.geometry) mesh.geometry.scale(scale, scale, scale)
    obj.position.multiplyScalar(scale)
  })
  root.position.set(0, 0, 0)
  root.updateMatrixWorld(true)
  return { root, scale }
}

// ---------------------------------------------------------------------------
// 参数化曲柄滑块机构（虚拟实验几何参数化）
// ---------------------------------------------------------------------------

export interface CrankSliderGeometry {
  crankLength: number
  rodLength: number
  sliderLength: number
  sliderHeight: number
}

export const DEFAULT_CRANK_SLIDER_GEOMETRY: CrankSliderGeometry = {
  crankLength: 140,
  rodLength: 360,
  sliderLength: 80,
  sliderHeight: 50,
}

/** 对心曲柄滑块可整周转动条件：连杆长于曲柄。返回可读错误或 null。 */
export function crankSliderGeometryError(geometry: CrankSliderGeometry): string | null {
  const values = [
    geometry.crankLength,
    geometry.rodLength,
    geometry.sliderLength,
    geometry.sliderHeight,
  ]
  if (values.some((v) => !Number.isFinite(v) || v <= 0)) {
    return '几何参数必须为正数'
  }
  if (geometry.rodLength <= geometry.crankLength + 1e-6) {
    return '当前连杆长度和曲柄长度组合无法形成有效的完整运动周期（需连杆长度 > 曲柄长度）'
  }
  return null
}

/**
 * 由几何参数生成曲柄滑块 primitive（毫米）。
 * 节点位置与销孔坐标和 ``buildCrankSliderKinematics`` 使用同一组公式，
 * 保证重建的几何与约束图一致。
 */
export function buildCrankSliderPrimitive(geometry: CrankSliderGeometry): PrimitiveModel {
  const { crankLength: r, rodLength: l, sliderLength: sw, sliderHeight: sh } = geometry
  const xMin = -160
  const xMax = r + l + sw / 2 + 100
  const total = xMax - xMin
  const cx = (xMin + xMax) / 2
  const root: PrimitivePart = {
    id: 'crank_slider',
    geometry: {
      type: 'assembly',
      children: [
        {
          id: '机架与导轨',
          name: '机架与导轨',
          material: 'ht250',
          position: [0, 0, 0],
          geometry: {
            type: 'assembly',
            children: [
              {
                id: 'frame_base',
                geometry: { type: 'box', size: [total, 22, 18], center: [cx, -26, 0] },
              },
              {
                id: 'frame_pivot_boss',
                geometry: { type: 'cylinder', radius: 34, height: 26, axis: 'z', center: [0, 0, 0] },
              },
            ],
          },
        },
        {
          id: '曲柄',
          name: '曲柄',
          material: 'steel45',
          position: [0, 0, 2],
          geometry: {
            type: 'assembly',
            children: [
              {
                id: 'crank_hub',
                geometry: { type: 'cylinder', radius: 30, height: 26, axis: 'z', center: [0, 0, 0] },
              },
              {
                id: 'crank_arm',
                geometry: { type: 'box', size: [r + 36, 20, 14], center: [r / 2, 0, 0] },
              },
              {
                id: 'crank_pin',
                geometry: { type: 'cylinder', radius: 11, height: 28, axis: 'z', center: [r, 0, 0] },
              },
            ],
          },
        },
        {
          id: '连杆',
          name: '连杆',
          material: 'castAl',
          position: [r, 0, 10],
          geometry: {
            type: 'assembly',
            children: [
              {
                id: 'rod_body',
                geometry: { type: 'box', size: [l, 18, 12], center: [l / 2, 0, 0] },
              },
              {
                id: 'rod_pin_b',
                geometry: { type: 'cylinder', radius: 12, height: 26, axis: 'z', center: [0, 0, 0] },
              },
              {
                id: 'rod_pin_c',
                geometry: { type: 'cylinder', radius: 12, height: 26, axis: 'z', center: [l, 0, 0] },
              },
            ],
          },
        },
        {
          id: '滑块',
          name: '滑块',
          material: 'bronze',
          position: [r + l, 0, 18],
          geometry: {
            type: 'assembly',
            children: [
              {
                id: 'slider_block',
                geometry: { type: 'box', size: [sw, sh, 24], center: [0, 0, 0] },
              },
              {
                id: 'slider_pin',
                geometry: { type: 'cylinder', radius: 10, height: 30, axis: 'z', center: [0, 0, 0] },
              },
            ],
          },
        },
      ],
    },
  }
  return { unit: 'mm', root }
}

/** 与几何同源的曲柄滑块约束图（points 毫米，绕 Z 平面求解）。 */
export function buildCrankSliderKinematics(geometry: CrankSliderGeometry): MechanismSpec {
  const { crankLength: r, rodLength: l } = geometry
  return {
    bodies: [
      { id: 'crank', node: '曲柄' },
      { id: 'rod', node: '连杆' },
      { id: 'slider', node: '滑块' },
      { id: 'frame', node: '机架与导轨', ground: true },
    ],
    points: {
      crank: { A: [0, 0, 0], B: [r, 0, 0] },
      rod: { B: [r, 0, 0], C: [r + l, 0, 0] },
      slider: { C: [r + l, 0, 0] },
      frame: { A: [0, 0, 0] },
    },
    constraints: [
      { type: 'revolute', a: 'frame.A', b: 'crank.A' },
      { type: 'revolute', a: 'crank.B', b: 'rod.B' },
      { type: 'revolute', a: 'rod.C', b: 'slider.C' },
      {
        type: 'prismatic',
        body: 'slider',
        point: 'C',
        line: { through: [r + l, 0, 0], axis: [1, 0, 0] },
      },
    ],
    drivers: [{ type: 'angle', body: 'crank', rpm: 40 }],
  }
}

/** 生成完整 manifest（保留原 manifest 的节点/爆炸/装配声明，仅替换几何与约束图）。 */
export function rebuildCrankSliderManifest(
  base: Record<string, unknown>,
  geometry: CrankSliderGeometry,
): Record<string, unknown> {
  return {
    ...base,
    primitive: buildCrankSliderPrimitive(geometry),
    kinematics: buildCrankSliderKinematics(geometry),
  }
}
