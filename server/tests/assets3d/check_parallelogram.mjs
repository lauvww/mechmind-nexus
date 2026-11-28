/**
 * 独立判定：平行四边形的从动件转角必须**恒等于**主动件转角。
 *
 * 这是平行四边形四杆的定义性质（AB ∥ DC 且 AB = DC），不依赖任何闭式交点公式，
 * 所以能用来判断「120° 处 1e-10 rad 的差异」是求解器错，还是参考实现的条件数问题。
 *
 * 用法（项目根）：
 *   cd web && ./node_modules/.bin/esbuild ../server/tests/assets3d/check_parallelogram.mjs \
 *     --bundle --platform=node --format=esm --alias:three=$(pwd)/node_modules/three \
 *     --outfile=/tmp/opencode/check_parallelogram.mjs
 *   node /tmp/opencode/check_parallelogram.mjs
 */
import fs from 'node:fs'
import * as THREE from 'three'
import { MechanismSolver } from '../../../web/src/three/kinematics.ts'
import { buildPrimitiveModel } from '../../../web/src/three/primitiveModel.ts'

const ROOT = process.env.MM_ROOT ?? process.cwd()
const man = JSON.parse(
  fs.readFileSync(`${ROOT}/assets3d/manifests/平行四边形机构.json`, 'utf8'),
)
const spec = man.kinematics

// build.home 是「节点建模位置」；参数化资产的构件节点 position 从 primitive 里取
// 比例从 buildPrimitiveModel 取，不写死常量
const build = buildPrimitiveModel(man.primitive)
const mmScale = build.scale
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
const homes = homesOf(man, build)
console.log('home:', [...homes.entries()].map(([k, v]) => `${k}=(${v.x},${v.y},${v.z})`).join('  '))

// 用真实场景比例：参数化资产把 mm 归一化到单位尺寸（与 buildPrimitiveModel 一致）
const solver = new MechanismSolver(spec, { home: homes, scale: mmScale })
console.log('scale =', mmScale)

const norm = (a) => Math.abs(((a + Math.PI) % (2 * Math.PI)) - Math.PI)
const angleOf = (pose, id) => {
  const r = pose.rotation.get(id)
  return r ?? 0
}

let worst = 0
let worstAt = 0
let pose = solver.restPose()
for (let i = 0; i <= 3600; i++) {
  const deg = i * 0.1
  pose = solver.solveAt((deg * Math.PI) / 180)
  const d1 = angleOf(pose, 'link1')
  const d3 = angleOf(pose, 'link3')
  const diff = norm(d3 - d1)
  if (diff > worst) {
    worst = diff
    worstAt = deg
  }
}
console.log(`\n平行四边形恒等式  dθ(link3) ≡ dθ(link1)`)
console.log(`  0..360° 每 0.1°（3601 点）最大偏差 ${worst.toExponential(3)} rad，出现在 ${worstAt.toFixed(1)}°`)

console.log('\n120° 附近逐点（0.02° 步长）：')
for (let deg = 119.8; deg <= 120.2 + 1e-9; deg += 0.02) {
  const p = solver.solveAt((deg * Math.PI) / 180)
  const d1 = angleOf(p, 'link1')
  const d3 = angleOf(p, 'link3')
  console.log(
    `  ${deg.toFixed(2)}°  Δθ = ${norm(d3 - d1).toExponential(3)} rad` +
      `   残差 = ${solver.residualInfNorm().toExponential(3)}`,
  )
}

// 换一条判定路径：直接用铰点世界坐标核对「从动件上的 C 是否等于连杆上的 C」
console.log('\n铰点世界坐标核对（120°）：')
const p120 = solver.solveAt((120 * Math.PI) / 180)
for (const [a, b] of [
  ['link1.B', 'link2.B'],
  ['link2.C', 'link3.C'],
]) {
  const [ba, pa] = a.split('.')
  const [bb, pb] = b.split('.')
  const va = solver.pointWorld(ba, pa)
  const vb = solver.pointWorld(bb, pb)
  console.log(`  ${a} vs ${b}: ${va.distanceTo(vb).toExponential(3)} mm`)
}