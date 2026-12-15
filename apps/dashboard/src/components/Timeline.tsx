import {
  AlertTriangle,
  Bell,
  BellOff,
  Check,
  CircleDot,
  Gauge,
  Play,
  Scale,
  Search,
  ShieldCheck,
  ThumbsDown,
  ThumbsUp,
  TimerOff,
  type LucideIcon,
} from 'lucide-react'
import type { TimelineEvent } from '../lib/types'
import { humanize, pct, utc } from '../lib/format'
import { Mono } from './ui'
import { cx } from '../lib/cx'

type Phase = 'alert' | 'investigation' | 'decision' | 'execution' | 'verification' | 'outcome'

const EVENTS: Record<string, [LucideIcon, Phase, string]> = {
  incident_opened: [Bell, 'alert', 'Alert opened the incident'],
  alert_duplicate_open: [Bell, 'alert', 'Duplicate alert ignored'],
  alert_closed: [BellOff, 'alert', 'Alert closed'],
  investigation_requested: [Search, 'investigation', 'Investigation requested'],
  investigation_started: [Search, 'investigation', 'Investigation started'],
  investigation_completed: [Search, 'investigation', 'Investigation finished'],
  policy_evaluated: [Scale, 'decision', 'Policy evaluated'],
  action_proposed: [CircleDot, 'decision', 'Rollback proposed'],
  action_approved: [ThumbsUp, 'decision', 'Approved'],
  action_rejected: [ThumbsDown, 'decision', 'Rejected'],
  action_expired: [TimerOff, 'decision', 'Proposal expired'],
  execution_started: [Play, 'execution', 'Execution started'],
  traffic_update_sent: [Play, 'execution', 'Traffic update sent'],
  execution_retried: [Play, 'execution', 'Execution retried'],
  action_applied: [Check, 'execution', 'Traffic change applied'],
  action_stale: [AlertTriangle, 'execution', 'Proposal went stale'],
  action_unknown: [AlertTriangle, 'execution', 'Result unknown; reconciling'],
  verification_requested: [Gauge, 'verification', 'Verification requested'],
  verification_started: [Gauge, 'verification', 'Verification started'],
  verification_window: [Gauge, 'verification', 'Window observed'],
  verification_completed: [Gauge, 'verification', 'Verification finished'],
  incident_resolved: [ShieldCheck, 'outcome', 'Resolved'],
  incident_escalated: [AlertTriangle, 'outcome', 'Escalated to a human'],
}

const phaseColor: Record<Phase, string> = {
  alert: 'text-info',
  investigation: 'text-accent',
  decision: 'text-warn',
  execution: 'text-fg',
  verification: 'text-accent',
  outcome: 'text-ok',
}

/** The one or two facts worth reading for each event; the rest stays in the raw details. */
function summarize(e: TimelineEvent): string | null {
  const d = e.details as Record<string, any> // eslint-disable-line @typescript-eslint/no-explicit-any
  switch (e.event_type) {
    case 'investigation_completed':
      return [d.outcome && humanize(d.outcome), d.top_cause && `top cause ${humanize(d.top_cause)}`, d.source]
        .filter(Boolean)
        .join(' · ')
    case 'policy_evaluated':
      return d.outcome === 'blocked' ? `blocked: ${(d.reasons ?? []).join('; ')}` : `eligible (${(d.passed ?? []).length} checks passed)`
    case 'action_proposed':
    case 'action_applied':
      return d.change ?? null
    case 'action_approved':
    case 'action_rejected':
      return d.reason || null
    case 'verification_window':
      return d.missing ? `${utc(d.start)}–${utc(d.end)} missing` : `${utc(d.start)}–${utc(d.end)}: ${d.requests} requests, ${pct(d.error_rate_pct)} 5xx`
    case 'verification_completed':
      return [humanize(d.outcome ?? ''), ...(d.reasons ?? [])].join(' · ')
    case 'incident_escalated':
    case 'incident_resolved':
      return d.reason ?? null
    case 'incident_opened':
      return d.policy ?? null
    default:
      return null
  }
}

export function Timeline({ events }: { events: TimelineEvent[] }) {
  return (
    <ol className="relative space-y-0">
      {events.map((e, i) => {
        const [Icon, phase, label] = EVENTS[e.event_type] ?? [CircleDot, 'execution', humanize(e.event_type)]
        const summary = summarize(e)
        const isLast = i === events.length - 1
        return (
          <li key={`${e.at}-${i}`} className="relative flex gap-3 pb-4">
            {!isLast && <span className="absolute left-[0.9375rem] top-8 h-[calc(100%-1.5rem)] w-px bg-line" aria-hidden />}
            <span className={cx('z-10 flex size-8 shrink-0 items-center justify-center rounded-full border border-line bg-surface', phaseColor[phase])}>
              <Icon className="size-4" aria-hidden />
            </span>
            <div className="min-w-0 flex-1 pt-1">
              <div className="flex flex-wrap items-baseline gap-x-2">
                <span className="text-sm font-medium">{label}</span>
                <time dateTime={e.at} className="font-mono text-xs text-faint">
                  {utc(e.at, true)} UTC
                </time>
                <span className="text-xs text-faint">by {e.actor}</span>
              </div>
              {summary && <p className="mt-0.5 break-words text-sm text-muted">{summary}</p>}
              <details className="mt-1">
                <summary className="cursor-pointer text-xs text-faint hover:text-muted">details</summary>
                <pre className="mt-1 overflow-x-auto rounded border border-line bg-canvas p-2 font-mono text-xs text-muted">
                  {JSON.stringify(e.details, null, 2)}
                </pre>
                {e.correlation_id && (
                  <p className="mt-1 text-xs text-faint">
                    correlation <Mono>{e.correlation_id}</Mono>
                  </p>
                )}
              </details>
            </div>
          </li>
        )
      })}
    </ol>
  )
}
