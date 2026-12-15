/**
 * 浏览器端几何参数化（GLB 四杆机构轴向缩放 + primitive 重建共用的数据逻辑）。
 * 所有尺寸均在 manifest 的毫米坐标里计算（与 kinematics.points 同源）。
 */
import type { GeometrySpec, Vec3 } from './assemblyModel'
import type { MechanismSpec } from './kinematics'
import {
  DEFAULT_CRANK_SLIDER_GEOMETRY,
  buildCrankSliderKinematics,
  buildCrankSliderPrimitive,
  crankSliderGeometryError,
  type CrankSliderGeometry,
  type PrimitiveModel,
} from './primitiveModel'

export interface GeometryLinkRuntime {
  id: string
  body: string
  node: string
  /** 固定铰点（落在机架上那端）目标坐标（mm） */
  pivot: [number, number]
  /** 动铰点（另一端）目标坐标（mm） */
  tip: [number, number]
  sourcePivot: Vec3
  sourceTip: Vec3
  sourceLength: number
  length: number
}

export interface FourBarSolved {
  links: GeometryLinkRuntime[]
  points: Record<string, Record<string, Vec3>>
  /** 机架两固定铰点当前坐标（mm，按 frame 点名） */
  frame: Record<string, [number, number]>
}

export type FourBarResult =
  | { ok: true; solved: FourBarSolved }
  | { ok: false; error: string }

function valueOf(values: Record<string, number>, key: string, fallback: number): number {
  const value = values[key]
  return typeof value === 'number' && Number.isFinite(value) ? value : fallback
}

export function parameterValueMap(
  spec: GeometrySpec,
  values: Record<string, number>,
): Record<string, number> {
  const out: Record<string, number> = {}
  for (const parameter of spec.parameters ?? []) {
    out[parameter.key] = valueOf(values, parameter.key, parameter.default)
  }
  return out
}

/** 四杆当前有效参数（用于把已应用几何回填面板）。 */
export function fourBarAppliedValues(spec: GeometrySpec): Record<string, number> {
  const out: Record<string, number> = {}
  for (const link of spec.links ?? []) {
    const parameter = (spec.parameters ?? []).find((item) => item.key === link.parameter)
    if (parameter) out[parameter.key] = link.length
    else if (link.parameter) out[link.parameter] = link.source_length
  }
  for (const parameter of spec.parameters ?? []) {
    if (!(parameter.key in out)) out[parameter.key] = parameter.default
  }
  return out
}

function samePoint(a: [number, number], b: [number, number], eps = 0.75): boolean {
  return Math.hypot(a[0] - b[0], a[1] - b[1]) < eps
}

function cross2(ax: number, ay: number, bx: number, by: number): number {
  return ax * by - ay * bx
}

/**
 * 四杆机构（曲柄摇杆 / 双曲柄）几何求解。
 *
 * - links 顺序固定 [主动连架杆, 连杆, 从动连架杆]，source_pivot -> source_tip
 *   表示源几何的「固定铰 -> 动铰」端点（mm）。
 * - 机架锚点直接取源 kinematics.points 的 ground body 上位于 source_pivot 的点。
 * - input_angle_deg 描述「新几何建模位姿（驱动角 0）」的主动杆方向，默认 0°
 *   （主动杆沿 +X，与曲柄滑块/源四杆的求解器约定一致）。
 * - branch：1 表示与源建模姿态同侧（源 C 点在源 B->D 连线哪侧，新 C 点就在新
 *   B->D 连线的同一侧），-1 为镜像分支；与源位姿具体朝向无关。
 */
