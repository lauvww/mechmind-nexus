/**
 * 运动学验收脚本（独立参考实现，不 import 应用里的闭式解）。
 *
 * 运行方式（在项目根）：
 *   cd web && ./node_modules/.bin/esbuild ../server/tests/assets3d/verify_kinematics.mjs \
 *     --bundle --platform=node --format=esm \
 *     --alias:three=$(pwd)/node_modules/three \
 *     --outfile=/tmp/opencode/verify_kinematics.bundle.mjs
 *   node /tmp/opencode/verify_kinematics.bundle.mjs
 *
 * A. 0..359.9°（3600 点）逐点对比新求解器与独立闭式解。
 * B. 每份机构随机 200 个驱动角：残差、同名铰点、杆长。
 * C. 自由度报告。
 */
import fs from 'node:fs'
import path from 'node:path'
import * as THREE from 'three'
import { GLTFLoader } from 'three/examples/jsm/loaders/GLTFLoader.js'
import { MechanismSolver, mechanismDof } from '../../../web/src/three/kinematics.ts'
import { buildPrimitiveModel } from '../../../web/src/three/primitiveModel.ts'

const ROOT = process.env.MM_ROOT ?? process.cwd()
const MANIFESTS = [
  {
    name: '对心曲柄滑块机构',
    manifest: 'assets3d/manifests/对心曲柄滑块机构.json',
    glb: 'assets3d/models/常用机构/平面四杆机构/曲柄滑块机构.glb',
  },
  {
    name: '双曲柄机构',
    manifest: 'assets3d/manifests/双曲柄机构.json',
    glb: 'assets3d/models/常用机构/平面四杆机构/双曲柄机构.glb',
  },
  {
    name: '平行四边形机构',
    manifest: 'assets3d/manifests/平行四边形机构.json',
    glb: null,
  },
  // 曲柄摇杆的 GLB 带贴图，Node 侧 GLTFLoader 需要 DOM/image 环境，
  // 当前脚本不加载它；它的铰点已在浏览器验收与 check_rocker 中单独核对。
]

const rad = (deg) => (deg * Math.PI) / 180
const deg = (rad) => (rad * 180) / Math.PI
const wrapAngle = (value) => Math.atan2(Math.sin(value), Math.cos(value))
const angleDiff = (a, b) => Math.abs(wrapAngle(a - b))

function rot2(v, angle) {
  const c = Math.cos(angle)
  const s = Math.sin(angle)
  // 平面内绕 Z 旋转：z 分量必须原样保留（GLB 各构件的建模 z 不一定相同）
  return new THREE.Vector3(v.x * c - v.y * s, v.x * s + v.y * c, v.z)
}

/** 旧闭式解的 place 公式：已知关节目标与构件转角，反算节点原点位置。 */
function place(home, joint, target, angle) {
  return target.clone().sub(rot2(joint.clone().sub(home), angle))
}


// ---------------------------------------------------------------------------
// double-double（测试专用）
//
// 平行四边形在 120° 附近是两圆相切的分支交点：h² 是两个 ~1e5 的数相减，
// 双精度只剩 ~1e-3 相对精度，参考解的角度会偏 ~2e-10 rad——这不是求解器的
// 误差，而是参考公式本身的病态。测试参考实现用 double-double 算这一步，
// 把“参考”抬到 ~1e-30 量级，才能用 1e-12 的门槛判断求解器。
// ---------------------------------------------------------------------------
const DD_SPLIT = 134217729

