/**
 * 求解器鲁棒性扫描：哪些步长 / 哪些角度会失败？
 *
 * 关注点：平行四边形在 120°/300° 附近有分支交点（两曲柄共线，雅可比降秩），
 * 那里残差会卡在 1e-10 量级。若 ACCEPT_TOL 是绝对阈值 1e-10，收敛判定就会
 * 时过时不过——表现为「播放到某个角度突然冻住」。
 */
import fs from 'node:fs'
import * as THREE from 'three'
import { MechanismSolver } from '../../../web/src/three/kinematics.ts'
import { buildPrimitiveModel } from '../../../web/src/three/primitiveModel.ts'

const ROOT = process.env.MM_ROOT ?? process.cwd()

/**
 * 直接从 manifest 构建，**比例从 buildPrimitiveModel 取**，不写死——
 * 写死 scale 的话，几何一改这些探针就静默失效（自己踩过）。
 */

/** 各构件的建模位置：从构建好的场景树里取（与 assemblyViewer.kinematicsBuild 同约定）。 */
function homesOf(man, build) {
  build.root.updateMatrixWorld(true)
  const home = new Map()
  for (const body of man.kinematics.bodies) {
    const node = build.root.getObjectByName(body.node)
    if (node) home.set(body.id, node.getWorldPosition(new THREE.Vector3()))
  }
  return home
}

function load(name) {
  const man = JSON.parse(
    fs.readFileSync(`${ROOT}/assets3d/manifests/${name}.json`, 'utf8'),
  )
  const build = buildPrimitiveModel(man.primitive)
  return { man, spec: man.kinematics, homes: homesOf(man, build), mmScale: build.scale }
}

function run(label, { spec, homes, mmScale }, stepDeg, turns = 2) {
  const solver = new MechanismSolver(spec, { home: homes, scale: mmScale })
  const total = Math.round((360 * turns) / stepDeg)
  const fails = []
  let worstResidual = 0
  let worstAt = 0
  for (let i = 0; i <= total; i++) {
    const deg = i * stepDeg
    try {
      solver.solveAt((deg * Math.PI) / 180)
      const r = solver.residualInfNorm()
      if (r > worstResidual) {
        worstResidual = r
        worstAt = deg
      }
    } catch (e) {
      fails.push({ deg: deg % 360, msg: String(e.message).slice(0, 80) })
    }
  }
  console.log(
    `  ${label.padEnd(26)} 步长 ${String(stepDeg).padStart(5)}°  ${total + 1} 点  `
      + `失败 ${String(fails.length).padStart(3)}  最大残差 ${worstResidual.toExponential(2)} @ ${worstAt.toFixed(1)}°`,
  )
  if (fails.length) {
    const angles = [...new Set(fails.map((f) => Math.round(f.deg * 10) / 10))].sort((a, b) => a - b)
    console.log(`      失败角度: ${angles.slice(0, 12).join(', ')}${angles.length > 12 ? ' …' : ''}`)
  }
  return fails.length
}

console.log('=== 1) 正向连续播放（步长模拟真实帧间隔）===')
for (const name of ['平行四边形机构']) {
  const cfg = load(name)
  console.log(`\n${name}`)
  for (const step of [3, 1, 0.5, 0.1, 0.02]) run('', cfg, step, step >= 1 ? 2 : 1)
}

console.log('\n=== 2) 反向 / 跳变（拖动驱动角、切换资产）===')
{
  const cfg = load('平行四边形机构')
  const solver = new MechanismSolver(cfg.spec, { home: cfg.homes, scale: cfg.mmScale })
  // 先正向走到 200°，再反向退回去
  for (let i = 0; i <= 2000; i++) solver.solveAt(((i * 0.1) * Math.PI) / 180)
  let backFails = 0
  for (let i = 2000; i >= 0; i--) {
    try {
      solver.solveAt(((i * 0.1) * Math.PI) / 180)
    } catch {
      backFails++
    }
  }
  console.log(`  200° 反向退到 0°（0.1° 步）失败 ${backFails} 次`)
  // 大跳变
  let jumpFails = 0
  const jumpSolver = new MechanismSolver(cfg.spec, { home: cfg.homes, scale: cfg.mmScale })
  for (const deg of [0, 137, 120, 300, 45, 300.0001, 120.0001]) {
    try {
      jumpSolver.solveAt((deg * Math.PI) / 180)
    } catch {
      jumpFails++
    }
  }
  console.log(`  随机大跳变（含 120/300 精确落点）失败 ${jumpFails} / 7`)
}

console.log('\n=== 3) scan() 预扫（App 加载时跑的）===')
for (const name of ['平行四边形机构']) {
  const cfg = load(name)
  const solver = new MechanismSolver(cfg.spec, { home: cfg.homes, scale: cfg.mmScale })
  const bad = solver.scan()
  console.log(`  ${name.padEnd(26)} ${bad ? `失败 @ ${bad.angleDeg}°: ${bad.message.slice(0, 70)}` : '全部通过'}`)
}