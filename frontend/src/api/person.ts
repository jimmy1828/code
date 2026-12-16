import type { PersonConsentPage, PersonFace, PersonItem, PersonPage } from '@/types'

import { http } from './http'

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