function dd(value) {
  return [value, 0]
}
function ddNorm(pair) {
  const s = pair[0] + pair[1]
  return [s, pair[1] - (s - pair[0])]
}
function twoSum(a, b) {
  const s = a + b
  const bb = s - a
  return [s, a - (s - bb) + (b - bb)]
}
function twoProd(a, b) {
  const p = a * b
  const ah = DD_SPLIT * a
  const ahi = ah - (ah - a)
  const alo = a - ahi
  const bh = DD_SPLIT * b
  const bhi = bh - (bh - b)
  const blo = b - bhi
  return [p, ahi * bhi - p + ahi * blo + alo * bhi + alo * blo]
}
function ddAdd(a, b) {
  // 两个归一化 dd 相加：先加高位，再把低位与舍入误差一起并入低位
  const s = a[0] + b[0]
  const v = s - a[0]
  const e = a[0] - (s - v) + (b[0] - v) + a[1] + b[1]
  return ddNorm([s, e])
}
function ddSub(a, b) {
  return ddAdd(a, [-b[0], -b[1]])
}
function ddMul(a, b) {
  const p = twoProd(a[0], b[0])
  return ddNorm(twoSum(p[0], p[1] + a[0] * b[1] + a[1] * b[0]))
}
function ddDiv(a, b) {
  const q1 = a[0] / b[0]
  let r = ddSub(a, ddMul(dd(q1), b))
  const q2 = r[0] / b[0]
  r = ddSub(r, ddMul(dd(q2), b))
  const q3 = r[0] / b[0]
  return ddNorm(ddAdd(dd(q1), ddAdd(dd(q2), dd(q3))))
}
function ddSqrt(a) {
  if (a[0] <= 0) return dd(0)
  let x = dd(Math.sqrt(a[0]))
  for (let i = 0; i < 4; i += 1) {
    x = ddMul(dd(0.5), ddAdd(x, ddDiv(a, x)))
  }
  return x
}

function circleCircle(c1, r1, c2, r2, prefer) {
  const dx = dd(c2.x - c1.x)
  const dy = dd(c2.y - c1.y)
  const d2 = ddAdd(ddMul(dx, dx), ddMul(dy, dy))
  const d = ddSqrt(d2)
  if (d[0] < 1e-12) return null
  const r1d = dd(r1)
  const r2d = dd(r2)
  const sum = ddAdd(r1d, r2d)
  const diff = ddSub(r1d, r2d)
  if (d[0] > sum[0] + 1e-9 || d[0] < Math.abs(diff[0]) - 1e-9) return null
  const a = ddDiv(
    ddAdd(ddSub(ddMul(r1d, r1d), ddMul(r2d, r2d)), ddMul(d, d)),
    ddMul(dd(2), d),
  )
  // 稳定形式：h² = (r1+r2+d)(r1+r2−d)(d+r1−r2)(d−r1+r2) / (4d²)
  const h2 = ddDiv(
    ddMul(
      ddMul(ddAdd(sum, d), ddSub(sum, d)),
      ddMul(ddSub(ddAdd(d, r1d), r2d), ddAdd(ddSub(d, r1d), r2d)),
    ),
    ddMul(dd(4), ddMul(d, d)),
  )
  const h = ddSqrt(h2[0] < 0 ? dd(0) : h2)
  const ux = ddDiv(dx, d)
  const uy = ddDiv(dy, d)
  const midX = ddAdd(dd(c1.x), ddMul(a, ux))
  const midY = ddAdd(dd(c1.y), ddMul(a, uy))
  const p1 = new THREE.Vector3(
    midX[0] - uy[0] * h[0],
    midY[0] + ux[0] * h[0],
    c1.z,
  )
  const p2 = new THREE.Vector3(
    midX[0] + uy[0] * h[0],
    midY[0] - ux[0] * h[0],
    c1.z,
  )
  if (!prefer) return p1
  return p1.distanceToSquared(prefer) <= p2.distanceToSquared(prefer) ? p1 : p2
}


/**
 * 用 double-double Newton 把闭式交点精修到「点坐标定义的精确根」。
 *
 * 闭式公式里的 r1/r2/d 是三个**已经四舍五入的标量**；平行四边形在 120°/300°
 * 附近是退化三角形（r1 ≈ d + r2），d 的 1e-14 舍入就会让参考角度偏 ~2e-10。
 * 精修只用 B/C/D 的点坐标（与求解器的约束同一组数），闭式解只负责选分支和给初值。
 */
