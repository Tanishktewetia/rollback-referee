import { useInfiniteQuery, useMutation, useQuery } from '@tanstack/react-query'
import { Download, X } from 'lucide-react'
import { useEffect, useMemo, useState } from 'react'
import { Link, useSearchParams } from 'react-router'
import { Badge, Button, ErrorNote, Mono, Skeleton, type Tone } from '../components/ui'
import { api } from '../lib/api'
import { saveText } from '../lib/download'
import { humanize, utc } from '../lib/format'
import { useDebounced } from '../lib/hooks'
import type { AuditFilters, AuditRow } from '../lib/types'

const actorTone: Record<string, Tone> = { operator: 'info', executor: 'warn' }

/** "operator:jane@example.com" -> kind "operator", who "jane@example.com". */
function splitActor(actor: string): { kind: string; who: string } {
  const i = actor.indexOf(':')
  return i < 0 ? { kind: actor, who: '' } : { kind: actor.slice(0, i), who: actor.slice(i + 1) }
}

/** The few detail fields worth a glance; the full JSON is one click away. */
function headline(details: Record<string, unknown>): string {
  return Object.entries(details)
    .filter(([, v]) => v !== null && v !== '' && typeof v !== 'object')
    .slice(0, 3)
    .map(([k, v]) => `${k.replaceAll('_', ' ')}: ${String(v)}`)
    .join(' · ')
}

const field =
  'min-h-9 rounded-md border border-line-strong bg-surface px-2.5 text-sm text-fg focus:border-info focus:outline-none'

export function AuditLogScreen() {
  const [params, setParams] = useSearchParams()
  const filters: AuditFilters = {
    event_type: params.get('event_type') ?? '',
    actor: params.get('actor') ?? '',
    service: params.get('service') ?? '',
  }
  const active = Object.values(filters).some(Boolean)

  function set(key: keyof AuditFilters, value: string) {
    setParams(
      (prev) => {
        const next = new URLSearchParams(prev)
        if (value) next.set(key, value)
        else next.delete(key)
        return next
      },
      { replace: key === 'actor' },
    )
  }

  // Typing in the actor box searches once it pauses, not on every key.
  const [actorText, setActorText] = useState(filters.actor ?? '')
  const actor = useDebounced(actorText.trim(), 300)
  const [seenActor, setSeenActor] = useState(filters.actor)
  if (filters.actor !== seenActor) {
    setSeenActor(filters.actor)
    if (filters.actor !== actor) setActorText(filters.actor ?? '') // e.g. "Clear filters"
  }
  useEffect(() => {
    if (actor !== (params.get('actor') ?? '')) set('actor', actor)
  }, [actor]) // eslint-disable-line react-hooks/exhaustive-deps

  const types = useQuery({ queryKey: ['audit-types'], queryFn: api.auditTypes, staleTime: 60_000 })
  const services = useQuery({ queryKey: ['services'], queryFn: api.services, staleTime: 60_000 })
  const log = useInfiniteQuery({
    queryKey: ['audit', filters],
    queryFn: ({ pageParam }) => api.audit(filters, pageParam),
    initialPageParam: null as number | null,
    getNextPageParam: (last) => last.next_cursor,
    refetchInterval: 15_000,
  })
  const rows = useMemo(() => log.data?.pages.flatMap((p) => p.items) ?? [], [log.data])
  const csv = useMutation({
    mutationFn: () => api.auditCsv(filters),
    onSuccess: (text) => saveText('audit-log.csv', text, 'text/csv'),
  })

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold tracking-tight">Audit log</h1>
          <p className="text-sm text-muted">
            Every alert, decision and traffic change, newest first. Times are UTC. The log is
            append-only.
          </p>
        </div>
        <Button onClick={() => csv.mutate()} disabled={csv.isPending} title="Up to 10,000 rows matching the filters">
          <Download className="size-4" aria-hidden />
          {csv.isPending ? 'Exporting…' : 'Export CSV'}
        </Button>
      </div>

      <div role="group" aria-label="Filter the audit log" className="flex flex-wrap items-center gap-2">
        <label className="sr-only" htmlFor="audit-type">Event type</label>
        <select id="audit-type" className={field} value={filters.event_type} onChange={(e) => set('event_type', e.target.value)}>
          <option value="">All events</option>
          {types.data?.map((t) => (
            <option key={t} value={t}>
              {humanize(t)}
            </option>
          ))}
        </select>
        <label className="sr-only" htmlFor="audit-service">Service</label>
        <select id="audit-service" className={field} value={filters.service} onChange={(e) => set('service', e.target.value)}>
          <option value="">All services</option>
          {[...new Set(services.data?.map((s) => s.name))].map((name) => (
            <option key={name} value={name}>
              {name}
            </option>
          ))}
        </select>
        <label className="sr-only" htmlFor="audit-actor">Actor</label>
        <input
          id="audit-actor"
          type="search"
          maxLength={100}
          placeholder="Actor, e.g. operator or an email"
          className={`${field} w-full sm:w-64`}
          value={actorText}
          onChange={(e) => setActorText(e.target.value)}
        />
        {active && (
          <Button variant="ghost" onClick={() => setParams({})}>
            <X className="size-4" aria-hidden />
            Clear filters
          </Button>
        )}
      </div>

      {(log.isError || csv.isError) && <ErrorNote error={log.error ?? csv.error} />}

      <div className="overflow-hidden rounded-lg border border-line bg-surface">
        <table className="w-full table-fixed text-left text-sm">
          <caption className="sr-only">Audit events, newest first</caption>
          <colgroup>
            <col className="w-24 sm:w-44" />
            <col className="hidden w-56 md:table-column" />
            <col />
            <col className="hidden w-36 lg:table-column" />
          </colgroup>
          <thead className="border-b border-line bg-raised/40 text-xs text-faint">
            <tr>
              <th scope="col" className="px-4 py-2.5 font-medium">Time</th>
              <th scope="col" className="hidden px-4 py-2.5 font-medium md:table-cell">Actor</th>
              <th scope="col" className="px-4 py-2.5 font-medium">Event</th>
              <th scope="col" className="hidden px-4 py-2.5 font-medium lg:table-cell">Incident</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-line">
            {log.isPending &&
              Array.from({ length: 8 }, (_, i) => (
                <tr key={i}>
                  <td colSpan={4} className="px-4 py-3">
                    <Skeleton className="h-5 w-full" />
                  </td>
                </tr>
              ))}
            {rows.map((r) => (
              <Row key={r.seq} r={r} />
            ))}
          </tbody>
        </table>
        {!log.isPending && rows.length === 0 && (
          <p className="px-4 py-10 text-center text-sm text-muted">
            {active ? 'No event matches these filters.' : 'No event recorded yet.'}
          </p>
        )}
      </div>
      <div className="flex items-center justify-between gap-3 text-xs text-faint">
        <span aria-live="polite">{log.isSuccess && `${rows.length} event${rows.length === 1 ? '' : 's'} shown`}</span>
        {log.hasNextPage && (
          <Button onClick={() => void log.fetchNextPage()} disabled={log.isFetchingNextPage}>
            {log.isFetchingNextPage ? 'Loading…' : 'Load older events'}
          </Button>
        )}
      </div>
    </div>
  )
}

