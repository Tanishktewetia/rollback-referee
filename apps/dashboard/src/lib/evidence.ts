import { createContext, use } from 'react'
import { humanize, pct, utc } from './format'
import type { EvidenceRow } from './types'

/** One line that says what an evidence row shows, so a chip is readable before opening it. */
export function describeEvidence(row: EvidenceRow): string {
  const o = row.observations as Record<string, any> // eslint-disable-line @typescript-eslint/no-explicit-any
  switch (row.kind) {
    case 'revision_metrics':
      return `${row.revision} · ${o.window}: ${pct(o.error_rate_pct)} of ${o.requests} requests`
    case 'probe_results':
      return `${row.revision} · ${o.passes}/${o.runs} probes passed`
    case 'deploy_timing':
      return `traffic shift ${utc(o.last_traffic_shift_at)}, first bad minute ${utc(o.first_bad_minute)}`
    case 'cross_revision_errors':
      return o.errors_on_every_serving_revision
        ? 'errors on every serving revision'
        : `spike only on ${(o.revisions_with_error_spike ?? []).join(', ') || 'no revision'}`
    case 'error_group':
      return `${o.count}× ${o.fingerprint}`
    case 'revision_history':
      return `${(o.revisions ?? []).length} revisions, etag ${o.etag}`
    case 'runbook':
      return o.title ?? 'service runbook'
    case 'telemetry_gap':
      return o.what ?? o.source ?? 'telemetry missing'
    default:
      return humanize(row.kind)
  }
}

export interface EvidenceCtx {
  rows: Map<string, EvidenceRow>
  open: (id: string) => void
}
export const EvidenceContext = createContext<EvidenceCtx>({ rows: new Map(), open: () => {} })

export function useEvidence(): EvidenceCtx {
  return use(EvidenceContext)
}
