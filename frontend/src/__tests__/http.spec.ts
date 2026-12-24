import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const { requestMock } = vi.hoisted(() => ({ requestMock: vi.fn() }))

// 单测只验证解包与错误映射，不发真实请求：用假的 axios client 顶替 create() 产出
vi.mock('axios', () => {
  const isAxiosError = (error: unknown): boolean =>
    typeof error === 'object' &&
    error !== null &&
    (error as { isAxiosError?: boolean }).isAxiosError === true
  return {
    default: {
      create: vi.fn(() => ({ request: requestMock })),
      isAxiosError,
    },
    isAxiosError,
  }
})

import { ApiError, errorMessage, http, saveFile, setUnauthorizedHandler } from '@/api/http'

function axiosError(status: number, data: unknown): Record<string, unknown> {
  return { isAxiosError: true, message: `Request failed with status ${status}`, response: { status, data } }
}

describe('http 响应解包', () => {
  beforeEach(() => {
    requestMock.mockReset()
    setUnauthorizedHandler(() => {})
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('code=0 时直接返回 envelope.data', async () => {
    requestMock.mockResolvedValueOnce({
      status: 200,
      data: { code: 0, message: '成功', data: { total: 1, items: [] }, trace_id: 't-1' },
    })

    await expect(http.get('/api/v1/person/persons/query', { page: 1 })).resolves.toEqual({
      total: 1,
      items: [],
    })
    expect(requestMock).toHaveBeenCalledWith({
      method: 'GET',
      url: '/api/v1/person/persons/query',
      params: { page: 1 },
    })
  })

  it('code 非 0 时抛 ApiError 并保留 code/status/traceId', async () => {
    requestMock.mockResolvedValueOnce({
      status: 200,
      data: { code: 50301, message: '审计服务不可用，本次请求已拒绝', data: null, trace_id: 't-503' },
    })

    const error = await http.get('/api/v1/person/persons/query').catch((e: unknown) => e)
    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({
      code: 50301,
      status: 200,
      traceId: 't-503',
      message: '审计服务不可用，本次请求已拒绝',
    })
  })

  it('响应缺 envelope 时按格式错误处理', async () => {
    requestMock.mockResolvedValueOnce({ status: 200, data: 'not-an-envelope' })

    const error = await http.get('/api/v1/person/persons/query').catch((e: unknown) => e)
    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({ code: -1, status: 200, message: '响应格式不正确' })
  })

  it('后端 403 错误包裹映射为 ApiError', async () => {
    requestMock.mockRejectedValueOnce(
      axiosError(403, { code: 40301, message: '超出本部门/本楼栋的数据范围', data: null, trace_id: 't-403' }),
    )

    const error = await http.get('/api/v1/person/persons/query').catch((e: unknown) => e)
    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({
      code: 40301,
      status: 403,
      traceId: 't-403',
      message: '超出本部门/本楼栋的数据范围',
    })
  })

  it('网络错误（无响应）落到 code=-1、status=0', async () => {
    requestMock.mockRejectedValueOnce({ isAxiosError: true, message: 'Network Error' })

    const error = await http.get('/healthz').catch((e: unknown) => e)
    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({ code: -1, status: 0, traceId: null, message: 'Network Error' })
  })

  it('401 触发未授权处理器（响应体错误与 HTTP 状态两种路径）', async () => {
    const handler = vi.fn()
    setUnauthorizedHandler(handler)

    requestMock.mockRejectedValueOnce(axiosError(401, { code: 40101, message: '未登录', data: null, trace_id: null }))
    await expect(http.get('/api/v1/audit/logs')).rejects.toBeInstanceOf(ApiError)
    expect(handler).toHaveBeenCalledTimes(1)

    requestMock.mockResolvedValueOnce({
      status: 401,
      data: { code: 40101, message: '未登录', data: null, trace_id: null },
    })
    await expect(http.get('/api/v1/audit/logs')).rejects.toBeInstanceOf(ApiError)
    expect(handler).toHaveBeenCalledTimes(2)
  })

  it('非 401 失败不触发未授权处理器', async () => {
    const handler = vi.fn()
    setUnauthorizedHandler(handler)

    requestMock.mockRejectedValueOnce(axiosError(403, { code: 40300, message: '无权', data: null, trace_id: null }))
    await expect(http.post('/api/v1/person/persons/export', {})).rejects.toBeInstanceOf(ApiError)
    expect(handler).not.toHaveBeenCalled()
  })

  it('upload 以 multipart 提交 file 字段，条件走 query', async () => {
    requestMock.mockResolvedValueOnce({
      status: 200,
      data: { code: 0, message: '成功', data: { total: 1 }, trace_id: null },
    })
    const file = new File(['person_id\nP1\n'], 'persons.csv', { type: 'text/csv' })

    await expect(http.upload('/api/v1/person/persons/import', file, { dry_run: true })).resolves.toEqual({
      total: 1,
    })

    const config = requestMock.mock.calls[0]?.[0] as {
      method: string
      url: string
      data: FormData
      params: Record<string, unknown>
    }
    expect(config.method).toBe('POST')
    expect(config.params).toEqual({ dry_run: true })
    expect(config.data).toBeInstanceOf(FormData)
    expect(config.data.get('file')).toBeInstanceOf(File)
  })
})

describe('http 文件下载', () => {
  beforeEach(() => {
    requestMock.mockReset()
    setUnauthorizedHandler(() => {})
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('成功时返回 Blob 并解析 content-disposition 文件名', async () => {
    const blob = new Blob(['person_id\nP1\n'], { type: 'text/csv' })
    requestMock.mockResolvedValueOnce({
      status: 200,
      data: blob,
      headers: { 'content-disposition': 'attachment; filename="persons_20261218.csv"' },
    })

    const file = await http.download('/api/v1/person/persons/export', { dept_id: 'D0101' })
    expect(file.blob).toBe(blob)
    expect(file.filename).toBe('persons_20261218.csv')
    expect(requestMock).toHaveBeenCalledWith({
      method: 'POST',
      url: '/api/v1/person/persons/export',
      data: { dept_id: 'D0101' },
      responseType: 'blob',
    })
  })

  it('无 content-disposition 时 filename 为 null', async () => {
    requestMock.mockResolvedValueOnce({ status: 200, data: new Blob(['x']), headers: {} })

    const file = await http.download('/api/v1/person/persons/export', {})
    expect(file.filename).toBeNull()
  })

  it('失败时把 Blob 里的 JSON 错误包裹还原为 ApiError', async () => {
    const payload = JSON.stringify({
      code: 40302,
      message: '缺少有效的导出授权单',
      data: null,
      trace_id: 't-40309',
    })
    const body = new Blob([payload], { type: 'application/json' })
    // jsdom 的 Blob 未实现 text()，测试里补上浏览器行为
    Object.defineProperty(body, 'text', { value: () => Promise.resolve(payload) })
    requestMock.mockRejectedValueOnce(axiosError(403, body))

    const error = await http.download('/api/v1/person/persons/export', {}).catch((e: unknown) => e)
    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({
      code: 40302,
      status: 403,
      traceId: 't-40309',
      message: '缺少有效的导出授权单',
    })
  })

  it('失败且响应体不是 JSON 时退回通用错误映射', async () => {
    const body = new Blob(['<html>bad gateway</html>'])
    Object.defineProperty(body, 'text', { value: () => Promise.resolve('<html>bad gateway</html>') })
    requestMock.mockRejectedValueOnce(axiosError(502, body))

    const error = await http.download('/api/v1/person/persons/export', {}).catch((e: unknown) => e)
    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({ code: -1, status: 502 })
  })
})

describe('错误提示与保存文件', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('errorMessage 在带 trace_id 时追加提示', () => {
    expect(errorMessage(new ApiError('无权导出', 40301, 403, 't-1'))).toBe('无权导出（trace_id: t-1）')
    expect(errorMessage(new ApiError('无权导出', 40301, 403, null))).toBe('无权导出')
    expect(errorMessage(new Error('网络异常'))).toBe('网络异常')
    expect(errorMessage('raw')).toBe('请求失败')
  })

  it('errorMessage 对范围不足提示申请授权单', () => {
    expect(errorMessage(new ApiError('超出本部门/本楼栋的数据范围', 40302, 403, 't-2'))).toBe(
      '超出本部门/本楼栋的数据范围，如需访问跨部门/跨楼栋数据请先申请授权单（trace_id: t-2）',
    )
    expect(errorMessage(new ApiError('缺少有效的导出授权单', 40302, 403, null))).toBe(
      '缺少有效的导出授权单',
    )
  })

  it('saveFile 优先用响应头文件名，缺省用 fallback', () => {
    const createObjectURL = vi.fn(() => 'blob:mock')
    Object.defineProperty(URL, 'createObjectURL', { value: createObjectURL, configurable: true })
    const revokeObjectURL = vi.fn()
    Object.defineProperty(URL, 'revokeObjectURL', { value: revokeObjectURL, configurable: true })
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})

    saveFile({ blob: new Blob(['a']), filename: 'persons.csv' }, 'fallback.csv')
    saveFile({ blob: new Blob(['b']), filename: null }, 'fallback.csv')

    const anchors = clickSpy.mock.instances.map((instance) => instance as unknown as HTMLAnchorElement)
    expect(anchors.map((anchor) => anchor.download)).toEqual(['persons.csv', 'fallback.csv'])
    expect(anchors.every((anchor) => anchor.href === 'blob:mock')).toBe(true)
    expect(clickSpy).toHaveBeenCalledTimes(2)
    expect(revokeObjectURL).toHaveBeenCalledTimes(2)
  })
})
