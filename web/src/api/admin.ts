/** 管理端接口：LLM 供应商与用量、用户管理。 */
import { http } from './http'
import type { LLMProvider } from './types'

export interface ProviderInput {
  name: string
  base_url: string
  api_key?: string
  model_fast?: string
  model_standard?: string
  model_pro?: string
  embedding_model?: string
  input_price_per_mtok?: number
  output_price_per_mtok?: number
  is_enabled?: boolean
  is_default?: boolean
}

export async function listProviders(): Promise<LLMProvider[]> {
  const { data } = await http.get<{ providers: LLMProvider[] }>('/v1/mechmind/admin/llm/providers')
  return data.providers
}

export async function createProvider(payload: ProviderInput): Promise<LLMProvider> {
  const { data } = await http.post<LLMProvider>('/v1/mechmind/admin/llm/providers', payload)
  return data
}

export async function updateProvider(
  providerId: number,
  payload: ProviderInput,
): Promise<LLMProvider> {
  const { data } = await http.patch<LLMProvider>(
    `/v1/mechmind/admin/llm/providers/${providerId}`,
    payload,
  )
  return data
}

export async function deleteProvider(providerId: number): Promise<void> {
  await http.delete(`/v1/mechmind/admin/llm/providers/${providerId}`)
}

export async function testProvider(
  providerId: number,
): Promise<{ ok: boolean; error: string | null; checked_at: string | null }> {
  const { data } = await http.post(`/v1/mechmind/admin/llm/providers/${providerId}/test`)
  return data
}

export interface UsageReport {
  totals: {
    calls: number
    prompt_tokens: number
    completion_tokens: number
    tokens: number
    cost_usd: number
  }
  by_day: Array<{
    date: string
    prompt_tokens: number
    completion_tokens: number
    cost_usd: number
    calls: number
  }>
  by_model: Array<{
    model: string
    prompt_tokens: number
    completion_tokens: number
    cost_usd: number
    calls: number
  }>
}

export async function usageReport(days = 30): Promise<UsageReport> {
  const { data } = await http.get<UsageReport>('/v1/mechmind/admin/llm/usage', {
    params: { days },
  })
  return data
}

export async function providerStatus(): Promise<{
  configured: boolean
  source?: string
  name?: string
  base_url?: string
  models?: Record<string, string>
  embedding_model?: string
  reason?: string
}> {
  const { data } = await http.get('/v1/mechmind/admin/llm/status')
  return data
}
