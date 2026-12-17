import type {
  PersonCleaningReport,
  PersonConsentPage,
  PersonFace,
  PersonImportResult,
  PersonItem,
  PersonPage,
  PersonReconcileReport,
  PersonTransformReport,
  PersonValidationReport,
} from '@/types'

import { http, type DownloadedFile } from './http'

export interface PersonQuery {
  keyword: string
  page: number
  size: number
}

export function searchPersons(query: PersonQuery): Promise<PersonPage> {
  // 关键词走请求体，避免姓名等敏感条件进入 URL 与访问日志
  return http.post<PersonPage>('/api/v1/person/persons/query', query)
}

function personPath(personId: string): string {
  return `/api/v1/person/persons/${encodeURIComponent(personId)}`
}

export function getPersonDetail(personId: string): Promise<PersonItem> {
  return http.get<PersonItem>(personPath(personId))
}

export function getPersonFace(personId: string): Promise<PersonFace> {
  return http.get<PersonFace>(`${personPath(personId)}/face`)
}

export function listPersonConsents(
  personId: string,
  page: number,
  size: number,
): Promise<PersonConsentPage> {
  return http.get<PersonConsentPage>(`${personPath(personId)}/consents`, { page, size })
}

/** 批量导出：条件走请求体，响应为 CSV 文件流（另需有效导出授权单）。 */
export function exportPersons(deptId: string, keyword?: string): Promise<DownloadedFile> {
  const text = keyword?.trim()
  return http.download('/api/v1/person/persons/export', {
    dept_id: deptId.trim(),
    keyword: text ? text : null,
  })
}

export function importPersons(file: File): Promise<PersonImportResult> {
  return http.upload<PersonImportResult>('/api/v1/person/persons/import', file)
}

export function validatePersons(page: number, size: number): Promise<PersonValidationReport> {
  return http.get<PersonValidationReport>('/api/v1/person/persons/validation', { page, size })
}

export function previewPersonCleaning(deptId?: string): Promise<PersonCleaningReport> {
  return http.get<PersonCleaningReport>('/api/v1/person/persons/cleaning', optionalDept(deptId))
}

export function applyPersonCleaning(deptId?: string): Promise<PersonCleaningReport> {
  return http.post<PersonCleaningReport>(
    '/api/v1/person/persons/cleaning',
    undefined,
    optionalDept(deptId),
  )
}

export function transformPersons(
  file: File,
  sourceSystem: string,
): Promise<PersonTransformReport> {
  return http.upload<PersonTransformReport>('/api/v1/person/persons/transform', file, {
    source_system: sourceSystem.trim(),
  })
}

export function reconcilePersons(file: File, sourceSystem: string): Promise<PersonReconcileReport> {
  return http.upload<PersonReconcileReport>('/api/v1/person/persons/reconcile', file, {
    source_system: sourceSystem.trim(),
  })
}

function optionalDept(deptId?: string): Record<string, unknown> | undefined {
  const text = deptId?.trim()
  return text ? { dept_id: text } : undefined
}
