/**
 * 媒体地址归一（上传 UUID / 外部 URL / 本地路径）。
 *
 * 早期一律拼成 `/api/media/<值>`，外部地址会变成 `/api/media/https://...`
 * 必然 404；`blob:` / `data:` 与前导 `/` 也要放行。3D 资产页与章节学习
 * 工作区共用这一份，不再各写一份。
 */
export function mediaUrl(value: string | null | undefined): string {
  if (!value) return ''
  if (/^https?:\/\//i.test(value)) return value
  if (/^(blob:|data:)/i.test(value)) return value
  if (value.startsWith('/')) return value
  // 三维资产 GLB：assets.glb_path 存相对 assets3d/models 的路径（不是 media_files 的 uuid）
  if (/\.glb$/i.test(value) || value.startsWith('assets3d/') || value.startsWith('models/')) {
    return `/api/assets3d/models/${encodeURIComponentPath(value)}`
  }
  return `/api/media/${value}`
}

/** 路径逐段 encodeURIComponent，保留 `/` 分隔符（GLB 路径含中文与空格）。 */
function encodeURIComponentPath(value: string): string {
  return value
    .split('/')
    .map((segment) => encodeURIComponent(segment))
    .join('/')
}