export function solveFourBarGeometry(
  spec: GeometrySpec,
  manifestKinematics: MechanismSpec,
  values: Record<string, number>,
  fromAppliedTargets = false,
): FourBarResult {
  const linksSpec = spec.links ?? []
  if (linksSpec.length !== 3) {
    return { ok: false, error: 'geometry.links 必须包含三根可动杆' }
  }
  const labels: Record<string, string> = {}
  for (const parameter of spec.parameters ?? []) {
    labels[parameter.key] = parameter.label || parameter.key
  }
  const lengths: number[] = []
  for (const link of linksSpec) {
    const parameter = (spec.parameters ?? []).find((item) => item.key === link.parameter)
    const value = link.parameter
      ? valueOf(values, link.parameter, parameter?.default ?? link.source_length)
      : (fromAppliedTargets ? link.length : link.source_length)
    if (!Number.isFinite(value) || value <= 0) {
      return { ok: false, error: `${labels[link.parameter ?? link.id] ?? link.id} 必须大于 0` }
    }
    lengths.push(value)
  }

  const crankSpec = linksSpec[0]
  const couplerSpec = linksSpec[1]
  const followerSpec = linksSpec[2]
  const groundBody = manifestKinematics.bodies.find((body) => body.ground)
  const groundId = groundBody?.id ?? 'frame'
  const framePoints = (manifestKinematics.points ?? {})[groundId] ?? {}

  const anchorOnFrame = (
    sourcePivot: Vec3,
    label: string,
  ): { ok: true; p: [number, number] } | { ok: false; error: string } => {
    // 机架上的固定铰点取源 kinematics.points 里与 source_pivot 重合的点。
    // 注意：新几何应用后 frame 点不会移动（机架不缩放），所以固定铰仍用源坐标。
    for (const point of Object.values(framePoints)) {
      if (
        Array.isArray(point) &&
        point.length >= 2 &&
        samePoint([point[0], point[1]], [sourcePivot[0], sourcePivot[1]])
      ) {
        return { ok: true, p: [point[0], point[1]] }
      }
    }
    return { ok: false, error: `${label} 的固定铰点未落在 manifest.kinematics 的机架点上` }
  }
  const crankAnchor = anchorOnFrame(crankSpec.source_pivot, crankSpec.id)
  if (!crankAnchor.ok) return crankAnchor
  const followerAnchor = anchorOnFrame(followerSpec.source_pivot, followerSpec.id)
  if (!followerAnchor.ok) return followerAnchor
  const A = crankAnchor.p
  const D = followerAnchor.p
  const frameLength = Math.hypot(A[0] - D[0], A[1] - D[1])
  if (frameLength <= 0) return { ok: false, error: '机架两固定铰点重合' }

  const r1 = lengths[0]
  const r2 = lengths[1]
  const r3 = lengths[2]
  const mode = spec.mode === 'double_crank' ? 'double_crank' : 'crank_rocker'

  // 1) Grashof：最短杆 + 最长杆 <= 其余两杆之和；曲柄摇杆最短杆是曲柄，双曲柄最短杆是机架
  if (mode === 'crank_rocker') {
    if (r1 > Math.min(r2, r3, frameLength) + 1e-9) {
      return { ok: false, error: '曲柄摇杆机构要求曲柄是最短杆（曲柄长度必须不大于连杆、摇杆和机架）' }
    }
    const longest = Math.max(r2, r3, frameLength)
    const sumOthers = r2 + r3 + frameLength - longest
    if (r1 + longest > sumOthers + 1e-6) {
      return {
        ok: false,
        error: `不满足 Grashof 条件：最短杆 ${r1.toFixed(1)} + 最长杆 ${longest.toFixed(1)} > 其余两杆之和 ${sumOthers.toFixed(1)}，曲柄不能整周转动`,
      }
    }
  } else {
    // 双曲柄：最短杆为机架且满足 Grashof 条件（最短+最长 <= 其余两杆之和）。
    if (frameLength > Math.min(r1, r2, r3) + 1e-9) {
      return { ok: false, error: '双曲柄机构要求机架是最短杆（机架长度必须不大于两连架杆和连杆）' }
    }
    const longest = Math.max(r1, r2, r3)
    const sumOthers = r1 + r2 + r3 - longest
    if (frameLength + longest > sumOthers + 1e-6) {
      return {
        ok: false,
        error: `不满足 Grashof 条件：最短杆 ${frameLength.toFixed(1)} + 最长杆 ${longest.toFixed(1)} > 其余两杆之和 ${sumOthers.toFixed(1)}，两连架杆不能都整周转动`,
      }
    }
  }

  // 2) 整周可装配性：曲柄端 B 到从动固定铰 D 的距离范围 [|f-r1|, f+r1] 必须落在
  //    两圆可交范围 [|r2-r3|, r2+r3] 内。
  const dMin = Math.abs(frameLength - r1)
  const dMax = frameLength + r1
  if (dMax > r2 + r3 + 1e-6) {
    return {
      ok: false,
      error: `无法整周装配：曲柄端最大铰点距 ${dMax.toFixed(1)} > 连杆+从动杆 ${(r2 + r3).toFixed(1)}`,
    }
  }
  if (dMin < Math.abs(r2 - r3) - 1e-6) {
    return {
      ok: false,
      error: `无法整周装配：曲柄端最小铰点距 ${dMin.toFixed(1)} < |连杆-从动杆| ${Math.abs(r2 - r3).toFixed(1)}`,
    }
  }

  // 3) 建模位姿（驱动角 0）：主动杆沿 input_angle_deg 指定的方向（默认 +X）
  const theta = ((spec.input_angle_deg ?? 0) * Math.PI) / 180
  const B: [number, number] = [A[0] + r1 * Math.cos(theta), A[1] + r1 * Math.sin(theta)]
  // 两圆交点：圆心1 = B（半径 r2 连杆），圆心2 = D（半径 r3 从动连架杆）
  const dx = D[0] - B[0]
  const dy = D[1] - B[1]
  const d = Math.hypot(dx, dy)
  if (d < 1e-9) return { ok: false, error: '当前杆长与输入角下两铰点重合，无法装配' }
  const a = (r2 * r2 - r3 * r3 + d * d) / (2 * d)
  const hSq = r2 * r2 - a * a
  if (hSq < -1e-6) return { ok: false, error: '当前杆长组合下两圆无交点，无法装配' }
  const h = Math.sqrt(Math.max(0, hSq))
  const mx = B[0] + (a * dx) / d
  const my = B[1] + (a * dy) / d
  const ox = (-dy * h) / d
  const oy = (dx * h) / d
  const C1: [number, number] = [mx + ox, my + oy]
  const C2: [number, number] = [mx - ox, my - oy]

  // 装配分支：用源位姿中 C 点相对源 B->D 连线的一侧选同侧/镜像
  const sourceB: [number, number] = [crankSpec.source_tip[0], crankSpec.source_tip[1]]
  const sourceC: [number, number] = [followerSpec.source_tip[0], followerSpec.source_tip[1]]
  const sourceSide = cross2(
    D[0] - sourceB[0], D[1] - sourceB[1],
    sourceC[0] - sourceB[0], sourceC[1] - sourceB[1],
  )
  const sideC1 = cross2(D[0] - B[0], D[1] - B[1], C1[0] - B[0], C1[1] - B[1])
  const sameSide = (sourceSide >= 0 && sideC1 >= 0) || (sourceSide < 0 && sideC1 < 0)
  const wantSame = (spec.branch ?? 1) >= 0
  const C = sameSide === wantSame ? C1 : C2

  const links: GeometryLinkRuntime[] = [
    {
      id: crankSpec.id,
      body: crankSpec.body,
      node: crankSpec.node,
      pivot: A,
      tip: B,
      sourcePivot: crankSpec.source_pivot,
      sourceTip: crankSpec.source_tip,
      sourceLength: crankSpec.source_length,
      length: r1,
    },
    {
      id: couplerSpec.id,
      body: couplerSpec.body,
      node: couplerSpec.node,
      pivot: B,
      tip: C,
      sourcePivot: couplerSpec.source_pivot,
      sourceTip: couplerSpec.source_tip,
      sourceLength: couplerSpec.source_length,
      length: r2,
    },
    {
      id: followerSpec.id,
      body: followerSpec.body,
      node: followerSpec.node,
      pivot: D,
      tip: C,
      sourcePivot: followerSpec.source_pivot,
      sourceTip: followerSpec.source_tip,
      sourceLength: followerSpec.source_length,
      length: r3,
    },
  ]

  // 4) 写回 kinematics.points：先在**源点**上匹配每个 body 的两个端点名，再写入新坐标；
  //    共享铰点直接用同一坐标，约束残差严格为 0。
  const sourcePoints = manifestKinematics.points ?? {}
  const points: Record<string, Record<string, Vec3>> = JSON.parse(JSON.stringify(sourcePoints))
  const frame: Record<string, [number, number]> = {}
  for (const [name, coord] of Object.entries(points[groundId] ?? {})) {
    frame[name] = [coord[0], coord[1]]
  }
  // 点名匹配用「上次写回的目标端点」：新 manifest 的 kinematics.points 即上一次的
  // 目标点（首次加载时 target_* 等于 source_*），所以无论第几次热更新都能按最近
  // 坐标找回同一个点名。shared hinge 的点名与坐标完全一致。
  const matchNames = (
    bodyId: string,
    pivotRef: Vec3,
    tipRef: Vec3,
  ): { pivot: string; tip: string } | null => {
    const owned = sourcePoints[bodyId] ?? {}
    let pivotName: string | null = null
    let tipName: string | null = null
    let pivotDist = Infinity
    let tipDist = Infinity
    for (const [name, coord] of Object.entries(owned)) {
      const dp = Math.hypot(coord[0] - pivotRef[0], coord[1] - pivotRef[1])
      const dt = Math.hypot(coord[0] - tipRef[0], coord[1] - tipRef[1])
      if (dp < pivotDist) {
        pivotDist = dp
        pivotName = name
      }
      if (dt < tipDist) {
        tipDist = dt
        tipName = name
      }
    }
    if (!pivotName || !tipName || pivotName === tipName) return null
    return { pivot: pivotName, tip: tipName }
  }
  const crankNames = matchNames(crankSpec.body, crankSpec.target_pivot, crankSpec.target_tip)
  const couplerNames = matchNames(couplerSpec.body, couplerSpec.target_pivot, couplerSpec.target_tip)
  const followerNames = matchNames(followerSpec.body, followerSpec.target_pivot, followerSpec.target_tip)
  if (!crankNames || !couplerNames || !followerNames) {
    return { ok: false, error: 'kinematics.points 中杆件缺少两个端点' }
  }
  const writePoint = (bodyId: string, name: string, coord: [number, number]): void => {
    const existing = points[bodyId]?.[name]
    const z = Array.isArray(existing) && existing.length > 2 ? existing[2] : 0
    points[bodyId] = { ...(points[bodyId] ?? {}), [name]: [coord[0], coord[1], z] }
  }
  writePoint(crankSpec.body, crankNames.pivot, A)
  writePoint(crankSpec.body, crankNames.tip, B)
  writePoint(couplerSpec.body, couplerNames.pivot, B)
  writePoint(couplerSpec.body, couplerNames.tip, C)
  writePoint(followerSpec.body, followerNames.pivot, D)
  writePoint(followerSpec.body, followerNames.tip, C)

  return { ok: true, solved: { links, points, frame } }
}

