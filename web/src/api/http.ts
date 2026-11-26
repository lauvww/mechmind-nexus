/**
 * axios 封装：统一 baseURL、Bearer Token、错误提示与 401 兜底。
 *
 * 约定：
 * - 所有请求走相对路径 `/api/...`，开发时由 Vite 代理，生产时同源；
 * - 401 时清空本地令牌并跳登录页（避免死循环：登录接口本身不触发跳转）。
 */
import axios, { AxiosError, type AxiosInstance } from 'axios'
import { ElMessage } from 'element-plus'

export const TOKEN_KEY = 'mechmind_token'
export const USER_KEY = 'mechmind_user'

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

/** 统一 401：只清理一次并跳转，避免并发请求刷出多条提示/多次路由替换。 */
let lastUnauthorizedAt = 0

export function handleUnauthorized(): void {
  const now = Date.now()
  if (now - lastUnauthorizedAt < 1200) return
  lastUnauthorizedAt = now
  localStorage.removeItem(TOKEN_KEY)
  localStorage.removeItem(USER_KEY)
  // 只删 localStorage 不够：Pinia 里的 user 还在，界面继续显示"已登录"。
  window.dispatchEvent(new CustomEvent('mechmind:unauthorized'))
}

/** 非 2xx 的 SSE 响应：保留状态码，页面不再靠 message.includes('401') 猜。 */
export class SseRequestError extends Error {
  status: number
  detail: string

  constructor(status: number, detail: string) {
    super(detail || `SSE 请求失败 ${status}`)
    this.name = 'SseRequestError'
    this.status = status
    this.detail = detail
  }
}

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

    // 登录/注册接口的 401 是“密码错误”，不是会话过期；不能清掉别的标签页令牌。
    const isAuthRequest = Boolean(error.config?.url?.includes('/auth/login') || error.config?.url?.includes('/auth/register'))
    if (status === 401 && !isAuthRequest) handleUnauthorized()
    ElMessage.error(message)
    return Promise.reject(error)
  },
)

export function setToken(token: string): void {
  localStorage.setItem(TOKEN_KEY, token)
}

export function clearToken(): void {
  localStorage.removeItem(TOKEN_KEY)
  localStorage.removeItem(USER_KEY)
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
    let detail = text.slice(0, 300)
    try {
      const parsed = JSON.parse(text) as { detail?: unknown }
      if (typeof parsed.detail === 'string') detail = parsed.detail
    } catch {
      // 非 JSON 错误响应保留截断文本
    }
    if (response.status === 401) handleUnauthorized()
    throw new SseRequestError(response.status, detail)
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
