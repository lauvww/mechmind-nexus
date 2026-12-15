/** 参数化曲柄滑块：几何生成、约束求解与解析解一致性（Vitest，无 WebGL）。 */
import { describe, expect, it } from 'vitest'
import * as THREE from 'three'
import {
  buildCrankSliderKinematics,
  buildCrankSliderPrimitive,
  buildPrimitiveModel,
  crankSliderGeometryError,
  rebuildCrankSliderManifest,
} from './primitiveModel'
import { MechanismSolver } from './kinematics'

function buildSolver(crank: number, rod: number, sliderLength = 80, sliderHeight = 50) {
  const geometry = { crankLength: crank, rodLength: rod, sliderLength, sliderHeight }
  const built = buildPrimitiveModel(buildCrankSliderPrimitive(geometry))
  const spec = buildCrankSliderKinematics(geometry)
  const home = new Map<string, THREE.Vector3>()
  for (const body of spec.bodies) {
    const node = built.root.getObjectByName(body.node)
    expect(node).toBeTruthy()
    home.set(body.id, node!.position.clone())
  }
  built.root.updateMatrixWorld(true)
  const solver = new MechanismSolver(spec, { scale: built.scale, home })
  return { built, solver, geometry }
}

describe('crank-slider primitive builder', () => {
  it('rejects rod length not greater than crank length', () => {
    expect(crankSliderGeometryError({ crankLength: 140, rodLength: 360, sliderLength: 80, sliderHeight: 50 })).toBeNull()
    expect(
      crankSliderGeometryError({ crankLength: 200, rodLength: 180, sliderLength: 80, sliderHeight: 50 }),
    ).toContain('无法形成有效的完整运动周期')
  })

  it('keeps geometry joints and kinematics points in the same coordinates', () => {
    const { built } = buildSolver(140, 360)
    const crank = built.root.getObjectByName('曲柄')!
    const rod = built.root.getObjectByName('连杆')!
    const slider = built.root.getObjectByName('滑块')!
    const s = built.scale
    expect(crank.position.x).toBeCloseTo(0, 8)
    expect(crank.position.y).toBeCloseTo(0, 8)
    expect(rod.position.x / s).toBeCloseTo(140, 6)
    expect(rod.position.y / s).toBeCloseTo(0, 6)
    expect(slider.position.x / s).toBeCloseTo(140 + 360, 6)
    // 几何最大边约 = 曲柄+连杆+滑块半长+100-(-160) = 800
    expect(1 / s).toBeGreaterThan(700)
    expect(1 / s).toBeLessThan(1100)
  })

  it('matches analytic slider position over a full revolution and has no failed scan points', () => {
    const r = 140
    const l = 360
    const { solver, built } = buildSolver(r, l)
    expect(solver.scan()).toBeNull()
    solver.reset()
    for (let deg = 0; deg <= 360; deg += 2) {
      const theta = (deg * Math.PI) / 180
      solver.solveAt(theta)
      expect(solver.residualInfNorm()).toBeLessThan(1e-8)
      const world = solver.pointWorld('slider', 'C')
      const xMm = world.x / built.scale
      const analytic = r * Math.cos(theta) + Math.sqrt(l * l - (r * Math.sin(theta)) ** 2)
      expect(Math.abs(xMm - analytic)).toBeLessThan(1e-2)
      const yMm = world.y / built.scale
      expect(Math.abs(yMm)).toBeLessThan(1e-2)
      expect(Math.abs(solver.bodyRotationDeg('crank')! - deg)).toBeLessThan(1e-2)
    }
  })

  it('rebuilds geometry and constraints consistently when dimensions change', () => {
    const base = { nodes: { 曲柄: {}, 连杆: {}, 滑块: {}, 机架与导轨: {} }, motions: [] }
    const next = rebuildCrankSliderManifest(base, {
      crankLength: 100,
      rodLength: 420,
      sliderLength: 60,
      sliderHeight: 40,
    })
    const primitive = next.primitive as ReturnType<typeof buildCrankSliderPrimitive>
    const kinematics = next.kinematics as ReturnType<typeof buildCrankSliderKinematics>
    const rod = primitive.root.geometry.type === 'assembly'
      ? primitive.root.geometry.children.find((c) => c.id === '连杆')!
      : null
    expect(rod?.position?.[0]).toBe(100)
    expect(kinematics.points.rod.C[0]).toBe(520)
    expect(kinematics.drivers[0]).toMatchObject({ type: 'angle', body: 'crank' })
  })
})