/** 验证并应用四杆几何参数到 manifest（返回新 manifest，不修改入参）。
 * 同时把新杆长与新铰点写回 geometry.links 的 length/target_*，供 GLB 顶点映射
 * 与下次热更新复用；source_* 永远保持源 GLB 几何。 */
export function rebuildFourBarManifest(
  manifest: Record<string, unknown>,
  spec: GeometrySpec,
  values: Record<string, number>,
): { ok: true; manifest: Record<string, unknown>; solved: FourBarSolved } | { ok: false; error: string } {
  const kinematics = manifest.kinematics as MechanismSpec | undefined
  if (!kinematics) return { ok: false, error: 'manifest 缺少 kinematics，无法重建四杆机构' }
  const result = solveFourBarGeometry(spec, kinematics, values)
  if (!result.ok) return result
  const nextGeometry: GeometrySpec = {
    ...spec,
    links: (spec.links ?? []).map((link, index) => {
      const target = result.solved.links[index]
      return {
        ...link,
        target_pivot: [target.pivot[0], target.pivot[1], link.source_pivot[2] ?? 0],
        target_tip: [target.tip[0], target.tip[1], link.source_tip[2] ?? 0],
        length: target.length,
      }
    }),
  }
  return {
    ok: true,
    solved: result.solved,
    manifest: {
      ...manifest,
      geometry: nextGeometry,
      kinematics: { ...kinematics, points: result.solved.points },
    },
  }
}

