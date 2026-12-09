import type { PersonPage } from '@/types'

import { http } from './http'

export interface PersonQuery {
  keyword: string
  page: number
  size: number
}

export function searchPersons(query: PersonQuery): Promise<PersonPage> {
  return http.get<PersonPage>('/api/v1/person/persons', {
    keyword: query.keyword,
    page: query.page,
    size: query.size,
  })
}
