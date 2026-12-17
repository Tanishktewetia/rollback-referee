import { useQuery } from '@tanstack/react-query'
import { ArrowRight, CircleCheck, Clock } from 'lucide-react'
import type { ReactNode } from 'react'
import { Link } from 'react-router'
import { OutcomeChart } from '../components/OutcomeChart'
import { Card, ErrorNote, Mono, Skeleton } from '../components/ui'
import { api } from '../lib/api'
import { cx } from '../lib/cx'
import { countdown, humanize, span, utc } from '../lib/format'
import { useNow } from '../lib/hooks'
import type { PendingApproval } from '../lib/types'

export function OverviewScreen() {
  const overview = useQuery({
    queryKey: ['overview'],
    queryFn: api.overview,
    // A proposal expires in minutes, so poll faster while one is waiting.
    refetchInterval: (q) => (q.state.data?.pending_approvals.length ? 5_000 : 15_000),
  })

  if (overview.isError) return <ErrorNote error={overview.error} />
  const o = overview.data
  const pct = (n: number) => (o && o.opened ? `${Math.round((n / o.opened) * 100)}% of opened` : undefined)

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-xl font-semibold tracking-tight">Overview</h1>
        <p className="text-sm text-muted">
          {o ? `Last ${o.window_days} days, UTC. Updated ${utc(o.generated_at)} UTC.` : 'Loading…'}
        </p>
      </div>

      {o ? <Approvals pending={o.pending_approvals} /> : <Skeleton className="h-16 w-full" />}

      <dl className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6">
        {o ? (
          <>
            <Kpi label="Active now" value={o.active} to="/incidents?filter=active" hint={o.awaiting_approval ? `${o.awaiting_approval} need approval` : 'none waiting on you'} />
            <Kpi label="Opened" value={o.opened} to="/incidents" hint={`last ${o.window_days} days`} />
            <Kpi label="Resolved" value={o.resolved} to="/incidents?filter=resolved" hint={`last ${o.window_days} days`} />
            <Kpi label="Escalated" value={o.escalated} to="/incidents?filter=escalated" hint={pct(o.escalated)} tone={o.escalated ? 'bad' : undefined} />
            <Kpi
              label="Median time to resolve"
              value={o.median_minutes_to_resolve === null ? '—' : span(o.median_minutes_to_resolve * 60_000)}
              hint={o.median_minutes_to_resolve === null ? 'nothing resolved yet' : 'opened to resolved'}
            />
            <Kpi label="Rollbacks applied" value={o.rollbacks_applied} hint="after approval" />
          </>
        ) : (
          Array.from({ length: 6 }, (_, i) => <Skeleton key={i} className="h-24" />)
        )}
      </dl>

      <Card title="Incident outcomes">
        {o ? <OutcomeChart days={o.daily} /> : <Skeleton className="h-52 w-full" />}
      </Card>
    </div>
  )
}

function Kpi({
  label,
  value,
  hint,
  to,
  tone,
}: {
  label: string
  value: ReactNode
  hint?: string
  to?: string
  tone?: 'bad'
}) {
  const body = (
    <>
      <dt className="text-xs text-faint">{label}</dt>
      <dd className={cx('mt-1 text-2xl font-semibold tabular-nums tracking-tight', tone === 'bad' ? 'text-bad' : 'text-fg')}>
        {value}
      </dd>
      {hint && <dd className="mt-0.5 truncate text-xs text-muted">{hint}</dd>}
    </>
  )
  const box = 'block h-full rounded-lg border border-line bg-surface p-4'
  return (
    <div>
      {to ? (
        <Link to={to} className={cx(box, 'transition-colors hover:border-line-strong hover:bg-raised/40')}>
          {body}
        </Link>
      ) : (
        <div className={box}>{body}</div>
      )}
    </div>
  )
}

function Approvals({ pending }: { pending: PendingApproval[] }) {
  const now = useNow(1000)
  if (pending.length === 0) {
    return (
      <p className="flex items-center gap-2 rounded-lg border border-line bg-surface px-4 py-3 text-sm text-muted">
        <CircleCheck className="size-4 text-ok" aria-hidden />
        No rollback is waiting for a decision.
      </p>
    )
  }
  return (
    <section aria-labelledby="approvals-title" className="rounded-lg border border-warn/40 bg-warn-bg">
      <h2 id="approvals-title" className="px-4 pt-3 text-sm font-semibold text-warn">
        {pending.length === 1 ? '1 rollback needs a decision' : `${pending.length} rollbacks need a decision`}
      </h2>
      <ul className="divide-y divide-warn/20">
        {pending.map((p) => {
          const left = new Date(p.expires_at).getTime() - now
          return (
            <li key={p.action_id} className="flex flex-wrap items-center gap-x-4 gap-y-1 px-4 py-2.5 text-sm">
              <span className="min-w-0 basis-full sm:flex-1 sm:basis-auto">
                <span className="font-medium text-fg">{p.service}</span>
                <span className="text-muted"> · {p.env} · {humanize(p.symptom)} · back to </span>
                <Mono className="text-fg">{p.target_revision}</Mono>
              </span>
              <span className="mr-auto flex items-center gap-1.5 tabular-nums text-warn sm:mr-0">
                <Clock className="size-4" aria-hidden />
                {left > 0 ? `expires in ${countdown(left)}` : 'expired'}
              </span>
              <Link
                to={`/incidents/${p.incident_id}`}
                className="inline-flex min-h-9 items-center gap-1 rounded-md bg-fg px-3 text-sm font-medium text-canvas hover:bg-fg/90"
              >
                Review
                <ArrowRight className="size-4" aria-hidden />
              </Link>
            </li>
          )
        })}
      </ul>
    </section>
  )
}
