// Shapes returned by the Rollback Referee API (apps/api/src/rr_api/routes).

export type IncidentState =
  | 'OPEN'
  | 'INVESTIGATING'
  | 'AWAITING_APPROVAL'
  | 'REMEDIATING'
  | 'VERIFYING'
  | 'RESOLVED'
  | 'ESCALATED'

export type ActionState =
  | 'PROPOSED'
  | 'APPROVED'
  | 'EXECUTING'
  | 'APPLIED'
  | 'REJECTED'
  | 'EXPIRED'
  | 'STALE'
  | 'FAILED'
  | 'UNKNOWN'

export interface IncidentSummary {
  id: string
  service: string
  env: string
  state: IncidentState
  severity: string
  symptom: string
  summary: string
  opened_at: string
  updated_at: string
  closed_signal_at: string | null
  resolved_at: string | null
  escalation_reason: string | null
  active: boolean
}

export interface IncidentPage {
  items: IncidentSummary[]
  next_cursor: string | null
}

export type Cause =
  | 'revision_regression'
  | 'shared_dependency'
  | 'capacity'
  | 'config_change'
  | 'unknown'

export interface Hypothesis {
  cause: Cause
  statement: string
  supporting_evidence_ids: string[]
  contradicting_evidence_ids: string[]
  confidence: 'low' | 'medium' | 'high'
}

export interface Report {
  outcome: 'likely_cause' | 'insufficient_evidence' | 'no_incident'
  hypotheses: Hypothesis[]
  missing_information: string[]
  recommended_next_step: string
  suspect_revision: string | null
}

export interface Investigation {
  id: string
  attempt: number
  status: string
  cutoff_at: string | null
  report: Report | null
  report_source: 'model' | 'model_repaired' | 'fallback' | null
  features: Record<string, unknown> | null
  policy: { outcome: 'eligible' | 'blocked' | null; reasons: string[] }
  model_id: string | null
  prompt_version: string | null
  tool_calls: number
  validation_errors: string[]
  unsupported_claims_before_validation: number
  input_tokens: number
  output_tokens: number
  cost_usd: number
  latency_ms: number | null
  started_at: string | null
  finished_at: string | null
}

export interface TrafficEntry {
  revision: string | null
  percent: number
  tag?: string | null
  latest?: boolean
}

export interface Decision {
  decision: 'approve' | 'reject'
  actor: string
  reason: string | null
  decided_at: string
}

export interface Action {
  id: string
  state: ActionState
  version: number
  target_revision: string
  before_traffic: TrafficEntry[]
  after_traffic: TrafficEntry[]
  change: string
  service_etag: string
  evidence_ids: string[]
  policy_version: string
  proposal_hash: string
  expires_at: string
  applied_at: string | null
  error: string | null
  decision: Decision | null
}

export interface VerificationWindow {
  start: string
  end: string
  requests: number
  errors: number
  missing: boolean
  error_rate_pct: number | null
}

export interface ProbeResult {
  at: string
  passed: boolean
  revision?: string | null
  status_code?: number | null
  detail?: string
}

export interface VerificationRun {
  id: string
  action_id: string | null
  outcome:
    | 'pending'
    | 'recovered'
    | 'recovery_failed'
    | 'inconclusive_low_traffic'
    | 'telemetry_unavailable'
    | null
  windows: VerificationWindow[] | null
  probe_results: ProbeResult[] | null
  reasons: string[] | null
  observe_from: string
  deadline_at: string
  started_at: string
  finished_at: string | null
}

export interface RecoveryCriteria {
  version: string
  max_error_rate_pct: number
  windows: number
  min_requests: number
  min_probe_streak: number
  ingestion_lag_min: number
  observation_min: number
}

export interface IncidentDetail {
  incident: IncidentSummary
  service: { name: string; project: string; region: string; env: string; rollback_enabled: boolean }
  investigation: Investigation | null
  attempts: { id: string; attempt: number; status: string }[]
  action: Action | null
  verification: VerificationRun[]
  recovery_policy: RecoveryCriteria
}

export interface TimelineEvent {
  at: string
  actor: string
  event_type: string
  details: Record<string, unknown>
  correlation_id: string | null
}

export interface EvidenceRow {
  id: string
  kind: string
  revision: string | null
  window_start: string | null
  window_end: string | null
  observations: Record<string, unknown>
  sha256?: string
}

export interface Me {
  subject: string
  email: string
  role: 'viewer' | 'operator' | 'admin'
}

export interface DecisionResult {
  action_id: string
  decision: 'approve' | 'reject'
  action_state: ActionState
  actor: string
  decided_at: string
}

export interface PendingApproval {
  incident_id: string
  action_id: string
  service: string
  env: string
  symptom: string
  target_revision: string
  expires_at: string
}

/** Incidents opened on one UTC day, by where they ended up. */
export interface DayOutcomes {
  day: string
  resolved: number
  escalated: number
  active: number
}

export interface Overview {
  generated_at: string
  window_days: number
  window_start: string
  active: number
  awaiting_approval: number
  opened: number
  resolved: number
  escalated: number
  rollbacks_applied: number
  median_minutes_to_resolve: number | null
  pending_approvals: PendingApproval[]
  daily: DayOutcomes[]
}

export interface ServiceActivity {
  id: string
  name: string
  env: string
  project: string
  region: string
  owner: string
  rollback_enabled: boolean
  probe_configured: boolean
  policy_version: string
  active_incidents: number
  incidents_in_window: number
  rollbacks_in_window: number
  last_incident_at: string | null
}

export interface AuditRow {
  seq: number
  at: string
  actor: string
  event_type: string
  incident_id: string | null
  service: string | null
  correlation_id: string | null
  details: Record<string, unknown>
}

export interface AuditPage {
  items: AuditRow[]
  next_cursor: number | null
}

export interface AuditFilters {
  event_type?: string
  actor?: string
  service?: string
}
