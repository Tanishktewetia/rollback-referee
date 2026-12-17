import { useInfiniteQuery } from '@tanstack/react-query'
import { ChevronRight, Search, X } from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router'
import { IncidentStateChip } from '../components/state'
import { Badge, Button, ErrorNote, Skeleton, type Tone } from '../components/ui'
import { cx } from '../lib/cx'
import { useNow } from '../lib/hooks'
import { api } from '../lib/api'
import { ago, humanize, span, utcDate } from '../lib/format'
import type { IncidentState, IncidentSummary } from '../lib/types'

const FILTERS: { key: string; label: string; states: IncidentState[] }[] = [
  {
    key: 'active',
    label: 'Active',
    states: ['OPEN', 'INVESTIGATING', 'AWAITING_APPROVAL', 'REMEDIATING', 'VERIFYING'],
  },
  { key: 'approval', label: 'Needs approval', states: ['AWAITING_APPROVAL'] },
  { key: 'escalated', label: 'Escalated', states: ['ESCALATED'] },
  { key: 'resolved', label: 'Resolved', states: ['RESOLVED'] },
  { key: 'all', label: 'All', states: [] },
]

const severityTone: Record<string, Tone> = { critical: 'bad', error: 'bad', warning: 'warn' }

/** How long the incident took, or has been running so far. */
function duration(i: IncidentSummary, now: number): { text: string; title: string } {
  const opened = new Date(i.opened_at).getTime()
  if (i.resolved_at) {
    return { text: `resolved in ${span(new Date(i.resolved_at).getTime() - opened)}`, title: utcDate(i.resolved_at) }
  }
  if (i.active) return { text: `open ${span(now - opened)}`, title: 'still active' }
  return { text: `closed after ${span(new Date(i.updated_at).getTime() - opened)}`, title: utcDate(i.updated_at) }
}

function useDebounced<T>(value: T, ms: number): T {
  const [v, setV] = useState(value)
  useEffect(() => {
    const id = window.setTimeout(() => setV(value), ms)
    return () => window.clearTimeout(id)
  }, [value, ms])
  return v
}

