import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowLeft, Check, Copy, Download, RefreshCw } from 'lucide-react'
import { useEffect, useMemo, useState } from 'react'
import { Link, NavLink, useParams } from 'react-router'
import { ApprovalPanel } from '../components/ApprovalPanel'
import { DecisionTrace } from '../components/DecisionTrace'
import { Diagnosis } from '../components/Diagnosis'
import { ErrorRateChart } from '../components/ErrorRateChart'
import { EvidenceProvider } from '../components/evidence'
import { IncidentStateChip } from '../components/state'
import { Timeline } from '../components/Timeline'
import { Button, Card, Empty, ErrorNote, Mono, Skeleton, Stat } from '../components/ui'
import { cx } from '../lib/cx'
import { Verification } from '../components/Verification'
import { ApiError, api } from '../lib/api'
import { saveText } from '../lib/download'
import { useAuth } from '../lib/session'
import { ago, humanize, incidentDuration, utcDate } from '../lib/format'
import { useNow } from '../lib/hooks'
import { buildTrace } from '../lib/trace'
import type { EvidenceRow } from '../lib/types'

const POLL_MS = 5_000

export function IncidentDetailScreen({ tab }: { tab: 'overview' | 'trace' | 'timeline' }) {
  const { id = '' } = useParams()
  const now = useNow(15_000)
  const detail = useQuery({
    queryKey: ['incident', id],
    queryFn: () => api.incident(id),
    refetchInterval: (q) => (q.state.data?.incident.active ? POLL_MS : false),
  })
  const active = detail.data?.incident.active ?? false
  const invId = detail.data?.investigation?.id
  // Rows are final only once the investigation has finished: before that the worker may
  // still be writing them, so a fetch can come back empty or partial.
  const invStatus = detail.data?.investigation?.status
  const finished = invStatus === 'completed' || invStatus === 'failed'
  const evidence = useQuery({
    queryKey: ['evidence', invId, finished],
    queryFn: () => api.evidence(invId!),
    enabled: Boolean(invId),
    staleTime: finished ? Infinity : 0,
    refetchInterval: finished ? false : POLL_MS,
  })
  const timeline = useQuery({
    queryKey: ['timeline', id],
    queryFn: () => api.timeline(id),
    refetchInterval: active ? POLL_MS : false,
  })
  const rows = useMemo(() => evidence.data ?? [], [evidence.data])

  if (detail.isPending) {
    return (
      <div className="space-y-4" aria-busy="true">
        <Skeleton className="h-10 w-2/3" />
        <Skeleton className="h-64 w-full" />
      </div>
    )
  }
  if (detail.isError) {
    return (
      <div className="space-y-4">
        <BackLink />
        <ErrorNote
          error={detail.error instanceof ApiError && detail.error.status === 404 ? new Error('Incident not found.') : detail.error}
        />
      </div>
    )
  }

  const d = detail.data
  const i = d.incident
  const duration = incidentDuration(i, now)
  return (
    <EvidenceProvider rows={rows}>
      <div className="space-y-5">
        <header className="space-y-3">
          <div className="flex flex-wrap items-center gap-3">
            <IncidentStateChip state={i.state} />
            <h1 className="text-xl font-semibold tracking-tight">
              {d.service.name} · {humanize(i.symptom)}
            </h1>
            <CopyId id={i.id} />
          </div>
          {i.summary && <p className="max-w-3xl text-sm text-muted">{i.summary}</p>}
          {i.escalation_reason && (
            <p role="note" className="max-w-3xl rounded-md border border-bad/40 bg-bad-bg px-3 py-2 text-sm text-bad">
              Escalated: {i.escalation_reason}
            </p>
          )}
          <dl className="grid grid-cols-2 gap-4 rounded-lg border border-line bg-surface px-4 py-3 sm:grid-cols-3 lg:grid-cols-5">
            <Stat label="Opened" value={utcDate(i.opened_at)} hint={ago(i.opened_at, now)} />
            <Stat label="Duration" value={duration.text} hint={i.active ? undefined : duration.title} />
            <Stat label="Last change" value={ago(i.updated_at, now)} />
            <Stat label="Service" value={<Mono>{`${d.service.project}/${d.service.region}`}</Mono>} hint={d.service.env} />
            <Stat
              label="Alert"
              value={i.closed_signal_at ? 'closed' : 'firing'}
              hint={i.closed_signal_at ? utcDate(i.closed_signal_at) : undefined}
            />
          </dl>
          <div className="flex flex-wrap items-center gap-2 border-b border-line">
            <nav aria-label="Incident sections" className="-mb-px flex gap-1">
              <TabLink to={`/incidents/${id}`} end>Overview</TabLink>
              <TabLink to={`/incidents/${id}/trace`}>Decision trace</TabLink>
              <TabLink to={`/incidents/${id}/timeline`}>Timeline</TabLink>
            </nav>
            <div className="ml-auto flex gap-2 pb-2">
              <ReportButton id={id} />
              {i.state === 'ESCALATED' && <RerunButton id={id} attempt={d.attempts.length} />}
            </div>
          </div>
        </header>

        {tab === 'overview' ? (
          <div className="grid gap-5 lg:grid-cols-[minmax(0,1fr)_24rem]">
            <div className="min-w-0 space-y-5">
              <Diagnosis inv={d.investigation} gaps={rows.filter((r) => r.kind === 'telemetry_gap')} />
              <RevisionChart rows={rows} />
              <Verification runs={d.verification} rp={d.recovery_policy} />
            </div>
            <div className="space-y-5 lg:sticky lg:top-20 lg:self-start">
              <ApprovalPanel detail={d} evidence={rows} />
            </div>
          </div>
        ) : tab === 'trace' ? (
          <Card title="Decision trace">
            {timeline.isError && <ErrorNote error={timeline.error} />}
            {timeline.isPending && <Skeleton className="h-40 w-full" />}
            {timeline.data && (
              <DecisionTrace
                stages={buildTrace(d, timeline.data, rows, now)}
                openedAt={i.opened_at}
                attempt={d.investigation?.attempt ?? 1}
              />
            )}
          </Card>
        ) : (
          <Card title="Timeline">
            {timeline.isError && <ErrorNote error={timeline.error} />}
            {timeline.isPending && <Skeleton className="h-40 w-full" />}
            {timeline.data &&
              (timeline.data.length ? <Timeline events={timeline.data} /> : <Empty>No events yet.</Empty>)}
          </Card>
        )}
      </div>
    </EvidenceProvider>
  )
}

