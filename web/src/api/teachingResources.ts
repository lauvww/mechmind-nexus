/** 知识点 ↔ 三维教学资源关联接口（多对多）。 */
import { http } from './http'
import type {
  AssetTeachingLinksResponse,
  TeachingExperimentItem,
  TeachingResourceItem,
  TeachingResourcesResponse,
} from './types'

const BASE = '/v1/mechmind'

export async function getTeachingResources(
  kpId: number,
  includeDrafts = false,
): Promise<TeachingResourcesResponse> {
  const { data } = await http.get<TeachingResourcesResponse>(
    `${BASE}/knowledge-points/${kpId}/teaching-resources`,
    { params: includeDrafts ? { include_drafts: true } : undefined },
  )
  return data
}

export async function addTeachingResource(
  kpId: number,
  payload: {
    asset_id: number
    display_role?: 'primary' | 'supplementary' | 'reference'
    focus_nodes?: string[]
    node_notes?: Record<string, string>
    learning_note?: string
    display_order?: number
  },
): Promise<TeachingResourceItem> {
  const { data } = await http.post<TeachingResourceItem>(
    `${BASE}/knowledge-points/${kpId}/teaching-resources`,
    payload,
  )
  return data
}

export async function updateTeachingResource(
  kpId: number,
  linkId: number,
  payload: Partial<{
    display_role: 'primary' | 'supplementary' | 'reference'
    focus_nodes: string[]
    node_notes: Record<string, string>
    learning_note: string
    display_order: number
  }>,
): Promise<TeachingResourceItem> {
  const { data } = await http.patch<TeachingResourceItem>(
    `${BASE}/knowledge-points/${kpId}/teaching-resources/${linkId}`,
    payload,
  )
  return data
}

export async function removeTeachingResource(kpId: number, linkId: number): Promise<void> {
  await http.delete(`${BASE}/knowledge-points/${kpId}/teaching-resources/${linkId}`)
}

export async function reorderTeachingResources(
  kpId: number,
  linkIds: number[],
): Promise<TeachingResourcesResponse> {
  const { data } = await http.post<TeachingResourcesResponse>(
    `${BASE}/knowledge-points/${kpId}/teaching-resources/reorder`,
    { link_ids: linkIds },
  )
  return data
}

export async function setPrimaryTeachingResource(
  kpId: number,
  linkId: number,
): Promise<TeachingResourceItem> {
  const { data } = await http.post<TeachingResourceItem>(
    `${BASE}/knowledge-points/${kpId}/teaching-resources/${linkId}/primary`,
  )
  return data
}

export async function setFocusNodes(
  kpId: number,
  linkId: number,
  focusNodes: string[],
): Promise<TeachingResourceItem> {
  const { data } = await http.put<TeachingResourceItem>(
    `${BASE}/knowledge-points/${kpId}/teaching-resources/${linkId}/focus-nodes`,
    { focus_nodes: focusNodes },
  )
  return data
}

export async function setNodeNotes(
  kpId: number,
  linkId: number,
  nodeNotes: Record<string, string>,
): Promise<TeachingResourceItem> {
  const { data } = await http.put<TeachingResourceItem>(
    `${BASE}/knowledge-points/${kpId}/teaching-resources/${linkId}/node-notes`,
    { node_notes: nodeNotes },
  )
  return data
}

/** 知识点关联虚拟实验查询。 */
export async function getTeachingExperiments(kpId: number): Promise<TeachingExperimentItem[]> {
  const { data } = await http.get<{ experiments: TeachingExperimentItem[] }>(
    `${BASE}/knowledge-points/${kpId}/teaching-experiments`,
  )
  return data.experiments
}

export async function addTeachingExperiment(
  kpId: number,
  payload: { experiment_id: number; display_order?: number; learning_note?: string },
): Promise<TeachingExperimentItem> {
  const { data } = await http.post<TeachingExperimentItem>(
    `${BASE}/knowledge-points/${kpId}/teaching-experiments`,
    payload,
  )
  return data
}

export async function updateTeachingExperiment(
  kpId: number,
  experimentId: number,
  payload: { display_order?: number; learning_note?: string },
): Promise<TeachingExperimentItem> {
  const { data } = await http.patch<TeachingExperimentItem>(
    `${BASE}/knowledge-points/${kpId}/teaching-experiments/${experimentId}`,
    payload,
  )
  return data
}

export async function removeTeachingExperiment(kpId: number, experimentId: number): Promise<void> {
  await http.delete(`${BASE}/knowledge-points/${kpId}/teaching-experiments/${experimentId}`)
}

export async function reorderTeachingExperiments(
  kpId: number,
  experimentIds: number[],
): Promise<{ experiments: TeachingExperimentItem[] }> {
  const { data } = await http.post<{ experiments: TeachingExperimentItem[] }>(
    `${BASE}/knowledge-points/${kpId}/teaching-experiments/reorder`,
    { experiment_ids: experimentIds },
  )
  return data
}

export async function getAssetTeachingLinks(assetId: number): Promise<AssetTeachingLinksResponse> {
  const { data } = await http.get<AssetTeachingLinksResponse>(
    `${BASE}/assets3d/${assetId}/teaching-links`,
  )
  return data
}