function ddRefineCircle(B, D, C0, B2, C2, C3) {
  const bx = dd(B.x)
  const by = dd(B.y)
  const dx = dd(D.x)
  const dy = dd(D.y)
  const r1sq = ddAdd(
    ddMul(ddSub(dd(C2.x), dd(B2.x)), ddSub(dd(C2.x), dd(B2.x))),
    ddMul(ddSub(dd(C2.y), dd(B2.y)), ddSub(dd(C2.y), dd(B2.y))),
  )
  const r2sq = ddAdd(
    ddMul(ddSub(dd(C3.x), dd(D.x)), ddSub(dd(C3.x), dd(D.x))),
    ddMul(ddSub(dd(C3.y), dd(D.y)), ddSub(dd(C3.y), dd(D.y))),
  )
  let cx = dd(C0.x)
  let cy = dd(C0.y)
  for (let iter = 0; iter < 6; iter += 1) {
    const ex = ddSub(cx, bx)
    const ey = ddSub(cy, by)
    const fx = ddSub(cx, dx)
    const fy = ddSub(cy, dy)
    const f1 = ddSub(ddAdd(ddMul(ex, ex), ddMul(ey, ey)), r1sq)
    const f2 = ddSub(ddAdd(ddMul(fx, fx), ddMul(fy, fy)), r2sq)
    const j11 = ddMul(dd(2), ex)
    const j12 = ddMul(dd(2), ey)
    const j21 = ddMul(dd(2), fx)
    const j22 = ddMul(dd(2), fy)
    const det = ddSub(ddMul(j11, j22), ddMul(j12, j21))
    if (Math.abs(det[0]) < 1e-30) break
    const stepX = ddDiv(ddSub(ddMul(f1, j22), ddMul(f2, j12)), det)
    const stepY = ddDiv(ddSub(ddMul(j11, f2), ddMul(j21, f1)), det)
    cx = ddSub(cx, stepX)
    cy = ddSub(cy, stepY)
    if (Math.abs(stepX[0]) < 1e-18 && Math.abs(stepY[0]) < 1e-18) break
  }
  return new THREE.Vector3(cx[0], cy[0], C0.z)
}

function circleLine(center, radius, through, axis, prefer) {
  const d = new THREE.Vector3(axis.x, axis.y, 0)
  if (d.lengthSq() < 1e-12) return null
  d.normalize()
  const f = new THREE.Vector3(center.x - through.x, center.y - through.y, 0)
  const proj = f.dot(d)
  // 点线距用叉积直接算，避免 f.lengthSq()−proj² 在近相切时丢精度
  const perp = f.x * d.y - f.y * d.x
  const disc = (radius - Math.abs(perp)) * (radius + Math.abs(perp))
  if (disc < -1e-9) return null
  const half = Math.sqrt(Math.max(0, disc))
  const near = through.clone().add(d.clone().multiplyScalar(proj + half)).setZ(center.z)
  const far = through.clone().add(d.clone().multiplyScalar(proj - half)).setZ(center.z)
  if (!prefer) return near
  return near.distanceToSquared(prefer) <= far.distanceToSquared(prefer) ? near : far
}

async function loadScene(manifest, glbPath) {
  if (manifest.primitive) {
    const build = buildPrimitiveModel(manifest.primitive)
    build.root.updateMatrixWorld(true)
    return { root: build.root, scale: build.scale }
  }
  const loader = new GLTFLoader()
  const buf = fs.readFileSync(path.join(ROOT, glbPath))
  const gltf = await new Promise((resolve, reject) =>
    loader.parse(
      buf.buffer.slice(buf.byteOffset, buf.byteOffset + buf.byteLength),
      '',
      resolve,
      reject,
    ),
  )
  gltf.scene.updateMatrixWorld(true)
  const scale = 1 / Math.max(...manifest.dimensions_mm)
  return { root: gltf.scene, scale }
}

function bodyHome(root, nodeName) {
  const node = root.getObjectByName(nodeName)
  if (!node) throw new Error(`场景里没有节点「${nodeName}」`)
  return node.getWorldPosition(new THREE.Vector3())
}

function splitRef(ref) {
  const i = ref.indexOf('.')
  return [ref.slice(0, i), ref.slice(i + 1)]
}

/**
 * 从约束图提取四杆 / 曲柄滑块的拓扑（只用于测试脚本的参考实现；
 * 应用代码没有这个分派）。
 */
