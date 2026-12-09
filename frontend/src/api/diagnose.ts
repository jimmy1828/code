import type { DiagnoseResult } from '@/types'

import { http } from './http'

export interface DiagnoseQuery {
  gate_id: string
  start: string
  end: string
}

export function diagnoseAttribution(query: DiagnoseQuery): Promise<DiagnoseResult> {
  return http.get<DiagnoseResult>('/api/v1/diagnose/attribution', { ...query })
}
