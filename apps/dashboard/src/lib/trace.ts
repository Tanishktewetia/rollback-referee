import { humanize, span, usd, utc } from './format'
import type { EvidenceRow, IncidentDetail, TimelineEvent } from './types'

// The decision trace: one incident read as the pipeline that handled it, from the alert to
// the outcome. Built from the incident detail and its audit events, nothing else, so it
// shows exactly what the system recorded at each step.

export type StageStatus = 'done' | 'failed' | 'active' | 'waiting' | 'skipped'

export type StageId =
  | 'alert'
  | 'evidence'
  | 'model'
  | 'policy'
  | 'proposal'
  | 'decision'
  | 'execution'
  | 'verification'
  | 'outcome'

export interface TraceFact {
  label: string
  observed: string
  required: string | null
}

export interface GateResult {
  gate: string
  ok: boolean
  facts: TraceFact[]
  problems: string[]
}

export interface TraceWindow {
  start: string
  requests: number
  errorRatePct: number | null
  missing: boolean
}

export interface Stage {
  id: StageId
  title: string
  status: StageStatus
  /** When the stage finished (or started, while it runs). */
  at: string | null
  summary: string
  facts: TraceFact[]
  gates?: GateResult[]
  /** Blocked reasons of an incident decided before gates recorded their facts. */
  unattributed?: string[]
  windows?: TraceWindow[]
  thresholdPct?: number
  notes?: string[]
}

export const GATES: Record<string, [title: string, rule: string]> = {
  scope: ['Scope', 'Registered, in the right environment, rollback switched on'],
  telemetry: ['Telemetry complete', 'No failed reads and no missing metric points'],
  diagnosis: ['Diagnosis', 'The model blamed the newest revision and cited evidence'],
  revision_signal: ['Revision signal', 'Errors sit on the new revision, at least 5x the previous one'],
  target_health: ['Target health', 'The revision to go back to is serving traffic or passing probes'],
  compatibility: ['Compatibility', 'Labelled rollback-compatible, no migration in the way'],
  runbook: ['Runbook', 'A runbook covers this service and symptom'],
  no_concurrent_change: ['No concurrent change', 'Nothing else is changing this service'],
}

const SOURCE: Record<string, string> = {
  model: 'validated model report',
  model_repaired: 'model report, repaired once',
  fallback: 'deterministic fallback',
}

interface FeatureStat {
  revision: string
  window: string
  requests: number
  errors_5xx: number
  error_rate_pct: number | null
}

function fact(label: string, observed: string, required: string | null = null): TraceFact {
  return { label, observed, required }
}

function lastEvent(events: TimelineEvent[], type: string, match?: (e: TimelineEvent) => boolean) {
  for (let i = events.length - 1; i >= 0; i--) {
    const e = events[i]
    if (e.event_type === type && (!match || match(e))) return e
  }
  return undefined
}

const str = (v: unknown): string => (typeof v === 'string' ? v : '')
const between = (from: string, to: string) => span(new Date(to).getTime() - new Date(from).getTime())