/** The short id is what people paste into chat; the button copies the full one. */
function CopyId({ id }: { id: string }) {
  const [copied, setCopied] = useState(false)
  useEffect(() => {
    if (!copied) return
    const t = window.setTimeout(() => setCopied(false), 1500)
    return () => window.clearTimeout(t)
  }, [copied])
  return (
    <button
      type="button"
      onClick={() =>
        // Clipboard access can be refused (no secure context, or a browser policy);
        // the short id stays visible to copy by hand.
        void navigator.clipboard?.writeText(id).then(() => setCopied(true), () => undefined)
      }
      title="Copy the full incident id"
      className="inline-flex min-h-8 cursor-pointer items-center gap-1.5 rounded-md px-2 font-mono text-xs text-faint ring-1 ring-inset ring-line transition-colors hover:bg-raised hover:text-fg"
    >
      {id.slice(0, 8)}
      {copied ? <Check className="size-3.5 text-ok" aria-hidden /> : <Copy className="size-3.5" aria-hidden />}
      <span className="sr-only" aria-live="polite">
        {copied ? 'Incident id copied' : 'Copy incident id'}
      </span>
    </button>
  )
}

function BackLink() {
  return (
    <Link to="/incidents" className="inline-flex items-center gap-1.5 text-sm text-muted hover:text-fg">
      <ArrowLeft className="size-4" aria-hidden /> Incidents
    </Link>
  )
}

function TabLink({ to, end, children }: { to: string; end?: boolean; children: React.ReactNode }) {
  return (
    <NavLink
      to={to}
      end={end}
      className={({ isActive }) =>
        cx(
          'border-b-2 px-3 py-2 text-sm transition-colors',
          isActive ? 'border-info text-fg' : 'border-transparent text-muted hover:text-fg',
        )
      }
    >
      {children}
    </NavLink>
  )
}

function RevisionChart({ rows }: { rows: EvidenceRow[] }) {
  const series = rows
    .filter((r) => r.kind === 'revision_metrics' && r.observations.window === 'incident')
    .map((r) => ({
      label: r.revision ?? 'revision',
      points: (r.observations.points_minute_requests_errors ?? []) as [number, number, number][],
    }))
    .filter((s) => s.points.length > 0)
  if (series.length === 0) return null
  return (
    <Card title="5xx rate by revision" id="chart">
      <ErrorRateChart series={series} title="Per minute, minutes relative to the alert; dashed amber line is the 1% recovery bar" threshold={1} />
    </Card>
  )
}

function ReportButton({ id }: { id: string }) {
  const download = useMutation({
    mutationFn: () => api.report(id),
    onSuccess: (md) => saveText(`incident-${id}.md`, md, 'text/markdown'),
  })
  return (
    <Button onClick={() => download.mutate()} disabled={download.isPending} title="Download the incident report as Markdown">
      <Download className="size-4" aria-hidden />
      Report
    </Button>
  )
}

function RerunButton({ id, attempt }: { id: string; attempt: number }) {
  const { canDecide } = useAuth()
  const client = useQueryClient()
  // One key per attempt the operator is looking at: every click until a new attempt
  // shows up sends the same key, so a double click can't start two investigations.
  const key = useMemo(() => crypto.randomUUID(), [id, attempt]) // eslint-disable-line react-hooks/exhaustive-deps
  const rerun = useMutation({
    mutationFn: () => api.rerun(id, key),
    onSettled: () => void client.invalidateQueries({ queryKey: ['incident', id] }),
  })
  if (!canDecide) return null
  return (
    <span className="flex items-center gap-2">
      {rerun.isError && (
        <span role="alert" className="text-xs text-bad">
          {rerun.error.message}
        </span>
      )}
      <Button
        onClick={() => rerun.mutate()}
        disabled={rerun.isPending}
        title="Escalated incidents can be investigated again, for example once telemetry is back"
      >
        <RefreshCw className={cx('size-4', rerun.isPending && 'animate-spin')} aria-hidden />
        Re-investigate
      </Button>
    </span>
  )
}