function topology(spec, scale) {
  const byId = new Map(spec.bodies.map((b) => [b.id, b]))
  const ground = new Set(spec.bodies.filter((b) => b.ground).map((b) => b.id))
  const point = (ref) => {
    const [body, name] = splitRef(ref)
    const p = spec.points[body]?.[name]
    if (!p) throw new Error(`缺少点 ${ref}`)
    return new THREE.Vector3(p[0] * scale, p[1] * scale, (p[2] ?? 0) * scale)
  }
  const revs = spec.constraints.filter((c) => c.type === 'revolute')
  const driver = spec.drivers.find((d) => d.type === 'angle')?.body
  if (!driver) throw new Error('参考实现只处理 angle 驱动')
  const driverGround = revs.find((c) => {
    const [a] = splitRef(c.a)
    const [b] = splitRef(c.b)
    return (a === driver && ground.has(b)) || (b === driver && ground.has(a))
  })
  if (!driverGround) throw new Error('找不到 driver↔ground 回转副')
  const driverGroundRef = splitRef(driverGround.a)[0] === driver ? driverGround.a : driverGround.b
  const driverRev = revs.find((c) => {
    const [a] = splitRef(c.a)
    const [b] = splitRef(c.b)
    return (a === driver && !ground.has(b)) || (b === driver && !ground.has(a))
  })
  if (!driverRev) throw new Error('找不到 driver↔coupler 回转副')
  const driverBRef = splitRef(driverRev.a)[0] === driver ? driverRev.a : driverRev.b
  const couplerRef = splitRef(driverRev.a)[0] === driver ? driverRev.b : driverRev.a
  const coupler = splitRef(couplerRef)[0]
  const prism = spec.constraints.find((c) => c.type === 'prismatic')
  const result = {
    driver,
    coupler,
    driverGroundRef,
    driverBRef,
    couplerBRef: couplerRef,
    point,
    ground,
    byId,
    prismatic: prism ?? null,
  }
  if (prism) {
    const slider = prism.body
    const rev = revs.find((c) => {
      const [a] = splitRef(c.a)
      const [b] = splitRef(c.b)
      return (a === coupler && b === slider) || (b === coupler && a === slider)
    })
    if (!rev) throw new Error('找不到 coupler↔slider 回转副')
    result.slider = slider
    result.sliderCRef = splitRef(rev.a)[0] === slider ? rev.a : rev.b
    result.couplerCRef = splitRef(rev.a)[0] === coupler ? rev.a : rev.b
    result.line = prism.line
    return result
  }
  const followerRev = revs.find((c) => {
    const [a] = splitRef(c.a)
    const [b] = splitRef(c.b)
    const groundSide = ground.has(a) ? a : ground.has(b) ? b : null
    const other = groundSide === a ? b : groundSide === b ? a : null
    return groundSide !== null && other !== null && other !== driver && other !== coupler
  })
  if (!followerRev) throw new Error('找不到 follower↔ground 回转副')
  const followerBody = (() => {
    const [a] = splitRef(followerRev.a)
    const [b] = splitRef(followerRev.b)
    return ground.has(a) ? b : a
  })()
  result.follower = followerBody
  result.followerDRef = splitRef(followerRev.a)[0] === followerBody ? followerRev.a : followerRev.b
  const couplerFollowerRev = revs.find((c) => {
    const [a] = splitRef(c.a)
    const [b] = splitRef(c.b)
    return (a === coupler && b === followerBody) || (b === coupler && a === followerBody)
  })
  if (!couplerFollowerRev) throw new Error('找不到 coupler↔follower 回转副')
  result.couplerCRef = splitRef(couplerFollowerRev.a)[0] === coupler ? couplerFollowerRev.a : couplerFollowerRev.b
  result.followerCRef = splitRef(couplerFollowerRev.a)[0] === followerBody ? couplerFollowerRev.a : couplerFollowerRev.b
  return result
}