export function buildTrace(d: IncidentDetail, events: TimelineEvent[], rows: EvidenceRow[], now: number): Stage[] {
  const i = d.incident
  const inv = d.investigation
  const latestAction = d.action
  const forInv = (e: TimelineEvent) => inv != null && e.details.investigation_id === inv.id
  const forAction = (e: TimelineEvent) => latestAction != null && e.details.action_id === latestAction.id

  // 1. Alert
  const opened = lastEvent(events, 'incident_opened')
  const alert: Stage = {
    id: 'alert',
    title: 'Alert',
    status: 'done',
    at: i.opened_at,
    summary: opened?.details.policy ? `Cloud Monitoring policy "${str(opened.details.policy)}" fired` : 'An alert opened the incident',
    facts: [fact('Service', `${i.service} (${i.env})`), fact('Symptom', humanize(i.symptom)), fact('Severity', i.severity)],
  }

  // 2. Evidence
  const features = (inv?.features ?? null) as { stats?: FeatureStat[]; data_gaps?: unknown[]; current_traffic?: { revision: string; percent: number }[] } | null
  const stats = features?.stats ?? []
  const revisions = new Set(stats.map((s) => s.revision))
  const evidence: Stage = {
    id: 'evidence',
    title: 'Evidence',
    status: !inv ? 'waiting' : features ? 'done' : inv.status === 'failed' ? 'failed' : 'active',
    at: inv?.started_at ?? null,
    summary: features
      ? `${revisions.size} revision${revisions.size === 1 ? '' : 's'} compared${rows.length ? `, ${rows.length} evidence items kept` : ''}`
      : inv
        ? 'Reading metrics, logs, deploys and probes'
        : 'Starts after the alert settles',
    facts: [
      ...stats.map((s) =>
        fact(`${s.revision}, ${s.window}`, `${s.error_rate_pct == null ? 'n/a' : `${s.error_rate_pct.toFixed(2)}%`} of ${s.requests.toLocaleString('en-US')} requests`),
      ),
      ...(features?.current_traffic?.length
        ? [fact('Traffic split', features.current_traffic.map((t) => `${t.revision} ${t.percent}%`).join(', '))]
        : []),
      ...(features ? [fact('Missing metric points', String(features.data_gaps?.length ?? 0), '0')] : []),
    ],
  }

  // 3. Model
  const completed = lastEvent(events, 'investigation_completed', forInv)
  const report = inv?.report
  const top = report?.hypotheses?.[0]
  const model: Stage = {
    id: 'model',
    title: 'Model diagnosis',
    status: !inv ? 'waiting' : report ? 'done' : inv.status === 'failed' ? 'failed' : 'active',
    at: completed?.at ?? inv?.finished_at ?? null,
    summary: report
      ? `${humanize(report.outcome)}${top ? `: ${humanize(top.cause)}` : ''}${report.suspect_revision ? ` in ${report.suspect_revision}` : ''}`
      : inv
        ? 'Writing hypotheses'
        : 'Waiting for evidence',
    facts: inv?.report
      ? [
          fact('Model', inv.model_id ?? 'none'),
          fact('Prompt', inv.prompt_version ?? 'none'),
          fact('Report', SOURCE[inv.report_source ?? ''] ?? inv.report_source ?? 'none'),
          fact('Latency', inv.latency_ms == null ? 'n/a' : `${(inv.latency_ms / 1000).toFixed(1)}s`),
          fact('Tokens', `${inv.input_tokens.toLocaleString('en-US')} in, ${inv.output_tokens.toLocaleString('en-US')} out`),
          fact('Cost', usd(inv.cost_usd)),
          fact('Unsupported claims removed', String(inv.unsupported_claims_before_validation)),
        ]
      : [],
  }

  // 4. Policy
  const evaluated = lastEvent(events, 'policy_evaluated', forInv)
  let policy: Stage
  if (!evaluated) {
    policy = {
      id: 'policy',
      title: 'Policy gates',
      status: report ? 'active' : 'waiting',
      at: null,
      summary: 'Eight fixed rules decide; the model cannot override them',
      facts: [],
    }
  } else {
    const dt = evaluated.details
    const recorded = Array.isArray(dt.checks) ? (dt.checks as GateResult[]) : null
    const passed = Array.isArray(dt.passed) ? (dt.passed as string[]) : []
    const reasons = Array.isArray(dt.reasons) ? (dt.reasons as string[]) : []
    const gates =
      recorded ?? Object.keys(GATES).map((g) => ({ gate: g, ok: passed.includes(g), facts: [], problems: [] }))
    const eligible = dt.outcome === 'eligible'
    const failed = gates.filter((g) => !g.ok).length
    policy = {
      id: 'policy',
      title: 'Policy gates',
      status: eligible ? 'done' : 'failed',
      at: evaluated.at,
      summary: eligible
        ? `All ${gates.length} gates passed: a rollback is allowed`
        : `${failed} of ${gates.length} gates blocked the rollback`,
      facts: [fact('Policy version', str(dt.policy_version) || 'v1')],
      gates,
      unattributed: recorded || eligible ? undefined : reasons,
    }
  }

  // The detail carries the incident's latest action and every verification run, whichever
  // attempt made them. After a re-investigation, only what came after this attempt's own
  // policy decision belongs to its trace.
  const since = evaluated ? events.indexOf(evaluated) : events.findIndex(forInv)
  const sinceAt = new Date(evaluated?.at ?? inv?.started_at ?? i.opened_at).getTime()
  const proposedAny = lastEvent(events, 'action_proposed', forAction)
  const proposed = proposedAny && events.indexOf(proposedAny) > since ? proposedAny : undefined
  const action = proposed ? latestAction : null

  // 5. Proposal
  const blocked = policy.status === 'failed'
  const closedFirst = lastEvent(events, 'verification_requested', (e) => events.indexOf(e) > since)
  const proposal: Stage =
    action && proposed
      ? {
          id: 'proposal',
          title: 'Proposal',
          status: 'done',
          at: proposed.at,
          summary: action.change,
          facts: [
            fact('Roll back to', action.target_revision),
            fact('Decision window', between(proposed.at, action.expires_at)),
            fact('Expires', `${utc(action.expires_at)} UTC`),
          ],
          notes: ['The proposal pins the traffic split and service etag it saw; it expires rather than act on a stale picture.'],
        }
      : {
          id: 'proposal',
          title: 'Proposal',
          status: blocked || closedFirst ? 'skipped' : 'waiting',
          at: null,
          summary: blocked
            ? 'Nothing proposed: the policy blocked it'
            : closedFirst
              ? 'Not needed: the alert closed before a rollback was proposed'
              : 'Made only when every gate passes',
          facts: [],
        }

  // 6. Human decision
  let decision: Stage = { id: 'decision', title: 'Human decision', status: blocked || closedFirst ? 'skipped' : 'waiting', at: null, summary: 'An operator approves or rejects', facts: [] }
  if (action && proposed) {
    const dec = action.decision
    const expired = lastEvent(events, 'action_expired', forAction)
    if (dec) {
      const approved = dec.decision === 'approve'
      decision = {
        id: 'decision',
        title: 'Human decision',
        status: approved ? 'done' : 'failed',
        at: dec.decided_at,
        summary: `${approved ? 'Approved' : 'Rejected'} by ${dec.actor.replace(/^operator:/, '')}`,
        facts: [
          fact('Decided after', `${between(proposed.at, dec.decided_at)} of the ${between(proposed.at, action.expires_at)} window`),
          ...(dec.reason ? [fact('Reason', dec.reason)] : []),
        ],
      }
    } else if (expired || action.state === 'EXPIRED') {
      decision = {
        id: 'decision',
        title: 'Human decision',
        status: 'failed',
        at: expired?.at ?? action.expires_at,
        summary: `Nobody decided within ${between(proposed.at, action.expires_at)}; the proposal expired`,
        facts: [],
        notes: ['Re-investigate to get a fresh proposal built on current evidence.'],
      }
    } else if (action.state === 'PROPOSED') {
      const left = new Date(action.expires_at).getTime() - now
      decision = {
        id: 'decision',
        title: 'Human decision',
        status: 'active',
        at: proposed.at,
        summary: left > 0 ? `Waiting for an operator, ${span(left)} left` : 'Expiring now',
        facts: [],
      }
    }
  }

  // 7. Execution
  const applied = lastEvent(events, 'action_applied', forAction)
  const trouble = ['action_stale', 'action_unknown', 'action_unconfirmed']
    .map((t) => lastEvent(events, t, forAction))
    .filter((e) => e !== undefined)
    .sort((a, b) => a.at.localeCompare(b.at))
    .at(-1)
  const started = lastEvent(events, 'execution_started', forAction)
  const approved = action?.decision?.decision === 'approve'
  const execution: Stage = applied
    ? {
        id: 'execution',
        title: 'Execution',
        status: 'done',
        at: applied.at,
        summary: 'Traffic moved on Cloud Run',
        facts: [
          fact('Change', str(applied.details.change) || action?.change || ''),
          ...(started ? [fact('Took', between(started.at, applied.at))] : []),
          ...(applied.details.operation ? [fact('Operation', str(applied.details.operation))] : []),
        ],
      }
    : trouble
      ? {
          id: 'execution',
          title: 'Execution',
          status: 'failed',
          at: trouble.at,
          summary: str(trouble.details.reason) || str(trouble.details.error) || humanize(trouble.event_type),
          facts: [],
        }
      : {
          id: 'execution',
          title: 'Execution',
          status: started || approved ? 'active' : decision.status === 'failed' || decision.status === 'skipped' ? 'skipped' : 'waiting',
          at: started?.at ?? null,
          summary: started ? 'Moving traffic' : approved ? 'Queued for the executor' : 'Runs after approval',
          facts: [],
        }

  // 8. Verification
  const run = d.verification.filter((r) => new Date(r.started_at).getTime() >= sinceAt).at(-1)
  const rp = d.recovery_policy
  const verification: Stage = run
    ? {
        id: 'verification',
        title: 'Verification',
        status: run.outcome === 'recovered' ? 'done' : run.outcome == null || run.outcome === 'pending' ? 'active' : 'failed',
        at: run.finished_at ?? run.started_at,
        summary:
          run.outcome == null || run.outcome === 'pending'
            ? `Watching the error rate until ${utc(run.deadline_at)} UTC`
            : humanize(run.outcome),
        facts: [
          fact('Recovered means', `${rp.windows} windows under ${rp.max_error_rate_pct}%, ${rp.min_requests}+ requests, ${rp.min_probe_streak} probes in a row`),
        ],
        windows: (run.windows ?? []).map((w) => ({
          start: w.start,
          requests: w.requests,
          errorRatePct: w.error_rate_pct,
          missing: w.missing,
        })),
        thresholdPct: rp.max_error_rate_pct,
        notes: run.reasons ?? undefined,
      }
    : {
        id: 'verification',
        title: 'Verification',
        status: execution.status === 'skipped' ? 'skipped' : 'waiting',
        at: null,
        summary: 'Checks the service recovered after the change',
        facts: [],
      }

  // 9. Outcome
  const resolved = lastEvent(events, 'incident_resolved')
  const escalated = lastEvent(events, 'incident_escalated')
  const outcome: Stage =
    i.state === 'RESOLVED'
      ? {
          id: 'outcome',
          title: 'Outcome',
          status: 'done',
          at: i.resolved_at ?? resolved?.at ?? null,
          summary: `Resolved ${i.resolved_at ? `in ${between(i.opened_at, i.resolved_at)}` : ''}`.trim(),
          facts: resolved?.details.reason ? [fact('Why', str(resolved.details.reason))] : [],
        }
      : i.state === 'ESCALATED'
        ? {
            id: 'outcome',
            title: 'Outcome',
            status: 'failed',
            at: escalated?.at ?? i.updated_at,
            summary: 'Escalated to a human',
            facts: [fact('Why', i.escalation_reason ?? str(escalated?.details.reason))],
          }
        : { id: 'outcome', title: 'Outcome', status: 'waiting', at: null, summary: 'Incident still open', facts: [] }

  const stages = [alert, evidence, model, policy, proposal, decision, execution, verification, outcome]
  if (!i.active) {
    // A closed incident has nothing left to wait for: whatever did not happen never will.
    for (const s of stages) if (s.status === 'waiting' || s.status === 'active') s.status = 'skipped'
  }
  return stages
}
