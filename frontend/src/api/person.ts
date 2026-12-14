import type { PersonPage } from '@/types'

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