export interface LinkTransform2D {
  sourcePivot: [number, number]
  sourceTip: [number, number]
  targetPivot: [number, number]
  targetTip: [number, number]
  axialScale: number
  rotation: number
}

/** 由源/目标铰点（mm）与 mm→场景单位 scale 求杆件刚体+轴向拉伸变换。 */
export function linkTransform(
  sourcePivot: Vec3,
  sourceTip: Vec3,
  targetPivot: [number, number],
  targetTip: [number, number],
  scale: number,
): LinkTransform2D | null {
  const sp: [number, number] = [sourcePivot[0] * scale, sourcePivot[1] * scale]
  const st: [number, number] = [sourceTip[0] * scale, sourceTip[1] * scale]
  const tp: [number, number] = [targetPivot[0] * scale, targetPivot[1] * scale]
  const tt: [number, number] = [targetTip[0] * scale, targetTip[1] * scale]
  const sourceDx = st[0] - sp[0]
  const sourceDy = st[1] - sp[1]
  const targetDx = tt[0] - tp[0]
  const targetDy = tt[1] - tp[1]
  const sourceLen = Math.hypot(sourceDx, sourceDy)
  const targetLen = Math.hypot(targetDx, targetDy)
  if (sourceLen < 1e-9 || targetLen < 1e-9) return null
  return {
    sourcePivot: sp,
    sourceTip: st,
    targetPivot: tp,
    targetTip: tt,
    axialScale: targetLen / sourceLen,
    rotation: Math.atan2(targetDy, targetDx) - Math.atan2(sourceDy, sourceDx),
  }
}

