/**
 * axios 封装：统一 baseURL、Bearer Token、错误提示与 401 兜底。
 *
 * 约定：
 * - 所有请求走相对路径 `/api/...`，开发时由 Vite 代理，生产时同源；
 * - 401 时清空本地令牌并跳登录页（避免死循环：登录接口本身不触发跳转）。
 */
import axios, { AxiosError, type AxiosInstance } from 'axios'
import { ElMessage } from 'element-plus'

const TOKEN_KEY = 'mechmind_token'

export const http: AxiosInstance = axios.create({
  baseURL: '/api',
  timeout: 120000,
})

http.interceptors.request.use((config) => {
  const token = localStorage.getItem(TOKEN_KEY)
  if (token) {
    config.headers = config.headers ?? {}
    config.headers.Authorization = `Bearer ${token}`
  }
  return config
})

http.interceptors.response.use(
  (response) => response,
  (error: AxiosError<{ detail?: unknown }>) => {
    const status = error.response?.status
    const detail = error.response?.data?.detail
    let message = error.message || '请求失败'

    if (typeof detail === 'string') {
      message = detail
    } else if (Array.isArray(detail)) {
      // FastAPI 校验错误：取第一条的 msg
      const first = detail[0] as { msg?: string } | undefined
      message = first?.msg ?? message
    } else if (detail && typeof detail === 'object') {
      message = JSON.stringify(detail)
    }

    if (status === 401) {
      localStorage.removeItem(TOKEN_KEY)
      localStorage.removeItem('mechmind_user')
      // 只删 localStorage 不够：Pinia 里的 user 还在，界面继续显示"已登录"，
      // 之后每个受保护接口都 401，用户卡在"登录了但什么都用不了"的半登录态。
      // 用事件通知 main.ts 重置 store 并走 router.replace（不产生后退记录）。
      window.dispatchEvent(new CustomEvent('mechmind:unauthorized'))
    }
    ElMessage.error(message)
    return Promise.reject(error)
  },
)

export function setToken(token: string): void {
  localStorage.setItem(TOKEN_KEY, token)
}

export function clearToken(): void {
  localStorage.removeItem(TOKEN_KEY)
  localStorage.removeItem('mechmind_user')
}

export function getToken(): string | null {
  return localStorage.getItem(TOKEN_KEY)
}

/**
 * 通用的 fetch + SSE 读取器。
 * EventSource 只支持 GET，而我们的流式接口是 POST，所以用 fetch 手动解析。
 */
export interface SseEvent {
  event: string
  data: unknown
}

export async function postSse(
  url: string,
  body: unknown,
  onEvent: (event: SseEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  const token = getToken()
  const response = await fetch(`/api${url}`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: JSON.stringify(body),
    signal,
  })
  if (!response.ok) {
    const text = await response.text()
    throw new Error(`SSE 请求失败 ${response.status}: ${text.slice(0, 300)}`)
  }
  if (!response.body) {
    throw new Error('浏览器不支持流式响应')
  }

  const reader = response.body.getReader()
  const decoder = new TextDecoder('utf-8')
  let buffer = ''

  const flush = (chunk: string) => {
    // SSE 帧之间用空行分隔
    for (const block of chunk.split('\n\n')) {
      if (!block.trim()) continue
      let eventName = 'message'
      const dataLines: string[] = []
      for (const line of block.split('\n')) {
        if (line.startsWith('event:')) {
          eventName = line.slice(6).trim()
        } else if (line.startsWith('data:')) {
          dataLines.push(line.slice(5).trim())
        }
      }
      if (!dataLines.length) continue
      const raw = dataLines.join('\n')
      let parsed: unknown = raw
      try {
        parsed = JSON.parse(raw)
      } catch {
        /* 保留原始字符串 */
      }
      onEvent({ event: eventName, data: parsed })
    }
  }

  while (true) {
    const { done, value } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    const parts = buffer.split('\n\n')
    buffer = parts.pop() ?? ''
    for (const part of parts) {
      flush(part + '\n\n')
    }
  }
  if (buffer.trim()) flush(buffer)
}
