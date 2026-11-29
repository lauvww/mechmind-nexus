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
  return `/api/media/${value}`
}