export function IncidentListScreen() {
  const [params, setParams] = useSearchParams()
  const filter = FILTERS.find((f) => f.key === params.get('filter')) ?? FILTERS[4]
  const [text, setText] = useState(params.get('q') ?? '')
  const q = useDebounced(text.trim(), 300)
  const now = useNow(15_000)
  const searchRef = useRef<HTMLInputElement>(null)

  // Keep the URL in step, so a filtered view can be shared or bookmarked.
  useEffect(() => {
    setParams(
      (prev) => {
        const next = new URLSearchParams(prev)
        if (q) next.set('q', q)
        else next.delete('q')
        return next
      },
      { replace: true },
    )
  }, [q, setParams])

  // "/" jumps to search, as in most dashboards, unless the user is already typing.
  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      const el = e.target instanceof Element ? e.target : null
      if (e.key !== '/' || e.metaKey || e.ctrlKey || el?.closest('input, textarea, select, [contenteditable]')) return
      e.preventDefault()
      searchRef.current?.focus()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  const query = useInfiniteQuery({
    queryKey: ['incidents', filter.key, q],
    queryFn: ({ pageParam }) => api.incidents({ state: filter.states, q, cursor: pageParam }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
    // Poll every 5 s while anything on screen is still moving.
    refetchInterval: (qr) =>
      qr.state.data?.pages.some((p) => p.items.some((i) => i.active)) ? 5_000 : 30_000,
  })
  const items = useMemo(() => query.data?.pages.flatMap((p) => p.items) ?? [], [query.data])

  function pickFilter(key: string) {
    setParams((prev) => {
      const next = new URLSearchParams(prev)
      if (key === 'all') next.delete('filter')
      else next.set('filter', key)
      return next
    })
  }

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-xl font-semibold tracking-tight">Incidents</h1>
          <p className="text-sm text-muted">Newest first. Times are UTC.</p>
        </div>
        <div className="relative w-full sm:w-80">
          <label htmlFor="incident-search" className="sr-only">
            Search incidents
          </label>
          <Search className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-faint" aria-hidden />
          <input
            ref={searchRef}
            id="incident-search"
            type="search"
            value={text}
            onChange={(e) => setText(e.target.value)}
            placeholder="Service, symptom, reason or ID"
            maxLength={100}
            className="min-h-10 w-full rounded-md border border-line-strong bg-surface pl-9 pr-16 text-sm text-fg placeholder:text-faint focus:border-info focus:outline-none [&::-webkit-search-cancel-button]:hidden"
          />
          {text ? (
            <button
              type="button"
              onClick={() => setText('')}
              aria-label="Clear search"
              className="absolute right-2 top-1/2 grid size-7 -translate-y-1/2 cursor-pointer place-items-center rounded text-faint hover:bg-raised hover:text-fg"
            >
              <X className="size-4" aria-hidden />
            </button>
          ) : (
            <kbd className="pointer-events-none absolute right-2.5 top-1/2 hidden -translate-y-1/2 rounded border border-line px-1.5 font-mono text-[0.6875rem] text-faint sm:block">
              /
            </kbd>
          )}
        </div>
      </div>

      <div role="group" aria-label="Filter incidents by state" className="flex flex-wrap gap-1.5">
        {FILTERS.map((f) => (
          <button
            key={f.key}
            type="button"
            aria-pressed={f.key === filter.key}
            onClick={() => pickFilter(f.key)}
            className={cx(
              'min-h-9 cursor-pointer rounded-full px-3.5 text-sm transition-colors',
              f.key === filter.key
                ? 'bg-fg text-canvas'
                : 'text-muted ring-1 ring-inset ring-line hover:bg-raised hover:text-fg',
            )}
          >
            {f.label}
          </button>
        ))}
      </div>

      {query.isError && <ErrorNote error={query.error} />}

      <div className="overflow-hidden rounded-lg border border-line bg-surface">
        <table className="w-full table-fixed text-left text-sm">
          <caption className="sr-only">
            Incidents, {filter.label.toLowerCase()}
            {q ? `, matching “${q}”` : ''}
          </caption>
          <colgroup>
            <col className="w-36 sm:w-44" />
            <col />
            <col className="hidden w-36 md:table-column" />
            <col className="hidden w-28 lg:table-column" />
            <col className="hidden w-48 md:table-column" />
            <col className="hidden w-40 lg:table-column" />
            <col className="w-8" />
          </colgroup>
          <thead className="border-b border-line bg-raised/40 text-xs text-faint">
            <tr>
              <th scope="col" className="px-4 py-2.5 font-medium">State</th>
              <th scope="col" className="px-4 py-2.5 font-medium">Incident</th>
              <th scope="col" className="hidden px-4 py-2.5 font-medium md:table-cell">Service</th>
              <th scope="col" className="hidden px-4 py-2.5 font-medium lg:table-cell">Severity</th>
              <th scope="col" className="hidden px-4 py-2.5 font-medium md:table-cell">Opened</th>
              <th scope="col" className="hidden px-4 py-2.5 font-medium lg:table-cell">Duration</th>
              <th scope="col" className="px-2"><span className="sr-only">Open</span></th>
            </tr>
          </thead>
          <tbody className="divide-y divide-line">
            {query.isPending &&
              Array.from({ length: 6 }, (_, i) => (
                <tr key={i}>
                  <td colSpan={7} className="px-4 py-3.5">
                    <Skeleton className="h-5 w-full" />
                  </td>
                </tr>
              ))}
            {items.map((i) => {
              const d = duration(i, now)
              return (
                <tr key={i.id} className="group relative transition-colors hover:bg-raised/60">
                  <td className="px-4 py-3 align-top">
                    <IncidentStateChip state={i.state} />
                  </td>
                  <td className="px-4 py-3 align-top">
                    <Link
                      to={`/incidents/${i.id}`}
                      className="block text-fg after:absolute after:inset-0 focus-visible:outline-none group-has-focus-visible:underline"
                    >
                      <span className="font-medium">{humanize(i.symptom)}</span>
                      <span className="block truncate text-xs text-muted" title={i.summary}>
                        {i.summary}
                      </span>
                    </Link>
                    <div className="mt-0.5 text-xs text-faint md:hidden">
                      {i.service} · {i.env} · {ago(i.opened_at, now)}
                    </div>
                    {i.escalation_reason && (
                      <div className="mt-0.5 truncate text-xs text-bad" title={i.escalation_reason}>
                        {i.escalation_reason}
                      </div>
                    )}
                  </td>
                  <td className="hidden px-4 py-3 align-top md:table-cell">
                    <div className="truncate font-medium text-fg">{i.service}</div>
                    <div className="text-xs text-faint">{i.env}</div>
                  </td>
                  <td className="hidden px-4 py-3 align-top lg:table-cell">
                    <Badge tone={severityTone[i.severity] ?? 'neutral'}>{i.severity}</Badge>
                  </td>
                  <td className="hidden px-4 py-3 align-top text-muted md:table-cell">
                    <time dateTime={i.opened_at} title={utcDate(i.opened_at)} className="block whitespace-nowrap">
                      {utcDate(i.opened_at)}
                    </time>
                    <span className="text-xs text-faint">{ago(i.opened_at, now)}</span>
                  </td>
                  <td className="hidden px-4 py-3 align-top text-muted lg:table-cell" title={d.title}>
                    {d.text}
                  </td>
                  <td className="px-2 py-3 align-top text-faint">
                    <ChevronRight className="size-4 transition-transform group-hover:translate-x-0.5 group-hover:text-fg" aria-hidden />
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
        {!query.isPending && items.length === 0 && (
          <div className="space-y-3 px-4 py-10 text-center">
            <p className="text-sm text-muted">
              {q
                ? `No ${filter.key === 'all' ? '' : filter.label.toLowerCase() + ' '}incidents match “${q}”.`
                : `No incidents match “${filter.label}”.`}
            </p>
            {(q || filter.key !== 'all') && (
              <Button
                onClick={() => {
                  setText('')
                  pickFilter('all')
                }}
              >
                Show all incidents
              </Button>
            )}
          </div>
        )}
      </div>
      <div className="flex items-center justify-between gap-3 text-xs text-faint">
        <span aria-live="polite">
          {query.isSuccess && `${items.length} incident${items.length === 1 ? '' : 's'} shown`}
        </span>
        {query.hasNextPage && (
          <Button onClick={() => void query.fetchNextPage()} disabled={query.isFetchingNextPage}>
            {query.isFetchingNextPage ? 'Loading…' : 'Load older incidents'}
          </Button>
        )}
      </div>
    </div>
  )
}
