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

export interface DownloadedFile {
  blob: Blob
  filename: string | null
}

function filenameFrom(disposition: string | undefined): string | null {
  if (!disposition) {
    return null
  }
  const match = /filename="?([^";]+)"?/.exec(disposition)
  return match ? match[1] : null
}

/** 文件流下载：成功即拿到 Blob，失败时把 JSON 错误包裹解回 ApiError。 */
async function requestBlob(config: AxiosRequestConfig): Promise<DownloadedFile> {
  try {
    const response = await client.request<Blob>({ ...config, responseType: 'blob' })
    return {
      blob: response.data,
      filename: filenameFrom(response.headers['content-disposition'] as string | undefined),
    }
  } catch (error) {
    if (axios.isAxiosError(error)) {
      const status = error.response?.status ?? 0
      const body = error.response?.data
      if (body instanceof Blob) {
        let parsed: Partial<ApiEnvelope<unknown>> | null = null
        try {
          parsed = JSON.parse(await body.text()) as Partial<ApiEnvelope<unknown>>
        } catch {
          parsed = null
        }
        if (parsed && typeof parsed.code === 'number') {
          const apiError = new ApiError(
            parsed.message ?? '请求失败',
            parsed.code,
            status,
            parsed.trace_id ?? null,
          )
          if (status === 401) {
            unauthorizedHandler?.()
          }
          throw apiError
        }
      }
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
  post<T>(url: string, data?: unknown, params?: Record<string, unknown>): Promise<T> {
    return request<T>({ method: 'POST', url, data, params })
  },
  /** 文件上传：以 multipart 提交单个 file 字段，其余条件走 query。 */
  upload<T>(url: string, file: File, params?: Record<string, unknown>): Promise<T> {
    const form = new FormData()
    form.append('file', file)
    return request<T>({ method: 'POST', url, data: form, params })
  },
  /** 条件走请求体、响应为文件流的接口（如人员导出）。 */
  download(url: string, data: unknown): Promise<DownloadedFile> {
    return requestBlob({ method: 'POST', url, data })
  },
}

/** 触发浏览器下载，文件名优先取响应头，缺省用 fallback。 */
export function saveFile(file: DownloadedFile, fallback: string): void {
  const url = URL.createObjectURL(file.blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = file.filename ?? fallback
  anchor.click()
  URL.revokeObjectURL(url)
}

const GRANT_HINT_CODES = new Set([40302, 40303])
const GRANT_HINT = '，如需访问跨部门/跨楼栋数据请先申请授权单'

export function errorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    const message =
      GRANT_HINT_CODES.has(error.code) && !error.message.includes('授权单')
        ? `${error.message}${GRANT_HINT}`
        : error.message
    return error.traceId ? `${message}（trace_id: ${error.traceId}）` : message
  }
  if (error instanceof Error) {
    return error.message
  }
  return '请求失败'
}