/** 独立闭式参考：返回构件 id → 位姿。 */
function referencePose(topo, home, theta, prevC, prevPrevC) {
  const { driver, coupler, point } = topo
  const A = point(topo.driverGroundRef)
  const B0 = point(topo.driverBRef)
  const B2 = point(topo.couplerBRef)
  const B = A.clone().add(rot2(B0.clone().sub(A), theta))
  const prefer = prevPrevC ? prevC.clone().multiplyScalar(2).sub(prevPrevC) : prevC
  const pos = new Map()
  const rotation = new Map()
  const homeOf = (id) => home.get(id)

  if (topo.prismatic) {
    const C2 = point(topo.couplerCRef)
    const C3 = point(topo.sliderCRef)
    const L = B2.distanceTo(C2)
    const through = new THREE.Vector3(
      topo.line.through[0] * topo.scale,
      topo.line.through[1] * topo.scale,
      (topo.line.through[2] ?? 0) * topo.scale,
    )
    const axis = new THREE.Vector3(topo.line.axis[0], topo.line.axis[1], topo.line.axis[2] ?? 0)
    const C = circleLine(B, L, through, axis, prefer)
    if (!C) throw new Error('参考闭式解无解')
    const phi = Math.atan2(C.y - B.y, C.x - B.x) - Math.atan2(C2.y - B2.y, C2.x - B2.x)
    pos.set(driver, place(homeOf(driver), B0, B, theta))
    rotation.set(driver, theta)
    pos.set(coupler, place(homeOf(coupler), B2, B, phi))
    rotation.set(coupler, phi)
    pos.set(topo.slider, homeOf(topo.slider).clone().add(C.clone().sub(C3)))
    rotation.set(topo.slider, 0)
    return { pose: { position: pos, rotation }, C }
  }

  const D = point(topo.followerDRef)
  const D0 = point(topo.followerDRef)
  const C2 = point(topo.couplerCRef)
  const C3 = point(topo.followerCRef)
  const L2 = B2.distanceTo(C2)
  const L3 = C3.distanceTo(D)
  const Cclosed = circleCircle(B, L2, D, L3, prefer)
  if (!Cclosed) throw new Error('参考闭式解无解')
  const C = ddRefineCircle(B, D, Cclosed, B2, C2, C3)
  const phi = Math.atan2(C.y - B.y, C.x - B.x) - Math.atan2(C2.y - B2.y, C2.x - B2.x)
  const psi = Math.atan2(C.y - D.y, C.x - D.x) - Math.atan2(C3.y - D.y, C3.x - D.x)
  pos.set(driver, place(homeOf(driver), B0, B, theta))
  rotation.set(driver, theta)
  pos.set(coupler, place(homeOf(coupler), B2, B, phi))
  rotation.set(coupler, phi)
  pos.set(topo.follower, place(homeOf(topo.follower), D0, D, psi))
  rotation.set(topo.follower, psi)
  // C 到 B-D 连线的距离：趋近 0 表示两圆相切（机构在改变点），
  // 此时角度对 C 的舍入极端敏感，单独统计而不是混进常规精度。
  const hRef = Math.abs((C.x - B.x) * (D.y - B.y) - (C.y - B.y) * (D.x - B.x))
    / Math.max(B.distanceTo(D), 1e-12)
  return { pose: { position: pos, rotation }, C, hRef }
}

function lcg(seed) {
  let s = seed >>> 0
  return () => {
    s = (1664525 * s + 1013904223) >>> 0
    return s / 4294967296
  }
}


