/** 三维教学资源：能力标签与节点显示名（只依据真实 Manifest 字段判断）。 */
import type { TeachingCapabilities } from '@/api/types'

function record(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {}
}

export function manifestNodes(manifest: Record<string, unknown> | null | undefined): Array<{ name: string; label: string }> {
  const raw = record(manifest).nodes
  if (Array.isArray(raw)) {
    return raw
      .filter((item): item is string => typeof item === 'string' && Boolean(item))
      .map((name) => ({ name, label: name }))
  }
  const nodes = record(raw)
  return Object.entries(nodes).map(([name, info]) => {
    const label = typeof record(info).label === 'string' ? String(record(info).label).trim() : ''
    return { name, label: label || name }
  })
}

export function manifestCapabilities(manifest: Record<string, unknown> | null | undefined): TeachingCapabilities {
  const data = record(manifest)
  const nodes = manifestNodes(data)
  const steps = data.assembly_steps
  const motions = data.motions
  const kinematics = data.kinematics
  return {
    structure: nodes.length > 0,
    explode: Boolean(data.explode),
    assembly: Array.isArray(steps) && steps.length > 0,
    motion: (Array.isArray(motions) && motions.length > 0) || Boolean(kinematics),
  }
}

export function capabilityTags(capabilities: TeachingCapabilities): string[] {
  const tags: string[] = []
  if (capabilities.structure) tags.push('结构观察')
  if (capabilities.explode) tags.push('爆炸展示')
  if (capabilities.assembly) tags.push('装配演示')
  if (capabilities.motion) tags.push('运动演示')
  return tags
}

export function hasAnyCapability(capabilities: TeachingCapabilities): boolean {
  return capabilities.structure || capabilities.explode || capabilities.assembly || capabilities.motion
}

export function nodeLabel(
  manifest: Record<string, unknown> | null | undefined,
  name: string,
  nodeLabels?: Record<string, string>,
): string {
  if (nodeLabels?.[name]) return nodeLabels[name]
  return manifestNodes(manifest).find((node) => node.name === name)?.label || name
}

export const TEACHING_ROLE_LABEL: Record<string, string> = {
  primary: '主资源',
  supplementary: '补充资源',
  reference: '参考资源',
}

export const TEACHING_ROLE_TONE: Record<string, 'primary' | 'success' | 'info'> = {
  primary: 'primary',
  supplementary: 'success',
  reference: 'info',
}