function Row({ r }: { r: AuditRow }) {
  const { kind, who } = splitActor(r.actor)
  const summary = headline(r.details)
  const actor = (
    <span className="flex min-w-0 items-center gap-1.5">
      <Badge tone={actorTone[kind] ?? 'neutral'}>{kind}</Badge>
      {who && <span className="truncate text-xs text-muted" title={who}>{who}</span>}
    </span>
  )
  return (
    <tr className="align-top">
      <td className="px-4 py-2.5 tabular-nums text-muted">
        <time dateTime={r.at} title={r.at} className="whitespace-nowrap">
          <span className="hidden sm:inline">{r.at.slice(0, 10)} </span>
          {utc(r.at, true)}
        </time>
      </td>
      <td className="hidden px-4 py-2.5 md:table-cell">{actor}</td>
      <td className="min-w-0 px-4 py-2.5">
        <div className="font-medium text-fg">{humanize(r.event_type)}</div>
        <div className="md:hidden">{actor}</div>
        {summary && <div className="truncate text-xs text-muted" title={summary}>{summary}</div>}
        {Object.keys(r.details).length > 0 && (
          <details className="mt-1">
            <summary className="cursor-pointer text-xs text-faint hover:text-fg">Details</summary>
            <pre className="mt-1 max-h-60 overflow-auto rounded border border-line bg-canvas p-2 font-mono text-xs text-fg">
              {JSON.stringify(r.details, null, 2)}
            </pre>
          </details>
        )}
      </td>
      <td className="hidden px-4 py-2.5 lg:table-cell">
        {r.incident_id ? (
          <Link to={`/incidents/${r.incident_id}`} className="text-info hover:underline">
            <Mono>{r.incident_id.slice(0, 8)}</Mono>
            {r.service && <span className="block text-xs text-muted">{r.service}</span>}
          </Link>
        ) : (
          <span className="text-faint">—</span>
        )}
      </td>
    </tr>
  )
}
