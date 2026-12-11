import type { IngestBatchItem, IngestBatchPage } from '@/types'

import { http } from './http'

const BASE = '/api/v1/ops/ingest/batches'

export interface IngestBatchQuery {
  source_system?: string
  dataset?: string
  status?: number
  page: number
  size: number
}

export function listIngestBatches(query: IngestBatchQuery): Promise<IngestBatchPage> {
  return http.get<IngestBatchPage>(BASE, {
    source_system: query.source_system,
    dataset: query.dataset,
    status: query.status,
    page: query.page,
    size: query.size,
  })
}

export function retryIngestBatch(batchId: string): Promise<IngestBatchItem> {
  return http.post<IngestBatchItem>(`${BASE}/${encodeURIComponent(batchId)}/retry`)
}
