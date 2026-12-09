import axios, { type AxiosRequestConfig } from 'axios'

export interface ApiEnvelope<T> {
  code: number
  message: string
  data: T
  trace_id: string | null
}

export class ApiError extends Error {
  readonly code: number
  readonly status: number
  readonly traceId: string | null

  constructor(message: string, code: number, status: number, traceId: string | null) {
    super(message)
    this.name = 'ApiError'
    this.code = code
    this.status = status
    this.traceId = traceId
  }
}

let unauthorizedHandler: (() => void) | null = null

export function setUnauthorizedHandler(handler: () => void): void {
  unauthorizedHandler = handler
}

const client = axios.create({
  baseURL: '',
  timeout: 20000,
  withCredentials: true,
  headers: { 'X-Requested-With': 'XMLHttpRequest' },
})

function toApiError(error: unknown): ApiError {
  if (axios.isAxiosError(error)) {
    const status = error.response?.status ?? 0
    const body = error.response?.data as Partial<ApiEnvelope<unknown>> | undefined
    if (body && typeof body.code === 'number') {
      return new ApiError(body.message ?? '请求失败', body.code, status, body.trace_id ?? null)
    }
    return new ApiError(error.message || '网络请求失败', -1, status, null)
  }
  return new ApiError('未知错误', -1, 0, null)
}

async function request<T>(config: AxiosRequestConfig): Promise<T> {
  try {
    const response = await client.request<ApiEnvelope<T>>(config)
    const envelope = response.data
    if (!envelope || typeof envelope.code !== 'number') {
      throw new ApiError('响应格式不正确', -1, response.status, null)
    }
    if (envelope.code !== 0) {
      throw new ApiError(envelope.message, envelope.code, response.status, envelope.trace_id)
    }
    return envelope.data
  } catch (error) {
    if (error instanceof ApiError) {
      if (error.status === 401) {
        unauthorizedHandler?.()
      }
      throw error
    }
    const apiError = toApiError(error)
    if (apiError.status === 401) {
      unauthorizedHandler?.()
    }
    throw apiError
  }
}

export const http = {
  get<T>(url: string, params?: Record<string, unknown>): Promise<T> {
    return request<T>({ method: 'GET', url, params })
  },
  post<T>(url: string, data?: unknown): Promise<T> {
    return request<T>({ method: 'POST', url, data })
  },
}

export function errorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    return error.traceId ? `${error.message}（trace_id: ${error.traceId}）` : error.message
  }
  if (error instanceof Error) {
    return error.message
  }
  return '请求失败'
}