/** 根坐标系的点：沿杆长方向乘以 axialScale、截面不缩放，再旋转平移到新铰点。 */
export function applyLinkTransformToPoint(
  point: [number, number, number],
  transform: LinkTransform2D,
): [number, number, number] {
  const sp = transform.sourcePivot
  const dx = point[0] - sp[0]
  const dy = point[1] - sp[1]
  const sourceLen = Math.hypot(
    transform.sourceTip[0] - sp[0],
    transform.sourceTip[1] - sp[1],
  )
  const ux = (transform.sourceTip[0] - sp[0]) / sourceLen
  const uy = (transform.sourceTip[1] - sp[1]) / sourceLen
  const along = dx * ux + dy * uy
  const perpX = dx - along * ux
  const perpY = dy - along * uy
  const scaledAlong = along * transform.axialScale
  const cos = Math.cos(transform.rotation)
  const sin = Math.sin(transform.rotation)
  const rotatedX = cos * (scaledAlong * ux + perpX) - sin * (scaledAlong * uy + perpY)
  const rotatedY = sin * (scaledAlong * ux + perpX) + cos * (scaledAlong * uy + perpY)
  return [transform.targetPivot[0] + rotatedX, transform.targetPivot[1] + rotatedY, point[2]]
}

/**
 * 法线映射：沿长度轴的缩放系数 s 使 (ux,uy) 方向分量变成 1/s，截面分量不变，
 * 然后旋转 Δ。最终由调用方归一化（必要时对切向分量做加权）。
 */
export function applyLinkTransformNormal(
  normal: [number, number, number],
  transform: LinkTransform2D,
): [number, number, number] {
  const sp = transform.sourcePivot
  const dx = transform.sourceTip[0] - sp[0]
  const dy = transform.sourceTip[1] - sp[1]
  const len = Math.hypot(dx, dy)
  const ux = dx / len
  const uy = dy / len
  const along = normal[0] * ux + normal[1] * uy
  const perpX = normal[0] - along * ux
  const perpY = normal[1] - along * uy
  // 法线按逆变换（余切向量）映射：沿轴分量除以轴向缩放，截面分量不变，再旋转 Δ。
  const alongOut = along / transform.axialScale
  const cos = Math.cos(transform.rotation)
  const sin = Math.sin(transform.rotation)
  const localX = alongOut * ux + perpX
  const localY = alongOut * uy + perpY
  const ox = cos * localX - sin * localY
  const oy = sin * localX + cos * localY
  return [ox, oy, normal[2]]
}

// ---------------------------------------------------------------------------
// 曲柄滑块 / 平行四边形
// ---------------------------------------------------------------------------

export function crankSliderValues(
  spec: GeometrySpec | undefined,
  values: Record<string, number>,
): CrankSliderGeometry {
  const defaults = DEFAULT_CRANK_SLIDER_GEOMETRY
  const find = (key: string): number | undefined => {
    const parameter = (spec?.parameters ?? []).find((item) => item.key === key)
    if (!parameter) return undefined
    return valueOf(values, key, parameter.default)
  }
  return {
    crankLength: find('crank_length') ?? defaults.crankLength,
    rodLength: find('rod_length') ?? defaults.rodLength,
    sliderLength: find('slider_length') ?? defaults.sliderLength,
    sliderHeight: find('slider_height') ?? defaults.sliderHeight,
  }
}