/** 关节词汇表烟测：每类约束一个最小机构，只验证方程/雅可比能收敛到正确解。 */
function vocabularyChecks() {
  const homeOf = (...ids) => new Map(ids.map((id) => [id, new THREE.Vector3()]))
  const approx = (actual, expected, tol = 1e-10) => {
    if (!(Math.abs(actual - expected) <= tol)) {
      throw new Error(`期望 ${expected}，得到 ${actual}`)
    }
  }
  const results = []
  const run = (name, spec, build, check) => {
    const solver = new MechanismSolver(spec, build)
    const pose = solver.solveAt(Math.PI / 2)
    const residual = solver.residualInfNorm()
    if (!(residual < 1e-10)) throw new Error(`${name} 残差 ${residual}`)
    check(pose, solver)
    results.push(`${name}：OK（残差 ${residual.toExponential(1)}）`)
  }

  run('gear 外啮合', {
    bodies: [{ id: 'g1', node: 'g1' }, { id: 'g2', node: 'g2' }], points: {},
    constraints: [{ type: 'gear', a: 'g1', b: 'g2', teethA: 20, teethB: 40 }],
    drivers: [{ type: 'angle', body: 'g1', rpm: 60 }],
  }, { scale: 1, home: homeOf('g1', 'g2') }, (pose) => {
    approx(pose.rotation.get('g1'), Math.PI / 2)
    approx(pose.rotation.get('g2'), -Math.PI / 4)
  })

  run('gear 内啮合', {
    bodies: [{ id: 'g1', node: 'g1' }, { id: 'g2', node: 'g2' }], points: {},
    constraints: [{ type: 'gear', a: 'g1', b: 'g2', teethA: 20, teethB: 40, internal: true }],
    drivers: [{ type: 'angle', body: 'g1', rpm: 60 }],
  }, { scale: 1, home: homeOf('g1', 'g2') }, (pose) => {
    approx(pose.rotation.get('g2'), Math.PI / 4)
  })

  run('belt 同向', {
    bodies: [{ id: 'p1', node: 'p1' }, { id: 'p2', node: 'p2' }], points: {},
    constraints: [{ type: 'belt', a: 'p1', b: 'p2', radiusA: 50, radiusB: 25 }],
    drivers: [{ type: 'angle', body: 'p1', rpm: 60 }],
  }, { scale: 1, home: homeOf('p1', 'p2') }, (pose) => {
    approx(pose.rotation.get('p2'), Math.PI)
  })

  run('screw 导程', {
    bodies: [{ id: 's', node: 's' }], points: {},
    constraints: [{ type: 'screw', body: 's', axis: [0, 1, 0], lead: 2 }],
    drivers: [{ type: 'angle', body: 's', rpm: 60 }],
  }, { scale: 1, home: homeOf('s') }, (pose) => {
    // 90° = 1/4 转，导程 2 mm → 0.5 mm
    approx(pose.position.get('s').y, 0.5)
    approx(pose.rotation.get('s'), Math.PI / 2)
  })

  run('cam 从动件', {
    bodies: [{ id: 'd', node: 'd' }, { id: 'f', node: 'f' }],
    points: { f: { P: [0, 0, 0] } },
    constraints: [
      { type: 'prismatic', body: 'f', line: { through: [0, 0, 0], axis: [0, 1, 0] } },
      { type: 'cam', follower: 'f', driver: 'd',
        profile: { theta: [0, 90, 180, 270, 360], lift: [0, 10, 10, 0, 0] } },
    ],
    drivers: [{ type: 'angle', body: 'd', rpm: 60 }],
  }, { scale: 1, home: homeOf('d', 'f') }, (pose, solver) => {
    approx(solver.pointWorld('f', 'P').y, 10)
    approx(pose.rotation.get('d'), Math.PI / 2)
  })

  run('fixed 锁死', {
    bodies: [{ id: 'm', node: 'm' }, { id: 'lock', node: 'lock' }], points: {},
    constraints: [{ type: 'fixed', body: 'lock' }],
    drivers: [{ type: 'angle', body: 'm', rpm: 60 }],
  }, { scale: 1, home: homeOf('m', 'lock') }, (pose, solver) => {
    approx(pose.rotation.get('m'), Math.PI / 2)
    approx(pose.position.get('lock').y, 0)
    approx(solver.dof().dof, 2)
  })

  const distanceHome = new Map([
    ['a', new THREE.Vector3(0, 0, 0)],
    ['b', new THREE.Vector3(100, 0, 0)],
  ])
  run('distance 定长', {
    bodies: [{ id: 'a', node: 'a' }, { id: 'b', node: 'b' }],
    points: { a: { P: [0, 0, 0] }, b: { P: [100, 0, 0] } },
    constraints: [{ type: 'distance', a: 'a.P', b: 'b.P', length: 100 }],
    drivers: [{ type: 'angle', body: 'a', rpm: 60 }],
  }, { scale: 1, home: distanceHome }, (_pose, solver) => {
    approx(solver.pointWorld('a', 'P').distanceTo(solver.pointWorld('b', 'P')), 100, 1e-9)
  })

  return results
}

