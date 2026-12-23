export interface AuthUser {
  user_id: string
  role: string
  dept_ids: string[]
  building_ids: string[]
  /** 能力码清单（`资源:动作`），由后端 Casbin 策略表计算，仅用于界面门禁 */
  capabilities: string[]
}

export interface PersonItem {
  person_id: string
  student_no: string | null
  staff_no: string | null
  name: string
  dept_id: string
  dept_name: string | null
  person_type: number
  status: number
  source_system: string
  updated_at: string
}

export interface PersonPage {
  total: number
  page: number
  size: number
  items: PersonItem[]
  grant_id?: number
}

export interface PersonFace {
  person_id: string
  has_record: boolean
  status: number | null
  status_label: string
  feature_version: number | null
  captured_at: string | null
  source_system: string | null
  updated_at: string | null
}

export interface PersonConsent {
  consent_id: number
  purpose_code: string
  purpose_label: string
  consent_at: string
  withdraw_at: string | null
  active: boolean
  evidence_ref: string
}

export interface PersonConsentPage {
  total: number
  page: number
  size: number
  items: PersonConsent[]
  grant_id?: number
}

export interface PersonImportResult {
  dataset: string
  total: number
  written: number
}

export interface PersonValidationIssue {
  person_id: string
  field: string
  reason: string
  severity: string
}

export interface PersonValidationReport {
  dataset: string
  scanned: number
  invalid_persons: number
  issue_count: number
  page: number
  size: number
  issues: PersonValidationIssue[]
}

export interface PersonCleaningChange {
  person_id: string
  field: string
  action: string
  action_label: string
}

export interface PersonCleaningIssue {
  person_id: string
  field: string
  reason: string
}

export interface PersonCleaningReport {
  dataset: string
  applied: boolean
  scanned: number
  cleanable_persons: number
  cleanable_fields: number
  updated_persons: number
  skipped_persons: number
  issue_count: number
  issues_truncated: boolean
  issues: PersonCleaningIssue[]
  changes_truncated: boolean
  changes: PersonCleaningChange[]
}

export interface PersonTransformIssue {
  line: number
  field: string
  reason: string
}

export interface PersonTransformReport {
  dataset: string
  total_rows: number
  transformed: number
  skipped: number
  issue_count: number
  issues_truncated: boolean
  issues: PersonTransformIssue[]
}

export interface PersonReconcileReport {
  dataset: string
  source_system: string
  declared_rows: number
  db_rows: number
  diff: number
  diff_ratio: number
  threshold: number
  alert: boolean
}

export interface AccessRecordItem {
  person_id: string
  gate_id: string
  gate_name: string | null
  access_time: string
  direction: number
  auth_type: number
  result: number
  device_id: string | null
  source_system: string
}

export interface AccessPerson {
  person_id: string
  name: string
  dept_id: string
}

export interface AccessGate {
  gate_id: string
  gate_name: string
  building_id: string
}

export interface AccessResult {
  total: number
  page: number
  size: number
  items: AccessRecordItem[]
  grant_id?: number
  person?: AccessPerson
  persons?: AccessPerson[]
  gate?: AccessGate
  gates?: AccessGate[]
}

export interface DiagnoseGate {
  gate_id: string
  gate_name: string
  building_id: string
  status: number
  status_text: string
  direction_mode: number
  direction_mode_text: string
  device_id: string | null
}

export interface DiagnoseWindow {
  record_count: number
  direction_conflict_count: number
  max_ingest_lag_seconds: number | null
  avg_ingest_lag_seconds: number | null
}

export interface DiagnoseReconcile {
  batch_count: number
  declared_total: number
  accepted_total: number
  diff: number
  diff_ratio: number
  alert: boolean
}

export interface DiagnoseVerdict {
  code: string
  text: string
  confidence: string
  evidence: string[]
}

export interface DiagnoseResult {
  gate: DiagnoseGate
  window: DiagnoseWindow
  reconcile: DiagnoseReconcile
  verdict: DiagnoseVerdict
  grant_id?: number
}

export interface GrantItem {
  grant_id: number
  applicant_id: string
  grant_type: number
  scope_dept: string[]
  max_rows: number | null
  valid_from: string
  valid_to: string
  approver_id: string | null
  status: number
  purpose: string | null
  created_at: string
  decided_at: string | null
  decision_note: string | null
  revoked_at: string | null
  revoked_by: string | null
  revoke_reason: string | null
}

export interface AuditLogItem {
  log_id: number
  user_id: string
  user_role: string
  action: string
  outcome: string
  target_id: string | null
  query_cond: string | null
  result_cnt: number | null
  purpose: string | null
  grant_id: number | null
  client_ip: string
  occurred_at: string
}

export interface AuditLogPage {
  total: number
  page: number
  size: number
  items: AuditLogItem[]
}

export interface GrantPage {
  total: number
  page: number
  size: number
  items: GrantItem[]
}

export interface PolicyItem {
  role: string
  resource: string
  action: string
}

export interface PolicyList {
  total: number
  items: PolicyItem[]
}

export interface IngestBatchQueue {
  status: number | null
  retry_count: number | null
  last_error_type: string | null
}

export interface IngestBatchItem {
  batch_id: string
  source_system: string
  dataset: string
  declared_count: number
  received_count: number
  accepted_count: number
  rejected_count: number
  status: number
  status_text: string
  reject_reason: string | null
  started_at: string
  finished_at: string | null
  queue: IngestBatchQueue
}

export interface IngestBatchPage {
  total: number
  page: number
  size: number
  items: IngestBatchItem[]
}