export function rebuildCrankSliderGeometry(
  manifest: Record<string, unknown>,
  geometry: CrankSliderGeometry,
): { ok: true; manifest: Record<string, unknown> } | { ok: false; error: string } {
  const error = crankSliderGeometryError(geometry)
  if (error) return { ok: false, error }
  return {
    ok: true,
    manifest: {
      ...manifest,
      primitive: buildCrankSliderPrimitive(geometry),
      kinematics: buildCrankSliderKinematics(geometry),
    },
  }
}

export interface ParallelogramGeometry {
  crankLength: number
  couplerLength: number
}

/** 平行四边形机构 primitive：两连架杆等长 r、连杆水平 c、机架铰距 = c；初始曲柄角 60°。 */
export function buildParallelogramPrimitive(geometry: ParallelogramGeometry): PrimitiveModel {
  const { crankLength: r, couplerLength: c } = geometry
  const angle = (60 * Math.PI) / 180
  const bx = r * Math.cos(angle)
  const by = r * Math.sin(angle)
  const armLength = r + 36
  const baseY = -150
  const seatHeight = 160
  const hubRadius = 26
  const armWidth = 22
  const armThickness = 14
  const pinRadius = 9
  const pinHeight = 24
  const linkZ = 14
  return {
    unit: 'mm',
    root: {
      id: 'parallelogram',
      geometry: {
        type: 'assembly',
        children: [
          {
            id: 'link1',
            name: '主动曲柄',
            material: 'steel45',
            position: [-c / 2, 0, linkZ],
            geometry: {
              type: 'assembly',
              children: [
                { id: 'crank_hub', geometry: { type: 'cylinder', radius: hubRadius, height: 40, axis: 'z', center: [0, 0, 0] } },
                {
                  id: 'crank_arm',
                  rotation: [0, 0, 60],
                  geometry: { type: 'box', size: [armLength, armWidth, armThickness], center: [armLength / 2 - 18, 0, 0] },
                },
                { id: 'crank_pin', geometry: { type: 'cylinder', radius: pinRadius, height: pinHeight, axis: 'z', center: [bx, by, 0] } },
              ],
            },
          },
          {
            id: 'link2',
            name: '连杆',
            material: 'steel45',
            position: [-c / 2 + bx, by, linkZ],
            geometry: {
              type: 'assembly',
              children: [
                { id: 'rod', geometry: { type: 'box', size: [c, 20, 14], center: [c / 2, 0, 0] } },
                { id: 'rod_b', geometry: { type: 'cylinder', radius: 11, height: 22, axis: 'z', center: [0, 0, 0] } },
                { id: 'rod_c', geometry: { type: 'cylinder', radius: 11, height: 22, axis: 'z', center: [c, 0, 0] } },
              ],
            },
          },
          {
            id: 'link3',
            name: '从动曲柄',
            material: 'steel45',
            position: [c / 2, 0, linkZ],
            geometry: {
              type: 'assembly',
              children: [
                { id: 'follower_hub', geometry: { type: 'cylinder', radius: hubRadius, height: 40, axis: 'z', center: [0, 0, 0] } },
                {
                  id: 'follower_arm',
                  rotation: [0, 0, 60],
                  geometry: { type: 'box', size: [armLength, armWidth, armThickness], center: [armLength / 2 - 18, 0, 0] },
                },
                { id: 'follower_pin', geometry: { type: 'cylinder', radius: pinRadius, height: pinHeight, axis: 'z', center: [bx, by, 0] } },
              ],
            },
          },
          {
            id: 'frame',
            name: '机架',
            material: 'q235',
            geometry: {
              type: 'assembly',
              children: [
                { id: 'beam', geometry: { type: 'box', size: [c + 120, 24, 14], center: [0, baseY, 0] } },
                { id: 'seat_a', geometry: { type: 'box', size: [52, seatHeight, 38], center: [-c / 2, baseY + seatHeight / 2 - 20, 0] } },
                { id: 'seat_d', geometry: { type: 'box', size: [52, seatHeight, 38], center: [c / 2, baseY + seatHeight / 2 - 20, 0] } },
              ],
            },
          },
        ],
      },
    },
  }
}