async function main() {
  const globalMax = {
    position: 0,
    angleRaw: 0,
    angleWrapped: 0,
    residual: 0,
    jointGapMm: 0,
    rodMm: 0,
    restPose: 0,
  }
  const dofRows = []
  for (const item of MANIFESTS) {
    const manifest = JSON.parse(fs.readFileSync(path.join(ROOT, item.manifest), 'utf8'))
    const spec = manifest.kinematics
    const { root, scale } = await loadScene(manifest, item.glb)
    const home = new Map()
    for (const body of spec.bodies) home.set(body.id, bodyHome(root, body.node))
    const dof = mechanismDof(spec)
    dofRows.push({ name: item.name, ...dof })
    console.log(`\n=== ${item.name} ===`)
    console.log(
      `bodies=${dof.bodies} unknowns=${dof.unknowns} equations=${dof.equations} dof=${dof.dof}`,
    )

    const solver = new MechanismSolver(spec, { scale, home })
    if (solver.dof().dof !== dof.dof) throw new Error('solver dof 与 mechanismDof 不一致')
    const scan = solver.scan()
    if (scan) throw new Error(`${item.name} 预扫失败：${scan.message}`)

    // 位姿 0 必须严格等于建模位姿（home）
    const rest = solver.restPose()
    let restErr = 0
    for (const body of spec.bodies) {
      const p = rest.position.get(body.id)
      const h = home.get(body.id)
      restErr = Math.max(restErr, Math.abs(p.x - h.x), Math.abs(p.y - h.y), Math.abs(p.z - h.z))
    }
    globalMax.restPose = Math.max(globalMax.restPose, restErr)
    console.log(`驱动角 0 位姿 vs 建模位姿：max|Δ| = ${restErr.toExponential(2)}（场景单位）`)

    const topo = topology(spec, scale)
    topo.scale = scale
    let maxPos = 0
    let maxAngRaw = 0
    let maxAngWrapped = 0
    let maxAngNonSingular = 0
    let singularSamples = 0
    let worstAngle = { deg: 0, body: '', diff: 0 }
    let outliers = 0
    let outlierWorst = { deg: 0, body: '', diff: 0 }
    let prevC = null
    let prevPrevC = null
    let failAt = null
    solver.reset()
    for (let i = 0; i < 3600; i += 1) {
      const angle = rad(i / 10)
      let pose
      try {
        pose = solver.solveAt(angle)
      } catch (error) {
        failAt = { deg: i / 10, message: error.message }
        break
      }
      let ref
      try {
        ref = referencePose(topo, home, angle, prevC ?? topo.point(topo.couplerCRef ?? topo.sliderCRef), prevPrevC)
      } catch (error) {
        failAt = { deg: i / 10, message: `参考实现：${error.message}` }
        break
      }
      for (const [id, p] of ref.pose.position) {
        const q = pose.position.get(id)
        if (!q) throw new Error(`求解器缺少构件「${id}」`)
        maxPos = Math.max(maxPos, p.distanceTo(q))
      }
      for (const [id, a] of ref.pose.rotation) {
        const b = pose.rotation.get(id) ?? 0
        maxAngRaw = Math.max(maxAngRaw, Math.abs(a - b))
        const diff = angleDiff(a, b)
        const singular = ref.hRef !== undefined && ref.hRef < 1e-6
        if (singular) singularSamples += 1
        else maxAngNonSingular = Math.max(maxAngNonSingular, diff)
        if (diff > maxAngWrapped) {
          maxAngWrapped = diff
          worstAngle = { deg: i / 10, body: id, diff }
        }
        if (diff > 1e-12) {
          outliers += 1
          if (diff > outlierWorst.diff) outlierWorst = { deg: i / 10, body: id, diff }
        }
      }
      prevPrevC = prevC
      prevC = ref.C
    }
    if (failAt) throw new Error(`${item.name} 在 ${failAt.deg}° 失败：${failAt.message}`)
    console.log(
      `A. 3600 点对比：位置 max|Δ| = ${maxPos.toExponential(2)}（场景单位 ≈ ${(maxPos / scale).toExponential(2)} mm），`
      + `角度 max|Δθ| = ${maxAngWrapped.toExponential(2)} rad（原始差 ${maxAngRaw.toExponential(2)}，mod 2π；`
      + `最差点 ${worstAngle.deg}° / ${worstAngle.body}；`
      + `>1e-12 的采样 ${outliers} 个，次差 ${outlierWorst.diff === worstAngle.diff ? '—' : outlierWorst.diff.toExponential(2)}；`
      + `非奇异样本 max ${maxAngNonSingular.toExponential(2)}，奇异样本 ${singularSamples} 个）`,
    )

    // B. 随机 200 个角度
    const rand = lcg(0x5eed1234)
    const angles = Array.from({ length: 200 }, () => rand() * 360).sort((a, b) => a - b)
    solver.reset()
    let maxRes = 0
    let maxJoint = 0
    let maxRod = 0
    for (const a of angles) {
      solver.solveAt(rad(a))
      maxRes = Math.max(maxRes, solver.residualInfNorm())
      for (const c of spec.constraints) {
        if (c.type !== 'revolute') continue
        const [ba, pa] = splitRef(c.a)
        const [bb, pb] = splitRef(c.b)
        maxJoint = Math.max(maxJoint, solver.pointWorld(ba, pa).distanceTo(solver.pointWorld(bb, pb)) / scale)
      }
      for (const [bodyId, points] of Object.entries(spec.points)) {
        const names = Object.keys(points)
        for (let i = 0; i < names.length; i += 1) {
          for (let j = i + 1; j < names.length; j += 1) {
            const model = new THREE.Vector3(
              (points[names[i]][0] - points[names[j]][0]) * scale,
              (points[names[i]][1] - points[names[j]][1]) * scale,
              ((points[names[i]][2] ?? 0) - (points[names[j]][2] ?? 0)) * scale,
            ).length()
            const now = solver.pointWorld(bodyId, names[i]).distanceTo(solver.pointWorld(bodyId, names[j]))
            maxRod = Math.max(maxRod, Math.abs(model - now) / scale)
          }
        }
      }
    }
    console.log(
      `B. 随机 200 角：残差 max‖F‖∞ = ${maxRes.toExponential(2)}（场景单位），`
      + `同名铰点 max gap = ${maxJoint.toExponential(2)} mm，杆长 max|Δ| = ${maxRod.toExponential(2)} mm`,
    )
    globalMax.position = Math.max(globalMax.position, maxPos)
    globalMax.angleRaw = Math.max(globalMax.angleRaw, maxAngRaw)
    globalMax.angleWrapped = Math.max(globalMax.angleWrapped, maxAngWrapped)
    globalMax.residual = Math.max(globalMax.residual, maxRes)
    globalMax.jointGapMm = Math.max(globalMax.jointGapMm, maxJoint)
    globalMax.rodMm = Math.max(globalMax.rodMm, maxRod)
  }

  console.log('\n=== C. 自由度报告 ===')
  for (const row of dofRows) {
    console.log(
      `${row.name.padEnd(24)} bodies=${row.bodies} unknowns=${row.unknowns} `
      + `equations=${row.equations} dof=${row.dof}`,
    )
  }
  // 任务书预期平行四边形 dof=−2；按任务书自己的公式（4 revolute×2 + 1 driver）
  // 实际是 0。只有额外把两条杆长再写成 distance 约束（冗余）才会变成 −2。
  // 这里只做对照，不修改 manifest：迁移数据没有这两条，且“不要加额外约束”。
  const para = MANIFESTS.find((item) => item.name.includes('平行四边形'))
  if (para) {
    const manifest = JSON.parse(fs.readFileSync(path.join(ROOT, para.manifest), 'utf8'))
    const spec = manifest.kinematics
    const extra = {
      ...spec,
      constraints: [
        ...spec.constraints,
        { type: 'distance', a: 'link1.A', b: 'link1.B' },
        { type: 'distance', a: 'link2.B', b: 'link2.C' },
      ],
    }
    console.log(
      `平行四边形若额外加两条 distance（冗余杆长约束）：dof=${mechanismDof(extra).dof}`
      + '——这才是任务书预期的 −2；当前迁移数据不加，故为 0。',
    )
  }
  console.log('\n=== 关节词汇表烟测 ===')
  for (const line of vocabularyChecks()) console.log(line)

  console.log('\n=== 总计 ===')
  console.log(`A 位置 max|Δ|            ${globalMax.position.toExponential(2)} 场景单位`)
  console.log(`A 角度 max|Δθ|（mod 2π） ${globalMax.angleWrapped.toExponential(2)} rad`)
  console.log(`A 角度 max|Δθ|（原始）   ${globalMax.angleRaw.toExponential(2)} rad`)
  console.log(`B 残差 max‖F‖∞           ${globalMax.residual.toExponential(2)} 场景单位`)
  console.log(`B 同名铰点 max gap       ${globalMax.jointGapMm.toExponential(2)} mm`)
  console.log(`B 杆长 max|Δ|            ${globalMax.rodMm.toExponential(2)} mm`)
  console.log(`驱动角 0 vs 建模位姿      ${globalMax.restPose.toExponential(2)} 场景单位`)

  // 阈值回归：只打印不判定会让“精度从 1e-14 退化到 1e-3”仍然 exit 0。
  const limits = {
    position: 1e-9,
    residual: 1e-10,
    jointGapMm: 1e-6,
    rodMm: 1e-9,
    restPose: 1e-12,
  }
  const failures = Object.entries(limits)
    .filter(([key, limit]) => globalMax[key] > limit)
    .map(([key, limit]) => `${key}=${globalMax[key].toExponential(2)} > ${limit}`)
  if (failures.length) {
    console.error(`精度超限：${failures.join('，')}`)
    process.exitCode = 1
  }
}

main().catch((error) => {
  console.error(error)
  process.exit(1)
})