export function buildParallelogramKinematics(geometry: ParallelogramGeometry): MechanismSpec {
  const { crankLength: r, couplerLength: c } = geometry
  const angle = (60 * Math.PI) / 180
  const bx = r * Math.cos(angle)
  const by = r * Math.sin(angle)
  const z = 14
  const left: Vec3 = [-c / 2, 0, z]
  const right: Vec3 = [c / 2, 0, z]
  const b: Vec3 = [-c / 2 + bx, by, z]
  const d: Vec3 = [c / 2 + bx, by, z]
  return {
    bodies: [
      { id: 'link1', node: 'link1' },
      { id: 'link2', node: 'link2' },
      { id: 'link3', node: 'link3' },
      { id: 'frame', node: 'frame', ground: true },
    ],
    points: {
      link1: { A: left, B: b },
      link2: { B: b, C: d },
      link3: { D: right, C: d },
      frame: { A: left, D: right },
    },
    constraints: [
      { type: 'revolute', a: 'frame.A', b: 'link1.A' },
      { type: 'revolute', a: 'frame.D', b: 'link3.D' },
      { type: 'revolute', a: 'link1.B', b: 'link2.B' },
      { type: 'revolute', a: 'link2.C', b: 'link3.C' },
    ],
    drivers: [{ type: 'angle', body: 'link1', rpm: 30 }],
  }
}

export function parallelogramValues(
  spec: GeometrySpec | undefined,
  values: Record<string, number>,
): ParallelogramGeometry {
  const find = (key: string, fallback: number): number => {
    const parameter = (spec?.parameters ?? []).find((item) => item.key === key)
    return parameter ? valueOf(values, key, parameter.default) : fallback
  }
  return {
    crankLength: find('crank_length', 170),
    couplerLength: find('coupler_length', 300),
  }
}

export function parallelogramGeometryError(geometry: ParallelogramGeometry): string | null {
  if (!Number.isFinite(geometry.crankLength) || !Number.isFinite(geometry.couplerLength)) {
    return '几何参数必须为数字'
  }
  if (geometry.crankLength <= 0 || geometry.couplerLength <= 0) {
    return '曲柄长度与连杆长度必须大于 0'
  }
  if (geometry.crankLength > 230) return '曲柄长度超出安全范围'
  if (geometry.couplerLength < 20) return '连杆长度过小'
  return null
}

export function rebuildParallelogramGeometry(
  manifest: Record<string, unknown>,
  geometry: ParallelogramGeometry,
): { ok: true; manifest: Record<string, unknown> } | { ok: false; error: string } {
  const error = parallelogramGeometryError(geometry)
  if (error) return { ok: false, error }
  return {
    ok: true,
    manifest: {
      ...manifest,
      primitive: buildParallelogramPrimitive(geometry),
      kinematics: buildParallelogramKinematics(geometry),
    },
  }
}

export type GeometryResult =
  | { ok: true; manifest: Record<string, unknown>; adapter: string }
  | { ok: false; error: string }

/** 通用入口：按 adapter 重建几何；不修改入参。four_bar 的 solved 供 GLB 顶点映射使用。 */
export function rebuildGeometryManifest(
  manifestRaw: Record<string, unknown>,
  adapter: string | undefined,
  values: Record<string, number>,
): GeometryResult {
  const manifest = JSON.parse(JSON.stringify(manifestRaw)) as Record<string, unknown>
  const geometry = manifest.geometry as GeometrySpec | undefined
  if (!adapter || !geometry) return { ok: false, error: '当前资产未声明 geometry 几何参数' }
  if (adapter === 'crank_slider') {
    const result = rebuildCrankSliderGeometry(manifest, crankSliderValues(geometry, values))
    return result.ok ? { ...result, adapter } : result
  }
  if (adapter === 'parallelogram') {
    const result = rebuildParallelogramGeometry(manifest, parallelogramValues(geometry, values))
    return result.ok ? { ...result, adapter } : result
  }
  if (adapter === 'four_bar') {
    const result = rebuildFourBarManifest(manifest, geometry, values)
    return result.ok ? { ok: true, manifest: result.manifest, adapter } : result
  }
  return { ok: false, error: `不支持的几何适配器：${adapter}` }
}
